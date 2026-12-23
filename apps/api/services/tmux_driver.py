"""Envio pontual de mensagens para sessões tmux da frota."""
from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import os
import re
import shlex
import signal
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NamedTuple, TypeVar

import libtmux
from libtmux import exc as libtmux_exc
from config import get_settings

from services import delivery_log
from services.workspace_paths import validate_workspace

# Orçamentos independentes: pane ocupada pode ficar temporariamente ilegível
# antes do paste sem consumir o tempo reservado para provar a submissão.
_LOAD_BUFFER_TIMEOUT_S = 5.0
_PRE_PASTE_CONFIRM_TIMEOUT_S = 8.0
_PRE_PASTE_MAX_CLEAR_ATTEMPTS = 32
_SUBMIT_CONFIRM_TIMEOUT_S = 6.0
_SUBMIT_POLL_INTERVAL_S = 0.05
_SUBMIT_ENTER_RETRY_INTERVAL_S = 1.0
_SUBMIT_MAX_ENTER_ATTEMPTS = 3
# Quanto tempo o estado incompatível precisa durar para a espera desistir. Um
# frame só não basta: logo depois do `/clear` o CC redesenha a tela e uma
# leitura sai `armed` sem texto de ninguém — o `/rename` da troca de conversa
# era recusado 87–616 ms depois do `/clear` entregue (02/10).
_INCOMPATIVEL_FIRME_S = 1.0
_RECOVERY_STEP_TIMEOUT_S = 3.0
# Espera pelo lock da sessão antes de devolver 409 `tmux_busy`. O teto existe
# pra não enfileirar requisição indefinidamente, mas 0,25s (valor da primeira
# rodada) recusava toda concorrência: uma entrega normal com a pane ocupada
# gasta até ~19s (load 5 + pré-paste 8 + submissão 6), então a segunda mensagem
# do Rica batia em 409 enquanto a primeira ainda estava sendo entregue — e um
# 409 real apareceu no log em `POST /api/agents/pavan/input`. O motivo original
# de falhar rápido era não saturar as 6 threads do executor default; isso saiu
# de cena com o _TMUX_EXECUTOR dedicado abaixo, então esperar aqui não segura
# mais banco, SSE nem /fleet. 5s cobre o caso comum com folga e ainda falha bem
# antes do pior caso, que é quando o 409 honesto realmente ajuda.
_DISPATCH_LOCK_TIMEOUT_S = 5.0

log = logging.getLogger(__name__)

# Lock por session_name pra evitar race em dispatches concorrentes no mesmo
# pane: sem isso, dispatch B pode injetar paste/Enter entre o paste e o Enter
# de A, e os 2 envelopes saem fundidos como um único prompt no CC.
_DISPATCH_LOCKS: dict[str, threading.Lock] = {}
_DISPATCH_LOCKS_GUARD = threading.Lock()

# Operações de envio podem ficar dezenas de segundos observando a TUI. Elas não
# podem ocupar o executor default, compartilhado pelas leituras da API e do DB.
_TMUX_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cockpit-tmux")

# Comandos esperados no pane ativo do agente. Se o user trocou de window (ex:
# abriu shell auxiliar), `active_pane` aponta pra outra coisa — paste no shell
# pode executar parte do envelope como comando. Guard aborta nesse caso.
_EXPECTED_PANE_COMMANDS = {"claude", "node", "codex"}
_CLAUDE_PANE_COMMANDS = {"claude", "node"}


class TmuxSessionInventory(NamedTuple):
    """Sessões existentes e sessões com Claude Code no foreground."""

    sessions: set[str]
    claude_process_sessions: set[str]


class _DeliveryChannelRecord(NamedTuple):
    delivering: bool
    reason: str | None
    consecutive_refusals: int
    blocked_since: float | None
    last_attempt_at: float
    recovered_without_delivery: bool = False


_DELIVERY_CHANNEL_RECORDS: dict[str, _DeliveryChannelRecord] = {}
_DELIVERY_CHANNEL_RECORDS_GUARD = threading.Lock()
_DELIVERY_FAILURE_MESSAGES = {
    "troca_de_conversa_em_curso": "Abrindo conversa nova — mande de novo quando ela terminar",
    "sessao_ausente": "A sessão do agente não está disponível.",
    "pane_incompativel": "A tela ativa do agente não aceita mensagens.",
    "buffer_indisponivel": "O canal não conseguiu preparar a mensagem.",
    "input_ocupado_ou_travado": "O campo de mensagem do agente está ocupado ou travado.",
    "input_nao_observavel": "O canal não conseguiu verificar o campo de mensagem.",
    "paste_falhou": "O canal não conseguiu colocar a mensagem no campo do agente.",
    "paste_nao_confirmado": "O canal não confirmou a mensagem no campo do agente.",
    "envio_nao_confirmado": "O canal não confirmou o envio da mensagem ao agente.",
    "envio_incerto": "Não deu para confirmar — confira na conversa",
    "erro_tmux": "O canal perdeu acesso à sessão do agente.",
}
# Motivos que provam que o pane não foi tocado: a recusa aconteceu antes de
# qualquer paste. O que não está aqui aconteceu depois — a mensagem pode ter
# entrado no agente sem que o canal conseguisse confirmar.
_REFUSALS_BEFORE_PASTE = frozenset(
    {
        "sessao_ausente",
        "pane_incompativel",
        "buffer_indisponivel",
        "input_ocupado_ou_travado",
        "input_nao_observavel",
    }
)
_RECOVERY_SUCCESS_OUTCOMES = frozenset(
    {
        (2, "input_vazio"),
        (3, "enter"),
        (4, "recolar_enter"),
    }
)


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    """Os três desfechos de um envio, onde antes havia um bool com dois.

    ``refused`` e ``uncertain`` eram ambos ``False``, e a diferença entre eles é
    prática: só ``refused`` prova que nada foi escrito no pane, e portanto só
    ele é seguro para reenviar sozinho. Reenviar um ``uncertain`` duplica a
    mensagem no agente.
    """

    outcome: Literal["delivered", "refused", "uncertain"]
    reason: str | None = None

    @property
    def delivered(self) -> bool:
        return self.outcome == "delivered"

    @property
    def safe_to_resend(self) -> bool:
        return self.outcome == "refused"

    @property
    def message(self) -> str | None:
        """O motivo em linguagem de operação, para log e para quem for exibir."""
        if self.reason is None:
            return None
        return _DELIVERY_FAILURE_MESSAGES.get(self.reason, "Falha desconhecida no canal.")


DELIVERED = DeliveryResult(outcome="delivered")


@dataclass(slots=True)
class _DeliveryTelemetry:
    text: str
    enter_attempts: int = 0
    last_snapshot: _PaneInputSnapshot | None = None

    def observe(self, snapshot: _PaneInputSnapshot) -> None:
        self.last_snapshot = snapshot


def _anota_tentativa(
    session_name: str, desfecho: delivery_log.Desfecho, motivo: str | None,
    telemetry: _DeliveryTelemetry | None = None,
) -> None:
    """Grava a tentativa pro denominador. Aditivo — nunca atrapalha a entrega.

    O caminho do banco é lido aqui, e não guardado no módulo, porque o teste
    aponta pra um arquivo temporário. Custa uma leitura de env por entrega.
    """
    try:
        from config import get_settings

        details = {}
        if telemetry is not None:
            snapshot = telemetry.last_snapshot
            # A caixa ainda pode conter o pedido. Guarde o estado, nunca o
            # texto da mensagem, nem quando o terminal o apresenta refluído.
            excerpt = None if snapshot is None else snapshot.content
            visible = _normalize_visible_text(excerpt or "")
            if snapshot is not None and (
                _snapshot_contains_payload(snapshot, telemetry.text)
                or (visible and visible in _normalize_visible_text(telemetry.text))
            ):
                excerpt = "[payload omitido]"
            details = {
                "text_hash": hashlib.sha256(telemetry.text.encode("utf-8")).hexdigest()[:16],
                "text_length": len(telemetry.text),
                "is_multiline": "\n" in telemetry.text,
                "enter_attempts": telemetry.enter_attempts,
                "last_snapshot_state": None if snapshot is None else snapshot.state,
                "last_snapshot_excerpt": excerpt,
            }
        delivery_log.registra_tentativa(
            get_settings().db_path, session_name, desfecho, motivo, **details
        )
    except Exception:  # noqa: BLE001 — telemetria não derruba mensagem do Rica
        log.exception("falhei ao anotar a tentativa de entrega: session=%s", session_name)


def _record_delivery_refusal(
    session_name: str, reason: str, telemetry: _DeliveryTelemetry | None = None,
) -> DeliveryResult:
    """Memoriza, alarma e devolve a recusa com o motivo que já era calculado."""
    now = time.time()
    with _DELIVERY_CHANNEL_RECORDS_GUARD:
        previous = _DELIVERY_CHANNEL_RECORDS.get(session_name)
        if previous is not None and not previous.delivering:
            blocked_since = previous.blocked_since or now
            consecutive_refusals = previous.consecutive_refusals + 1
        else:
            blocked_since = now
            consecutive_refusals = 1
        _DELIVERY_CHANNEL_RECORDS[session_name] = _DeliveryChannelRecord(
            delivering=False,
            reason=reason,
            consecutive_refusals=consecutive_refusals,
            blocked_since=blocked_since,
            last_attempt_at=now,
        )
    blocked_for_seconds = max(0, int(now - blocked_since))
    outcome: Literal["refused", "uncertain"] = (
        "refused" if reason in _REFUSALS_BEFORE_PASTE else "uncertain"
    )
    log.error(
        "canal de entrega bloqueado: slug=%s desfecho=%s motivo=%s detalhe=%s "
        "recusas_consecutivas=%d bloqueado_ha_segundos=%d",
        session_name,
        outcome,
        reason,
        _DELIVERY_FAILURE_MESSAGES.get(reason, "Falha desconhecida no canal."),
        consecutive_refusals,
        blocked_for_seconds,
    )
    _anota_tentativa(
        session_name, "recusado" if outcome == "refused" else "incerto", reason, telemetry
    )
    return DeliveryResult(outcome=outcome, reason=reason)


def _record_delivery_success(
    session_name: str, telemetry: _DeliveryTelemetry | None = None,
) -> DeliveryResult:
    now = time.time()
    with _DELIVERY_CHANNEL_RECORDS_GUARD:
        _DELIVERY_CHANNEL_RECORDS[session_name] = _DeliveryChannelRecord(
            delivering=True,
            reason=None,
            consecutive_refusals=0,
            blocked_since=None,
            last_attempt_at=now,
        )
    _anota_tentativa(session_name, "entregue", None, telemetry)
    return DELIVERED


def _record_delivery_recovery(session_name: str) -> None:
    """Marca o canal como saudável após um destravamento confirmado.

    O estado saudável compartilha a representação histórica de ``entregando``
    para manter o contrato do painel, mas não deve afirmar que uma mensagem
    nova foi entregue: o destravamento só recupera o canal.
    """
    now = time.time()
    with _DELIVERY_CHANNEL_RECORDS_GUARD:
        _DELIVERY_CHANNEL_RECORDS[session_name] = _DeliveryChannelRecord(
            delivering=True,
            reason=None,
            consecutive_refusals=0,
            blocked_since=None,
            last_attempt_at=now,
            recovered_without_delivery=True,
        )


def recovery_confirmado(result: dict[str, bool | int | str]) -> bool:
    """`True` só para os três desfechos positivos do degrau — a mesma checagem
    que decide se o canal de entrega se recupera decide também se o lifecycle
    preso pode ser limpo (router `destrava`, `agents.py`). Uma função só pros
    dois lados não divergirem."""
    outcome = (result.get("degrau"), result.get("acao"))
    return result.get("tmux_delivered") is True and outcome in _RECOVERY_SUCCESS_OUTCOMES


def _record_confirmed_recovery(
    session_name: str, result: dict[str, bool | int | str]
) -> dict[str, bool | int | str]:
    """Limpa o bloqueio apenas para os três desfechos positivos conhecidos."""
    if recovery_confirmado(result):
        _record_delivery_recovery(session_name)
    return result


def get_delivery_channel_state(session_name: str) -> dict[str, bool | int | str | None]:
    """Expõe o último estado conhecido em linguagem de operação, sem tmuxês."""
    now = time.time()
    with _DELIVERY_CHANNEL_RECORDS_GUARD:
        record = _DELIVERY_CHANNEL_RECORDS.get(session_name)

    if record is None:
        return {
            "estado": "sem_dados",
            "entregando": None,
            "outcome": None,
            "safe_to_resend": False,
            "motivo": None,
            "mensagem": "Ainda não houve tentativa de entrega desde que a API iniciou.",
            "recusas_consecutivas": 0,
            "bloqueado_desde": None,
            "bloqueado_ha_segundos": 0,
            "ultima_tentativa_em": None,
            "acao_recomendada": "Envie uma mensagem para confirmar o canal.",
        }

    if record.delivering:
        message = (
            "Canal recuperado; nenhuma nova mensagem foi entregue."
            if record.recovered_without_delivery
            else "A última entrega ao agente foi confirmada."
        )
        return {
            "estado": "entregando",
            "entregando": True,
            "outcome": "delivered",
            "safe_to_resend": False,
            "motivo": None,
            "mensagem": message,
            "recusas_consecutivas": 0,
            "bloqueado_desde": None,
            "bloqueado_ha_segundos": 0,
            "ultima_tentativa_em": int(record.last_attempt_at),
            "acao_recomendada": "Nenhuma ação necessária.",
        }

    blocked_since = record.blocked_since or record.last_attempt_at
    outcome = "refused" if record.reason in _REFUSALS_BEFORE_PASTE else "uncertain"
    return {
        "estado": "bloqueado",
        "entregando": False,
        "outcome": outcome,
        "safe_to_resend": outcome == "refused",
        "motivo": record.reason,
        "mensagem": _DELIVERY_FAILURE_MESSAGES.get(
            record.reason or "", "Falha desconhecida no canal."
        ),
        "recusas_consecutivas": record.consecutive_refusals,
        "bloqueado_desde": int(blocked_since),
        "bloqueado_ha_segundos": max(0, int(now - blocked_since)),
        "ultima_tentativa_em": int(record.last_attempt_at),
        "acao_recomendada": "Use 'Destravar agente' antes de enviar novamente.",
    }


class TmuxSessionBusyError(RuntimeError):
    """Outra operação do cockpit já controla o mesmo pane tmux."""


def _dispatch_lock_for(session_name: str) -> threading.Lock:
    """Retorna um lock único por sessão, inclusive sob criação concorrente."""
    with _DISPATCH_LOCKS_GUARD:
        lock = _DISPATCH_LOCKS.get(session_name)
        if lock is None:
            lock = threading.Lock()
            _DISPATCH_LOCKS[session_name] = lock
        return lock


def _acquire_dispatch_lock(session_name: str) -> threading.Lock:
    lock = _dispatch_lock_for(session_name)
    if not lock.acquire(timeout=_DISPATCH_LOCK_TIMEOUT_S):
        raise TmuxSessionBusyError(f"sessão tmux ocupada: {session_name}")
    return lock


_T = TypeVar("_T")


async def _run_tmux_operation(func: Callable[..., _T], *args: object) -> _T:
    loop = asyncio.get_running_loop()
    call = functools.partial(func, *args)
    return await loop.run_in_executor(_TMUX_EXECUTOR, call)

AgentCli = Literal["claude_code"]

# Socket tmux por sessão. Na Hostinger a frota inteira vive no socket default.
# Na Oracle o boot systemd (borges-agent@%i) sobe UM server tmux por agente em
# `tmux -L borges-<sessão>` — o socket default nem existe lá. Env
# COCKPIT_TMUX_SOCKET="borges-{session}" ativa a busca no socket nomeado, com
# fallback pro default (subsessões criadas pelo próprio cockpit moram lá).
_TMUX_SOCKET_TEMPLATE = os.getenv("COCKPIT_TMUX_SOCKET", "").strip()


def _named_socket(session_name: str) -> str:
    configured = get_settings().tmux_socket_overrides
    if not configured:
        return _TMUX_SOCKET_TEMPLATE.format(session=session_name)
    overrides = json.loads(configured)
    if not isinstance(overrides, dict):
        raise ValueError("GB_TMUX_SOCKET_OVERRIDES exige um objeto JSON")
    value = overrides.get(session_name, _TMUX_SOCKET_TEMPLATE.format(session=session_name))
    if not isinstance(value, str) or (value and not re.fullmatch(r"[a-zA-Z0-9_-]+", value)):
        raise ValueError("socket tmux inválido")
    return value


def _configured_named_socket_names() -> list[str]:
    """Descobre sockets configurados sem consultar uma vez por agente."""
    configured = get_settings().tmux_socket_overrides
    if configured:
        overrides = json.loads(configured)
        if not isinstance(overrides, dict):
            raise ValueError("GB_TMUX_SOCKET_OVERRIDES exige um objeto JSON")
        explicit = {_named_socket(name) for name in overrides}
        if not _TMUX_SOCKET_TEMPLATE:
            return sorted(explicit)
        tmux_tmpdir = Path(os.getenv("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
        pattern = _TMUX_SOCKET_TEMPLATE.replace("{session}", "*")
        return sorted(explicit | {p.name for p in tmux_tmpdir.glob(pattern) if p.is_socket()})
    if not _TMUX_SOCKET_TEMPLATE:
        return []
    if "{session}" not in _TMUX_SOCKET_TEMPLATE:
        return [_TMUX_SOCKET_TEMPLATE]
    tmux_tmpdir = Path(os.getenv("TMUX_TMPDIR", "/tmp")) / f"tmux-{os.getuid()}"
    pattern = _TMUX_SOCKET_TEMPLATE.replace("{session}", "*")
    return sorted(path.name for path in tmux_tmpdir.glob(pattern) if path.is_socket())


def _session_inventory_from_server(server: libtmux.Server) -> TmuxSessionInventory:
    """Lê presença da sessão e do CLI pelo snapshot de panes do tmux.

    ``pane_dead`` impede que um pane retido por ``remain-on-exit`` conte como
    processo vivo. ``pane_current_command`` distingue o shell inicial
    (``pane_pid``) do processo em foreground, que é o sinal útil aqui.
    """
    pane_format = "#{session_name}\t#{pane_dead}\t#{pane_current_command}"
    result = server.cmd("list-panes", "-a", f"-F{pane_format}")
    if result.returncode == 0:
        sessions: set[str] = set()
        claude_process_sessions: set[str] = set()
        for line in result.stdout:
            try:
                session_name, pane_dead, current_command = line.split("\t", 2)
            except ValueError as exc:
                raise libtmux_exc.LibTmuxException(
                    f"formato inesperado de list-panes: {line!r}"
                ) from exc
            if not session_name:
                continue
            sessions.add(session_name)
            if pane_dead == "0" and current_command in _CLAUDE_PANE_COMMANDS:
                claude_process_sessions.add(session_name)
        return TmuxSessionInventory(sessions, claude_process_sessions)

    error = "\n".join(result.stderr).strip()
    # Ausência do próprio servidor/socket confirma que não há sessões nele.
    if "no server running" in error.lower() or "no such file or directory" in error.lower():
        return TmuxSessionInventory(set(), set())
    raise libtmux_exc.LibTmuxException(error or "falha ao listar sessões tmux")


#: `list-panes` em voo ao mesmo tempo: cada um é um subprocesso.
_INVENTARIO_EM_PARALELO = 4


def _list_session_inventory_sync(session_name: str | None = None) -> TmuxSessionInventory:
    """Inventaria sessões e CLIs dos sockets sem consulta por agente.

    Na Hostinger, lê somente o server default. Na Oracle, descobre de uma vez
    os sockets ``borges-*`` no diretório tmux e lê cada server encontrado; o
    default também entra porque hospeda subsessões criadas pelo cockpit.

    Erro de observação é propagado: falha de permissão/comando não pode virar
    conjunto vazio e marcar falsamente toda a frota como offline. Socket ou
    server comprovadamente ausente equivale corretamente a zero sessões.

    Com ``session_name``, lê só o socket dela e o default: serve para quem
    pergunta por um agente e não responde nada sobre os outros.
    """
    if session_name and (_TMUX_SOCKET_TEMPLATE or get_settings().tmux_socket_overrides):
        named_socket_names = [_named_socket(session_name)]
    else:
        named_socket_names = _configured_named_socket_names()
    servers = [libtmux.Server(socket_name=name) for name in named_socket_names]
    servers.append(libtmux.Server())
    # `map` relança a falha de qualquer socket: nunca sai inventário parcial.
    with ThreadPoolExecutor(max_workers=_INVENTARIO_EM_PARALELO) as pool:
        inventories = list(pool.map(_session_inventory_from_server, servers))
    return TmuxSessionInventory(
        set().union(*(i.sessions for i in inventories)),
        set().union(*(i.claude_process_sessions for i in inventories)),
    )


async def list_session_inventory(session_name: str | None = None) -> TmuxSessionInventory:
    """Retorna presença de sessões e CLIs sem bloquear o event loop."""
    args = (session_name,) if session_name else ()
    return await asyncio.to_thread(_list_session_inventory_sync, *args)


def _list_session_names_sync() -> set[str]:
    """Compatibilidade: retorna somente os nomes do inventário completo."""
    return _list_session_inventory_sync().sessions


async def list_session_names() -> set[str]:
    """Compatibilidade: retorna somente as sessões tmux existentes."""
    return await asyncio.to_thread(_list_session_names_sync)


def _server_for(session_name: str) -> libtmux.Server:
    if _TMUX_SOCKET_TEMPLATE or get_settings().tmux_socket_overrides:
        named = libtmux.Server(
            socket_name=_named_socket(session_name)
        )
        try:
            if named.has_session(session_name):
                return named
        except libtmux_exc.LibTmuxException:
            pass
    return libtmux.Server()

_BOOTSTRAP_TIMEOUT_S = 15.0
_BOOTSTRAP_POLL_INTERVAL_S = 0.25
# Retomar conversa NÃO é bootstrap. Subir uma TUI vazia leva segundos; subir
# `--resume` de uma conversa real leva o tempo de ler o JSONL inteiro e
# redesenhar a tela — o do Daniel tem 11 MB. Com os 15 s do bootstrap, o
# `restart_claude_with_resume` matava o pane, subia o processo certo e mesmo
# assim devolvia `confirmed=False` porque a âncora ainda não tinha aparecido;
# a UI dizia "não voltou de pé", o Rica clicava de novo e o segundo clique
# matava a retomada do primeiro. O teste que liberou o botão rodou no canário,
# de conversa curta, e por isso passou. Sessão real precisa de outra régua.
_RESUME_TIMEOUT_S = 90.0
# 0,25 s × 90 s = 360 rodadas de `capture-pane`+`refresh` competindo com a TUI
# justamente enquanto ela carrega. Espaçar não atrasa o recibo de forma
# perceptível e devolve CPU pra quem está desenhando a tela.
_RESUME_POLL_INTERVAL_S = 0.75
_RELAUNCH_PROCESS_EXIT_TIMEOUT_S = 5.0
_PANE_EXCERPT_TIMEOUT_S = 0.5
_PANE_EXCERPT_LINES = 12
_PANE_EXCERPT_MAX_CHARS = 1200
_REPOS_ROOT = Path("/home/clawd/repos").resolve()
_UNSAFE_WORKSPACE_CHARS = re.compile(r"[;&|\n\r\0]")
_MODEL_PATTERN = re.compile(r"[a-z0-9.\-]{1,80}")
#: Valor de `--channels`: `plugin:<nome>@<origem>`. Estreito de propósito — o
#: valor vem do `/proc/<pid>/cmdline` e vai parar num comando de shell.
_CHANNEL_VALUE_PATTERN = re.compile(r"[A-Za-z0-9_.:@\-]{1,120}")
_CLAUDE_ENCODED_CWD_CHARS = re.compile(r"[^a-zA-Z0-9]")
_ANSI_ESCAPE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_SGR_ESCAPE = re.compile(r"\x1b\[([0-9;:]*)m")
_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# Variante que preserva ESC (0x1b) pra `preserve_ansi=True` — strippar o ESC
# anula as escape sequences ANSI (vira `[31m...` literal no front).
_CONTROL_CHARS_KEEP_ESC = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1a\x1c-\x1f\x7f]")
_INPUT_PROMPT_MARKERS = ("❯", "›")
_PASTED_TEXT_MARKER = re.compile(r"\[Pasted text #[^]]+]")
# O CC reconhece path de imagem dentro do texto colado, remove o path do input e
# põe `[Image #N]` no lugar. Quem procurar o path de volta no pane nunca acha.
_IMAGE_ATTACHMENT_MARKER = re.compile(r"\[Image #\d+]")
_SWALLOWED_IMAGE_PATH = re.compile(
    r"(?mi)^[ \t]*/\S+\.(?:png|jpe?g|gif|webp|bmp|heic|heif|svg)[ \t]*$"
)
_SESSION_ID_PATTERN = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
_BANNER_PATTERNS: dict[AgentCli, re.Pattern[str]] = {
    "claude_code": re.compile(r"╭|Claude Code v\d"),
}

_CLI_COMMANDS = {
    "claude_code": lambda m: f"claude --dangerously-skip-permissions --model {shlex.quote(m)}",
}

#: Como o Ligar retoma a conversa. `--continue` pega a última do workspace sem
#: precisar de ID — diferente do `--resume <id>` do relaunch, que exige um JSONL
#: já persistido e uma âncora visível no pane. Aqui não há pane pra conferir.
_FLAG_CONTINUE = "--continue"

#: Cerca de memória por sessão, espelhando `ze-shared/scripts/subir-frota.sh`.
#: O slice é o teto do conjunto (`MemoryHigh=5G`/`MemoryMax=6G`); sem teto por
#: sessão, uma só consome tudo e estrangula as outras. `MemoryHigh` é throttle,
#: não kill — de propósito: `MemoryMax` faria o OOM killer escolher o maior
#: processo do cgroup, que numa sessão com contexto grande é o próprio `claude`.
#:
#: Sem este prefixo a sessão relançada pelo painel nascia em `app.slice`, fora da
#: cerca, e ficava assim até o próximo boot da VPS — foi o que deixou o `pavan`
#: sem freio nenhum em 07/08/2026 e trocou throttle por OOM kill no meio de um
#: fan-out. O boot da frota sempre embrulhou; o relaunch, não.
_MEMORY_FENCE_SLICE = "borges-frota.slice"
_MEMORY_HIGH_DEFAULT = "1500M"
#: O pavan orquestra — faz fan-out de subagente, e subagente dele abre neto.
#: Pior pico medido nos de execução: 701 MiB; num fan-out de 5 dele: 2410 MiB.
_MEMORY_HIGH_POR_SESSAO = {"pavan": "3G"}


def _memory_fence_prefix(session_name: str) -> str:
    """Embrulho que prende o processo (e tudo que ele spawna) na cerca.

    `session_name` só indexa um dicionário de literais — nada dele entra na
    string do shell, então não há superfície de injeção aqui.
    """
    memory_high = _MEMORY_HIGH_POR_SESSAO.get(session_name, _MEMORY_HIGH_DEFAULT)
    return (
        f"systemd-run --user --scope --slice={_MEMORY_FENCE_SLICE} "
        f"-p MemoryHigh={memory_high} -- "
    )


class _PaneInputSnapshot(NamedTuple):
    state: Literal["empty", "armed", "unknown"]
    content: str


def _is_input_border(line: str) -> bool:
    stripped = line.strip()
    return len(stripped) >= 10 and set(stripped) <= {"─", "━", "-"}


def _sgr_dim_state(sequence: str, dim: bool) -> bool:
    """Aplica ao estado dim somente parâmetros SGR relevantes."""
    raw_params = sequence[2:-1]
    params = raw_params.split(";") if raw_params else ["0"]
    index = 0
    while index < len(params):
        raw_param = params[index]
        # Forma com dois-pontos mantém subparâmetros no mesmo item. Nenhuma
        # variante de dim usa subparâmetro, então não a confunda com SGR 2.
        if ":" in raw_param:
            index += 1
            continue
        try:
            param = int(raw_param or "0")
        except ValueError:
            index += 1
            continue

        # 38/48/58 introduzem cor estendida. Em ``38;2;r;g;b``, o 2 é modo
        # RGB, não dim; consuma a sequência inteira antes de continuar.
        if param in {38, 48, 58} and index + 1 < len(params):
            try:
                color_mode = int(params[index + 1])
            except ValueError:
                index += 1
                continue
            if color_mode == 5:
                index += 3
                continue
            if color_mode == 2:
                index += 5
                continue
        if param == 0:
            dim = False
        elif param == 2:
            dim = True
        elif param == 22:
            dim = False
        index += 1
    return dim


def _styled_input_content(lines: list[str]) -> tuple[str, bool]:
    """Remove ANSI e informa se todo glifo do input estava sob SGR dim."""
    output: list[str] = []
    dim_by_char: list[bool] = []
    dim = False
    saw_sgr = False
    content_started = False
    separator_pending = False

    for line_number, line in enumerate(lines):
        if line_number and content_started:
            output.append("\n")
            dim_by_char.append(dim)
        position = 0
        while position < len(line):
            escape = _ANSI_ESCAPE.match(line, position)
            if escape is not None:
                sequence = escape.group(0)
                if _SGR_ESCAPE.fullmatch(sequence):
                    saw_sgr = True
                    dim = _sgr_dim_state(sequence, dim)
                position = escape.end()
                continue

            char = line[position]
            position += 1
            if not content_started:
                if char.isspace():
                    continue
                if char in _INPUT_PROMPT_MARKERS:
                    content_started = True
                    separator_pending = True
                continue
            if separator_pending:
                separator_pending = False
                if char in {" ", "\u00a0"}:
                    continue
            output.append(char)
            dim_by_char.append(dim)

    content = "".join(output).rstrip()
    visible_styles = [
        char_dim
        for char, char_dim in zip(
            output[: len(content)], dim_by_char[: len(content)], strict=True
        )
        if not char.isspace()
    ]
    entirely_dim = saw_sgr and bool(visible_styles) and all(visible_styles)
    return content, entirely_dim


def _capture_pane_with_sgr_fallback(
    pane: libtmux.Pane,
    *,
    start: int,
    end: int | None,
    join_wrapped: bool,
) -> tuple[list[str], bool]:
    """Prefere ``capture-pane -e`` e degrada para a captura antiga."""
    try:
        lines = pane.capture_pane(
            start=start,
            end=end,
            escape_sequences=True,
            join_wrapped=join_wrapped,
        )
        return lines, any(_SGR_ESCAPE.search(line) for line in lines)
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return (
            pane.capture_pane(
                start=start,
                end=end,
                escape_sequences=False,
                join_wrapped=join_wrapped,
            ),
            False,
        )


def _capture_input_snapshot(pane: libtmux.Pane) -> _PaneInputSnapshot:
    """Lê somente a caixa de input que contém o cursor atual.

    ``unknown`` é uma falha transitória de observação: durante renderização,
    spinner ou resize o contorno pode desaparecer por alguns frames. Callers
    devem repetir até o próprio teto, nunca converter um frame em diagnóstico.
    """
    try:
        position = pane.cmd("display-message", "-p", "#{cursor_x}\t#{cursor_y}")
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return _PaneInputSnapshot("unknown", "")
    if position.returncode != 0 or not position.stdout:
        return _PaneInputSnapshot("unknown", "")
    try:
        cursor_x, cursor_y = map(int, position.stdout[0].split("\t", 1))
        pane_height = int(pane.pane_height)
    except (TypeError, ValueError):
        return _PaneInputSnapshot("unknown", "")

    try:
        styled_lines, sgr_available = _capture_pane_with_sgr_fallback(
            pane,
            start=0,
            end=max(0, pane_height - 1),
            join_wrapped=False,
        )
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return _PaneInputSnapshot("unknown", "")
    if not styled_lines or cursor_y >= len(styled_lines):
        return _PaneInputSnapshot("unknown", "")
    lines = [_ANSI_ESCAPE.sub("", line) for line in styled_lines]

    bottom_border = next(
        (row for row in range(cursor_y + 1, len(lines)) if _is_input_border(lines[row])),
        None,
    )
    if bottom_border is None:
        return _PaneInputSnapshot("unknown", "")

    top_border = next(
        (row for row in range(cursor_y - 1, -1, -1) if _is_input_border(lines[row])),
        None,
    )
    search_start = top_border + 1 if top_border is not None else 0
    prompt_row = next(
        (
            row
            for row in range(cursor_y, search_start - 1, -1)
            if lines[row].lstrip().startswith(_INPUT_PROMPT_MARKERS)
        ),
        None,
    )
    if prompt_row is None:
        return _PaneInputSnapshot("unknown", "")

    try:
        # Segunda captura une somente soft-wraps do terminal. Assim o degrau 4
        # pode recolar o mesmo texto sem inserir quebras visuais artificiais.
        if sgr_available:
            styled_content_lines, content_has_sgr = _capture_pane_with_sgr_fallback(
                pane,
                start=prompt_row,
                end=bottom_border - 1,
                join_wrapped=True,
            )
        else:
            styled_content_lines = pane.capture_pane(
                start=prompt_row,
                end=bottom_border - 1,
                escape_sequences=False,
                join_wrapped=True,
            )
            content_has_sgr = False
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return _PaneInputSnapshot("unknown", "")
    if not styled_content_lines:
        return _PaneInputSnapshot("unknown", "")
    content_lines = [_ANSI_ESCAPE.sub("", line) for line in styled_content_lines]
    first = content_lines[0].lstrip()
    if not first.startswith(_INPUT_PROMPT_MARKERS):
        return _PaneInputSnapshot("unknown", "")
    after_prompt = first[1:]
    if after_prompt.startswith((" ", "\u00a0")):
        after_prompt = after_prompt[1:]
    content_lines[0] = after_prompt
    # Ink/Claude preenche o resto da última linha com espaços (em pane 220 col,
    # um texto curto volta com ~190 espaços). Eles são células de layout, não
    # input; soft-wraps já foram unidos acima, então retire só a cauda final.
    content = "\n".join(content_lines).rstrip()
    styled_content, entirely_dim = _styled_input_content(styled_content_lines)
    if content_has_sgr and styled_content == content and entirely_dim:
        return _PaneInputSnapshot("empty", content)
    # Cursor em x=2 não basta: no incidente real o CC deixou texto visível
    # armado enquanto reportava o cursor no começo da caixa. Conteúdo vence a
    # posição para não declarar submissão falsa.
    if cursor_y == prompt_row and cursor_x <= 2 and not _normalize_visible_text(content):
        return _PaneInputSnapshot("empty", content)
    return _PaneInputSnapshot("armed", content)


def _input_is_fully_visible_single_line(pane: libtmux.Pane, expected: str) -> bool:
    """Prova conservadora antes de C-u: uma única linha física, inteira visível.

    Texto multilinha, soft-wrapped ou com o início rolado para fora da caixa
    falha fechado. O degrau 4 é um último recurso; é preferível deixar o input
    intacto a reconstruí-lo a partir de uma captura parcial.
    """
    # ASCII permite relacionar bytes visíveis a células do terminal sem
    # adivinhar largura de emoji/combining chars. Nos demais casos, falha
    # fechado: o degrau 4 é opcional e destrutivo.
    if not expected or "\n" in expected or not expected.isascii():
        return False
    try:
        position = pane.cmd("display-message", "-p", "#{cursor_x}\t#{cursor_y}")
        if position.returncode != 0 or not position.stdout:
            return False
        cursor_x, cursor_y = map(int, position.stdout[0].split("\t", 1))
        pane_height = int(pane.pane_height)
        pane_width = int(pane.pane_width)
        styled_lines, _ = _capture_pane_with_sgr_fallback(
            pane,
            start=0,
            end=max(0, pane_height - 1),
            join_wrapped=False,
        )
    except (
        libtmux_exc.LibTmuxException,
        AttributeError,
        IndexError,
        TypeError,
        ValueError,
    ):
        return False

    lines = [_ANSI_ESCAPE.sub("", line) for line in styled_lines]
    if cursor_y >= len(lines):
        return False
    bottom_border = next(
        (row for row in range(cursor_y + 1, len(lines)) if _is_input_border(lines[row])),
        None,
    )
    prompt_row = next(
        (
            row
            for row in range(cursor_y, -1, -1)
            if lines[row].lstrip().startswith(_INPUT_PROMPT_MARKERS)
        ),
        None,
    )
    if prompt_row is None or bottom_border != prompt_row + 1 or cursor_y != prompt_row:
        return False
    visible, _ = _styled_input_content([styled_lines[prompt_row]])
    expected_cursor_x = len(visible) + 2
    return (
        visible == expected
        and cursor_x == expected_cursor_x
        and cursor_x < pane_width - 1
    )


def _normalize_visible_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.replace("\u00a0", " ")).strip()


def _snapshot_contains_payload(snapshot: _PaneInputSnapshot, text: str) -> bool:
    if snapshot.state != "armed":
        return False
    visible = _normalize_visible_text(snapshot.content)
    expected = _normalize_visible_text(text)
    if _PASTED_TEXT_MARKER.search(snapshot.content):
        return True
    if _IMAGE_ATTACHMENT_MARKER.search(snapshot.content):
        # O path some do input; cabeçalho e legenda continuam visíveis e ainda
        # provam a colagem. Sem isto, todo envio de foto morre em
        # `paste_nao_confirmado` com o texto largado no terminal.
        expected = _normalize_visible_text(_SWALLOWED_IMAGE_PATH.sub("", text))
    if not expected:
        return False
    needle = expected if len(expected) <= 160 else expected[-80:]
    return needle in visible


def _snapshot_proves_owned_payload(snapshot: _PaneInputSnapshot, text: str) -> bool:
    """Versão estrita para C-u: marcador genérico não prova propriedade."""
    return (
        snapshot.state == "armed"
        and not _PASTED_TEXT_MARKER.search(snapshot.content)
        and snapshot.content == text
    )


def _count_payload_prompt_lines(pane: libtmux.Pane, text: str) -> int | None:
    """Conta ocorrências visíveis do payload em prompts já transcritos."""
    expected = _normalize_visible_text(text)
    if not expected or "\n" in text:
        return None
    needle = expected if len(expected) <= 160 else expected[-80:]
    try:
        position = pane.cmd("display-message", "-p", "#{cursor_x}\t#{cursor_y}")
        cursor_y = (
            int(position.stdout[0].split("\t", 1)[1])
            if position.returncode == 0 and position.stdout
            else None
        )
        lines = pane.capture_pane(
            start=0,
            end=max(0, int(pane.pane_height) - 1),
            escape_sequences=False,
            join_wrapped=False,
        )
    except (
        libtmux_exc.LibTmuxException,
        AttributeError,
        IndexError,
        TypeError,
        ValueError,
    ):
        return None
    count = 0
    for row, line in enumerate(lines):
        stripped = line.lstrip()
        if not stripped.startswith(_INPUT_PROMPT_MARKERS):
            continue
        # A caixa editável atual também começa com ❯/›. Ela não é recibo de
        # submissão e fica delimitada por bordas horizontais; não a conte.
        if cursor_y is not None and row <= cursor_y:
            bottom_border = next(
                (
                    index
                    for index in range(cursor_y + 1, len(lines))
                    if _is_input_border(lines[index])
                ),
                None,
            )
            nearer_prompt = any(
                candidate.lstrip().startswith(_INPUT_PROMPT_MARKERS)
                for candidate in lines[row + 1 : cursor_y + 1]
            )
            if bottom_border is not None and not nearer_prompt:
                continue
        block = [stripped[1:].lstrip(" \u00a0")]
        for continuation in lines[row + 1 :]:
            if _is_input_border(continuation):
                break
            if continuation.lstrip().startswith(_INPUT_PROMPT_MARKERS):
                break
            block.append(continuation.rstrip())
        if needle in _normalize_visible_text("\n".join(block)):
            count += 1
    return count


def _wait_for_input(
    pane: libtmux.Pane,
    predicate: Callable[[_PaneInputSnapshot], bool],
    deadline: float,
    *,
    incompatible: Callable[[_PaneInputSnapshot], bool] | None = None,
    on_snapshot: Callable[[_PaneInputSnapshot], None] | None = None,
) -> _PaneInputSnapshot | None:
    """Espera um snapshot útil; ``unknown`` sempre permanece transitório."""
    incompativel_desde: float | None = None
    while time.monotonic() < deadline:
        snapshot = _capture_input_snapshot(pane)
        if on_snapshot is not None:
            on_snapshot(snapshot)
        if predicate(snapshot):
            return snapshot
        if snapshot.state != "unknown" and incompatible and incompatible(snapshot):
            agora = time.monotonic()
            if incompativel_desde is None:
                incompativel_desde = agora
            if agora - incompativel_desde >= _INCOMPATIVEL_FIRME_S:
                return None
        elif snapshot.state != "unknown":
            incompativel_desde = None
        time.sleep(_SUBMIT_POLL_INTERVAL_S)
    return None


def _create_empty_session_sync(session_name: str) -> None:
    # Criação deliberada no socket default: sessão nova é sempre do cockpit
    # (subsessão); os sockets nomeados pertencem ao borges-agent@ do systemd.
    server = libtmux.Server()
    try:
        server.new_session(session_name=session_name, detached=True, kill_session=False)
    except libtmux_exc.LibTmuxException:
        raise


async def create_empty_session(session_name: str) -> None:
    """Cria uma sessão tmux vazia, sem bootar CLI dentro dela."""
    await asyncio.to_thread(_create_empty_session_sync, session_name)


def _bootstrap_cli_in_session_sync(
    session_name: str,
    workspace_path: str,
    cli: AgentCli,
    model: str,
    *,
    resume_session_id: str | None = None,
) -> dict[str, bool]:
    resolved_workspace, command = _prepare_cli_launch(
        session_name,
        workspace_path,
        cli,
        model,
        resume_session_id=resume_session_id,
    )

    server = _server_for(session_name)
    if not server.has_session(session_name):
        return {"attempted": False, "confirmed": False}

    session = server.sessions.get(session_name=session_name)
    pane = session.active_pane
    # defense-in-depth pre-shlex
    pane.send_keys(f"cd {shlex.quote(str(resolved_workspace))}")
    pane.send_keys(command)
    return _wait_for_cli_banner(pane, cli)


def _wait_for_cli_banner(pane: libtmux.Pane, cli: AgentCli) -> dict[str, bool]:
    pattern = _BANNER_PATTERNS[cli]
    deadline = time.monotonic() + _BOOTSTRAP_TIMEOUT_S
    while time.monotonic() < deadline:
        output = "\n".join(pane.capture_pane(escape_sequences=True, join_wrapped=True))
        if pattern.search(_ANSI_ESCAPE.sub("", output)):
            return {"attempted": True, "confirmed": True}
        time.sleep(_BOOTSTRAP_POLL_INTERVAL_S)

    return {"attempted": True, "confirmed": False}


def _validate_launch_workspace(workspace_path: str) -> Path:
    if _UNSAFE_WORKSPACE_CHARS.search(workspace_path):
        raise libtmux_exc.LibTmuxException("workspace_path contém caracteres inseguros")
    return validate_workspace(workspace_path, _REPOS_ROOT)


def _prepare_cli_launch(
    session_name: str,
    workspace_path: str,
    cli: AgentCli,
    model: str,
    *,
    resume_session_id: str | None = None,
) -> tuple[Path, str]:
    """Valida tudo e monta o comando antes de qualquer ação destrutiva."""
    if not _MODEL_PATTERN.fullmatch(model):
        raise ValueError(f"model inválido: {model}")
    resolved_workspace = _validate_launch_workspace(workspace_path)

    try:
        command = _CLI_COMMANDS[cli](model)
    except KeyError as e:
        raise libtmux_exc.LibTmuxException(f"cli inválido: {cli}") from e
    if resume_session_id is not None:
        if cli != "claude_code" or not _SESSION_ID_PATTERN.fullmatch(resume_session_id):
            raise ValueError("session_id inválido para claude --resume")
        command += f" --resume {shlex.quote(resume_session_id)}"
    return resolved_workspace, _memory_fence_prefix(session_name) + command


def _claude_resume_jsonl_path(workspace: Path, session_id: str) -> Path:
    """Resolve o JSONL que o Claude Code indexa para este cwd exato."""
    encoded_cwd = _CLAUDE_ENCODED_CWD_CHARS.sub("-", str(workspace))
    return Path.home() / ".claude" / "projects" / encoded_cwd / f"{session_id}.jsonl"


def _conversation_resume_anchors(jsonl_path: Path) -> list[str]:
    """Extrai textos recentes que precisam reaparecer na TUI retomada.

    O JSONL do Claude Code não tem schema público estável. O parser portanto
    ignora linhas/campos desconhecidos e aceita conteúdo textual direto ou em
    blocos ``{"type": "text", "text": ...}``.
    """
    anchors: list[str] = []
    try:
        lines = jsonl_path.read_text(errors="replace").splitlines()
    except OSError:
        return anchors

    for raw_line in reversed(lines):
        try:
            entry = json.loads(raw_line)
        except (json.JSONDecodeError, TypeError):
            continue
        if not isinstance(entry, dict):
            continue
        if entry.get("type") not in {"user", "assistant"}:
            continue
        message = entry.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        texts: list[str] = []
        if isinstance(content, str):
            texts.append(content)
        elif isinstance(content, list):
            texts.extend(
                block["text"]
                for block in content
                if isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            )
        for text in reversed(texts):
            normalized = _normalize_visible_text(text)
            if len(normalized) >= 24 and normalized not in anchors:
                anchors.append(normalized)
        if len(anchors) >= 8:
            break
    return anchors


def _pane_owner_pids(pane_pid: int) -> set[int]:
    """Lê os PIDs do shell do pane e do processo foreground no Linux."""
    try:
        stat = Path(f"/proc/{pane_pid}/stat").read_text()
        fields = stat[stat.rfind(")") + 2 :].split()
        foreground_group = int(fields[5])
    except (IndexError, OSError, ValueError):
        return {pane_pid}
    return {pid for pid in (pane_pid, foreground_group) if pid > 0}


#: Flags que ligam os canais de mensagem do Claude Code. Cada uma recebe um
#: valor no argumento seguinte.
_CHANNEL_FLAGS = ("--channels", "--dangerously-load-development-channels")

#: Canal que TODO agente da frota sobe no boot — `ze-shared/scripts/subir-frota.sh`
#: usa este literal nas linhas de lançamento. Serve de piso
#: quando o processo vivo não tem nada pra copiar; sem ele, mudez vira estado
#: absorvente (ver `_pane_channel_flags`).
_CANAL_PADRAO = "--channels plugin:telegram@claude-plugins-official"

#: Agentes Claude Code que `subir-frota.sh` sobe SEM `--channels` de propósito
#: (`subir_canario`: "Orquestrado só pelo Pavan via tmux/cockpit — sem canal
#: Telegram próprio"). Pra estes, processo vivo sem canal é o estado CORRETO,
#: não perda a recuperar — o piso canônico não pode se aplicar aqui.
#:
#: Achado 14/08: o Canário relançado (botão Resume) caía no piso canônico
#: igual ao Daniel mudo, ganhando `--channels plugin:telegram@...` que nunca
#: pediu. Sem `TELEGRAM_STATE_DIR` próprio (nunca setado, então nada pra
#: `_PRESERVED_ENV_VARS` preservar), o plugin dele caiu no dir legado — o
#: MESMO que o Daniel usa por não ter o seu (ver `_PRESERVED_ENV_VARS`). Dois
#: agentes fazendo `getUpdates` no mesmo bot: o Telegram entrega cada
#: atualização a um poller só, e o áudio do Rica ia ora pra um, ora pro outro.
_AGENTES_SEM_CANAL_POR_DESENHO = frozenset({"canario"})


def _pane_channel_flags(pane_pid: int, session_name: str) -> str:
    """Lê do processo vivo as flags de canal, pra o relaunch não emudecer o agente.

    `_CLI_COMMANDS` monta o comando do zero e não conhece canal nenhum. Sem
    isto, relançar deixava o agente SURDO no Telegram: o outbound continuava
    funcionando (o plugin responde de dentro do turno), mas o poller de
    entrada nunca subia — mensagem do Rica sumia sem deixar rastro, e o
    `getWebhookInfo` mostrava `pending=0` porque ninguém estava buscando.
    Foi o que aconteceu com o Daniel em 02/08: dois cliques no botão de
    relançar e ele parou de receber áudio, sem nenhum sinal na tela.

    Ler do processo em vez de fixar no `agents.yaml` é de propósito — o Pavan
    carrega um canal de desenvolvimento a mais, e o que precisa voltar de pé
    é exatamente o que estava rodando, não o que a config imagina. Mas
    "processo vivo sem canal" tem DOIS significados opostos que o `/proc`
    sozinho não distingue: o Daniel perdeu o canal por acidente (bug a
    corrigir); o Canário nunca teve um, por desenho (silêncio a preservar).
    `session_name` resolve a ambiguidade pelos poucos agentes onde ela existe
    — não é a mesma coisa que abandonar a leitura do processo.
    """
    candidate_pids = [pane_pid]
    try:
        stat = Path(f"/proc/{pane_pid}/stat").read_text()
        fields = stat[stat.rfind(")") + 2 :].split()
        foreground_group = int(fields[5])
        if foreground_group > 0:
            candidate_pids.insert(0, foreground_group)
    except (IndexError, OSError, ValueError):
        pass

    for candidate_pid in candidate_pids:
        try:
            raw = Path(f"/proc/{candidate_pid}/cmdline").read_bytes()
        except OSError:
            continue
        argv = [arg for arg in raw.decode(errors="replace").split("\0") if arg]
        if not any("claude" in arg for arg in argv):
            continue
        recovered: list[str] = []
        for index, arg in enumerate(argv):
            if arg not in _CHANNEL_FLAGS or index + 1 >= len(argv):
                continue
            value = argv[index + 1]
            # O valor é um identificador de plugin (`plugin:telegram@...`), não
            # caminho nem texto livre. Recusar o resto fecha a porta pra um
            # cmdline adulterado virar comando no shell do relaunch.
            if not _CHANNEL_VALUE_PATTERN.fullmatch(value):
                continue
            recovered.append(f"{arg} {shlex.quote(value)}")
        if recovered:
            return " " + " ".join(recovered)
    # Nada pra copiar — processo já estava mudo, ou o `/proc` não abriu. Pros
    # agentes que nunca tiveram canal por desenho, mudo É o estado correto.
    if session_name in _AGENTES_SEM_CANAL_POR_DESENHO:
        return ""
    # Devolver vazio aqui fazia o relaunch nascer mudo e a próxima leitura achar o
    # mesmo vazio: quem caía nunca voltava sozinho, e relançar (o conserto) virava o
    # que mantinha a falta. O piso canônico quebra o ciclo. Continua valendo a
    # regra do docstring — o processo vivo manda; isto é último recurso, e por
    # isso não conhece canal de desenvolvimento, só o que os 7 sobem no boot.
    return " " + _CANAL_PADRAO


#: Env vars do processo antigo que precisam sobreviver ao relaunch. Diferente
#: de `_CHANNEL_FLAGS` (argumento de CLI, não env var — continua lido do
#: `cmdline`), estas viajam pelo mecanismo nativo do tmux (`set-environment`/
#: `show-environment`, testado empiricamente: tmux 3.4 injeta a env da sessão
#: em qualquer window nova) em vez de virarem prefixo `VAR=valor` costurado
#: na string do comando — um lugar só pra crescer a lista, sem função nova
#: por variável nem `shlex.quote` acumulando por cada entrada.
#:
#: As 7 `ANTHROPIC_*` são o roteamento inteiro dos motores não-Anthropic
#: (sem elas o `claude` relançado bate na API da Anthropic de verdade).
#: Agente sem essas vars simplesmente não as tem no `/proc/<pid>/environ` —
#: `_pane_environment_snapshot` não força vazio, e o loop chamador faz
#: `unset_environment` (no-op se a sessão nunca teve a var).
_PRESERVED_ENV_VARS = (
    "PATH",
    "TELEGRAM_STATE_DIR",
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_BASE_URL",
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_FABLE_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
)


def _pane_environment_snapshot(
    pane_pid: int, names: tuple[str, ...]
) -> dict[str, str]:
    """Lê do `/proc/<pid>/environ` do processo foreground os `names` pedidos.

    Uma passada só resolve todas as vars de uma vez — mesma lógica de
    candidatos (pane vs. grupo foreground) que `_pane_channel_flags` usa pra
    args de CLI, aqui aplicada a env vars. Nome ausente no processo antigo
    simplesmente não entra no dict (sem forçar vazio) — quem chama decide se
    isso vira `unset` ou um default.
    """
    candidate_pids = [pane_pid]
    try:
        stat = Path(f"/proc/{pane_pid}/stat").read_text()
        fields = stat[stat.rfind(")") + 2 :].split()
        foreground_group = int(fields[5])
        if foreground_group > 0:
            candidate_pids.insert(0, foreground_group)
    except (IndexError, OSError, ValueError):
        pass

    prefixes = {name: f"{name}=".encode() for name in names}
    found: dict[str, str] = {}
    for candidate_pid in candidate_pids:
        if len(found) == len(names):
            break
        try:
            environment = Path(f"/proc/{candidate_pid}/environ").read_bytes()
        except OSError:
            continue
        for item in environment.split(b"\0"):
            for name, prefix in prefixes.items():
                if name in found or not item.startswith(prefix):
                    continue
                value = item.removeprefix(prefix).decode(errors="replace")
                if value:
                    found[name] = value
    return found


def _wait_for_processes_exit(process_ids: set[int]) -> bool:
    """Espera shell e Claude antigos encerrarem antes do resume."""
    deadline = time.monotonic() + _RELAUNCH_PROCESS_EXIT_TIMEOUT_S
    remaining = set(process_ids)
    while remaining and time.monotonic() < deadline:
        for process_id in tuple(remaining):
            try:
                os.kill(process_id, 0)
            except ProcessLookupError:
                remaining.remove(process_id)
            except PermissionError:
                pass
        if remaining:
            time.sleep(_BOOTSTRAP_POLL_INTERVAL_S)
    return not remaining


def _force_kill_processes(process_ids: set[int]) -> None:
    """Escala pra SIGKILL o que sobreviveu ao SIGHUP do `kill-window`.

    `kill-window` já pediu a saída; se o processo continuar de pé depois do
    timeout de `_wait_for_processes_exit`, é um cleanup handler lento — não
    motivo pra deixar a window nova sem `send-keys` pra sempre. Não resolve
    processo em D-state (SIGKILL não interrompe I/O bloqueado), mas esse caso
    já é diagnosticado à parte, não pelo relaunch.
    """
    for process_id in process_ids:
        try:
            os.kill(process_id, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


def _anchor_is_visible(output: str, anchor: str) -> bool:
    """Tolera wrapping/cortes da TUI sem aceitar só um banner de sessão nova."""
    if len(anchor) < 24:
        return False
    if anchor in output:
        return True
    return anchor[:80] in output or anchor[-80:] in output


def _pane_contains_resume_anchor(pane: libtmux.Pane, anchors: list[str]) -> bool:
    """Vincula conservadoramente o JSONL escolhido à conversa da pane atual."""
    try:
        lines = pane.capture_pane(escape_sequences=False, join_wrapped=True)
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return False
    output = _normalize_visible_text("\n".join(lines))
    return any(_anchor_is_visible(output, anchor) for anchor in anchors)


def _remove_replacement_if_old_window_survives(
    server: libtmux.Server,
    session_name: str,
    old_window_id: str,
    replacement_window_id: str,
) -> None:
    """Evita window órfã sem jamais remover a única window sobrevivente."""
    observed = server.cmd(
        "list-windows",
        "-t",
        session_name,
        "-F",
        "#{window_id}",
    )
    if observed.returncode != 0:
        return
    window_ids = set(observed.stdout)
    if {old_window_id, replacement_window_id} <= window_ids:
        server.cmd("kill-window", "-t", replacement_window_id)


def _wait_for_resumed_claude_tui(
    pane: libtmux.Pane,
    anchors: list[str],
    timeout_s: float = _RESUME_TIMEOUT_S,
    poll_interval_s: float = _RESUME_POLL_INTERVAL_S,
) -> dict[str, bool]:
    """Confirma banner, caixa de input e conteúdo da conversa retomada."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            lines = pane.capture_pane(escape_sequences=False, join_wrapped=True)
            output = _normalize_visible_text("\n".join(lines))
            snapshot = _capture_input_snapshot(pane)
            pane.refresh()
        except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
            time.sleep(poll_interval_s)
            continue
        current_cmd = (pane.pane_current_command or "").lower()
        context_visible = bool(anchors) and any(
            _anchor_is_visible(output, anchor) for anchor in anchors
        )
        if (
            current_cmd in {"claude", "node"}
            and snapshot.state == "empty"
            and context_visible
        ):
            return {"attempted": True, "confirmed": True}
        time.sleep(poll_interval_s)
    return {"attempted": True, "confirmed": False}


async def bootstrap_cli_in_session(
    session: str, workspace_path: str, cli: AgentCli, model: str
) -> dict[str, bool]:
    """Booteia o Claude Code no pane ativo e confirma readiness por banner."""
    return await asyncio.to_thread(
        _bootstrap_cli_in_session_sync, session, workspace_path, cli, model
    )


def _swap_window_and_launch(
    server: libtmux.Server,
    session_name: str,
    session: libtmux.Session,
    old_pane: libtmux.Pane,
    resolved_workspace: Path,
    launch_command: str,
) -> libtmux.Pane | None:
    """Mecânica de troca de window compartilhada entre resume e boot limpo.

    Preserva env/canais do processo antigo, cria a window nova, mata a antiga
    (escalando pra SIGKILL se o processo resistir ao timeout — bug 7d1efe86) e
    manda o `launch_command`. `None` cobre qualquer falha anterior ao envio do
    comando — todas viram o mesmo `{"attempted": False, "confirmed": False}"`
    em quem chama, então não há necessidade de distinguir o motivo aqui.
    """
    old_window_id = old_pane.window.window_id
    old_process_ids = _pane_owner_pids(int(old_pane.pane_pid))
    # Lido ANTES do kill: depois que o processo morre o `/proc` some junto,
    # e com ele a única prova de quais canais/env o agente tinha ligado.
    channel_flags = _pane_channel_flags(int(old_pane.pane_pid), session_name)
    env_snapshot = _pane_environment_snapshot(
        int(old_pane.pane_pid), _PRESERVED_ENV_VARS
    )
    env_snapshot.setdefault(
        "PATH", os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin")
    )
    # Sessão (não window) é o escopo nativo do tmux pra env: o tmux aplica
    # sozinho na window nova criada a seguir, sem passar pelo shell —
    # dispensa `shlex.quote` por variável e cresce só adicionando nome em
    # `_PRESERVED_ENV_VARS`, sem função nova.
    for name in _PRESERVED_ENV_VARS:
        value = env_snapshot.get(name)
        if value is not None:
            session.set_environment(name, value)
        else:
            session.unset_environment(name)
    full_launch_command = (
        f"{launch_command}{channel_flags}; "
        'exec "${SHELL:-/bin/sh}"'
    )
    created = server.cmd(
        "new-window",
        "-d",
        "-P",
        "-F",
        "#{window_id}\t#{pane_id}",
        "-t",
        f"{session_name}:",
        "-c",
        str(resolved_workspace),
    )
    if created.returncode != 0 or not created.stdout:
        return None
    try:
        replacement_window_id, _ = created.stdout[0].split("\t", 1)
    except ValueError:
        return None

    killed = server.cmd("kill-window", "-t", old_window_id)
    if killed.returncode != 0:
        _remove_replacement_if_old_window_survives(
            server,
            session_name,
            old_window_id,
            replacement_window_id,
        )
        return None
    if not _wait_for_processes_exit(old_process_ids):
        # Timeout: o antigo já foi morto pelo `kill-window` (SIGHUP), só
        # não confirmou saída em 5s. Escalar pra SIGKILL em vez de
        # devolver aqui — do contrário a window nova fica com um shell
        # vazio pra sempre, sem ninguém mandar o `send-keys` que abre o
        # Claude (bug 7d1efe86).
        log.warning(
            "relaunch: processo antigo não saiu em %ss, escalando pra "
            "SIGKILL: session=%s pids=%s",
            _RELAUNCH_PROCESS_EXIT_TIMEOUT_S,
            session_name,
            old_process_ids,
        )
        _force_kill_processes(old_process_ids)
        _wait_for_processes_exit(old_process_ids)

    session = server.sessions.get(session_name=session_name)
    replacement_pane = session.windows.get(
        window_id=replacement_window_id
    ).active_pane
    replacement_pane.send_keys(full_launch_command, enter=False)
    replacement_pane.enter()
    return replacement_pane


def _restart_claude_with_resume_sync(
    session_name: str,
    workspace_path: str,
    model: str,
    resume_session_id: str,
) -> dict[str, bool]:
    """Troca a window do agente sem deixar a sessão tmux ficar sem window."""
    resume_command = None
    if local_launcher_enabled():
        resolved_workspace = _validate_launch_workspace(workspace_path)
        if not _SESSION_ID_PATTERN.fullmatch(resume_session_id):
            raise ValueError("session_id inválido para claude --resume")
    else:
        resolved_workspace, resume_command = _prepare_cli_launch(
            session_name,
            workspace_path,
            "claude_code",
            model,
            resume_session_id=resume_session_id,
        )
    resume_jsonl = _claude_resume_jsonl_path(resolved_workspace, resume_session_id)
    if not resume_jsonl.is_file():
        raise ValueError("session_id não pertence ao workspace atual")
    anchors = _conversation_resume_anchors(resume_jsonl)
    if not anchors:
        raise ValueError("conversa sem texto observável para confirmar o resume")
    if resume_command is None:
        return _local_launch_sync(session_name, "relancar", resume_session_id)

    # O shell final continua sendo a rede de segurança caso o Claude saia. Não
    # há fallback para uma conversa fresh: uma TUI nova jamais pode confirmar
    # este endpoint como se o contexto antigo tivesse voltado.
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return {"attempted": False, "confirmed": False}

    lock = _acquire_dispatch_lock(session_name)
    try:
        session = server.sessions.get(session_name=session_name)
        old_pane = session.active_pane
        current_cmd = (old_pane.pane_current_command or "").lower()
        if current_cmd not in _CLAUDE_PANE_COMMANDS:
            return {"attempted": False, "confirmed": False}
        if not _pane_contains_resume_anchor(old_pane, anchors):
            raise ValueError("session_id não corresponde à conversa visível no pane")

        replacement_pane = _swap_window_and_launch(
            server, session_name, session, old_pane, resolved_workspace, resume_command,
        )
        if replacement_pane is None:
            return {"attempted": False, "confirmed": False}
        return _wait_for_resumed_claude_tui(replacement_pane, anchors)
    finally:
        lock.release()


async def restart_claude_with_resume(
    session_name: str,
    workspace_path: str,
    model: str,
    resume_session_id: str,
) -> dict[str, bool]:
    """Relança e só confirma quando TUI e conversa retomada estão visíveis."""
    return await _run_tmux_operation(
        _restart_claude_with_resume_sync,
        session_name,
        workspace_path,
        model,
        resume_session_id,
    )


def _clean_pane_lines(
    lines: list[str],
    *,
    max_chars: int,
    preserve_ansi: bool = False,
) -> str | None:
    """Junta `lines` num excerpt, removendo control chars e linhas vazias.

    Default strippa ANSI — todos os parsers (`parse_model_from_pane`,
    `parse_session_elapsed_from_pane`) leem texto puro. Quando o consumer
    quer renderizar cores (stream pra UI), passa `preserve_ansi=True` e o
    front faz o parse via `lib/pane-chrome.ts:parseAnsi`.
    """
    cleaned: list[str] = []
    control_re = _CONTROL_CHARS_KEEP_ESC if preserve_ansi else _CONTROL_CHARS
    for line in lines:
        text = line if preserve_ansi else _ANSI_ESCAPE.sub("", line)
        text = control_re.sub("", text).rstrip()
        # `strip()` removendo ANSI pra detectar linha "vazia visualmente"
        if _ANSI_ESCAPE.sub("", text).strip():
            cleaned.append(text)
    if not cleaned:
        return None
    excerpt = "\n".join(cleaned)
    if len(excerpt) > max_chars:
        excerpt = "..." + excerpt[-(max_chars - 3):]
    return excerpt


def _capture_pane_excerpt_sync(
    session_name: str,
    *,
    line_limit: int,
    max_chars: int,
    preserve_ansi: bool = False,
) -> str | None:
    """UM `capture-pane` por servidor tentado, com o alvo resolvido pelo tmux.

    Era `_server_for` → `has_session` → `sessions.get` → `active_pane` →
    `capture_pane`: cinco subprocessos por tela, e o `/api/fleet` captura a
    frota inteira a cada leitura (medido 28/09: ~50 subprocessos tmux por
    chamada). O alvo `=<sessão>:` é o mesmo pane de antes — `=` casa o nome
    exato, como o `has-session` do libtmux, e `sessão:` sem janela é o pane
    ativo da janela ativa, que é o que `session.active_pane` devolvia. A ordem
    dos servidores é a do `_server_for`: socket nomeado primeiro, default de
    reserva (subsessões do cockpit moram lá). Sessão ausente nos dois = None,
    como o `has_session` falso de antes.
    """
    args = ("capture-pane", "-p", "-e", "-J", "-S", f"-{line_limit}", "-E", "-")
    target = f"={session_name}:"
    servers = []
    if _TMUX_SOCKET_TEMPLATE or get_settings().tmux_socket_overrides:
        servers.append(
            libtmux.Server(socket_name=_named_socket(session_name))
        )
    servers.append(libtmux.Server())
    for server in servers:
        result = server.cmd(*args, target=target)
        if result.returncode == 0:
            return _clean_pane_lines(
                result.stdout, max_chars=max_chars, preserve_ansi=preserve_ansi
            )
    return None


# Statusline do Claude Code, variações observadas:
#   "Sonnet 4.6 - 40:26:47 - [████░] 32%"
#   "Opus 4.8 (1M context) - 20:14:19 - [...] 7%"  ← janela 1M insere parêntese
#   "Fable 5 - 03:54 - [...] 27%"                  ← Fable não tem decimal na versão
#   "Opus 4.7 (1M context) - 05:42 - [...] 9%"     ← sessão < 1h emite só MM:SS
_CC_SESSION_TIME = re.compile(
    r"\b(?:Fable|Opus|Sonnet|Haiku)\s+\d+(?:\.\d+)?(?:\s+\([^)]*\))?\s+[-–]\s+"
    r"(?:(\d+):)?(\d+):(\d{2})\b",
)


def parse_session_elapsed_from_pane(excerpt: str | None) -> int | None:
    """Extrai tempo (segundos) da sessão CC a partir do statusline no excerpt.

    Pega o último match — statusline vive no fim do pane. Sem match, None
    (caller deve cair em outro fallback).
    """
    if not excerpt:
        return None
    matches = list(_CC_SESSION_TIME.finditer(excerpt))
    if not matches:
        return None
    h, m, s = matches[-1].groups()
    return (int(h) if h else 0) * 3600 + int(m) * 60 + int(s)


# Modelo curto no statusline do CC (último match — statusline fica no fim do pane).
_CC_MODEL_NAME = re.compile(r"\b(Fable|Opus|Sonnet|Haiku)\s+(\d+(?:\.\d+)?)\b", re.IGNORECASE)
# Entre o modelo e o relógio a statusline pode trazer esforço e conta.
_CC_MODEL_STATUSLINE = re.compile(
    rf"^[ \t]*{_CC_MODEL_NAME.pattern}(?: \([^)]*\))?(?: [-–] [^-–\[]{{1,40}}){{0,2}} [-–] (?:\d+:\d{{2}}|\[)", re.IGNORECASE,
)
_CC_MODEL_CHANGED = re.compile(rf"^[ \t]*⎿[ \t]+Set model to {_CC_MODEL_NAME.pattern}", re.IGNORECASE)


def parse_model_from_pane(excerpt: str | None) -> str | None:
    """Extrai slug curto (fable|opus|sonnet|haiku) do statusline do pane.

    Server-side port do `parseModelFromPane` do agent-card.tsx. Usado pelo
    `POST /api/agents/{slug}/model` pra confirmar que a troca via `/model`
    propagou pra statusline.
    """
    if not excerpt:
        return None
    matches = list(_CC_MODEL_NAME.finditer(excerpt))
    if not matches:
        return None
    return matches[-1].group(1).lower()


def parse_confirmed_model_from_pane(excerpt: str | None, *, before: str | None = None) -> str | None:
    """Lê a versão do rodapé ou de uma resposta nova ao `/model`."""
    linhas = (excerpt or "").splitlines()
    anteriores = before.splitlines() if before is not None else []
    for linha in reversed(linhas):
        modelo = _CC_MODEL_STATUSLINE.match(linha)
        if modelo is None and before is not None:
            modelo = _CC_MODEL_CHANGED.match(linha)
            if modelo is not None and linhas.count(linha) <= anteriores.count(linha):
                continue
        if modelo is not None:
            familia, versao = modelo.groups()
            return f"claude-{familia.lower()}-{versao.replace('.', '-')}"
    return None


# O spinner do `/compact` no CC: "✻ Compacting conversation… (35s · ↓ 2.0k tokens)".
# Ancorado no começo da linha (glifo + frase) e só nas últimas linhas: a frase
# citada numa resposta do agente fica no meio do scrollback, nunca ali.
_CC_COMPACTANDO = re.compile(r"^\s*\S\s+Compacting conversation", re.MULTILINE)
_CC_COMPACTANDO_LINHAS_DO_FIM = 12


def parse_compactando_from_pane(excerpt: str | None) -> bool | None:
    """O agente está compactando AGORA? `None` quando não há pane para ler.

    A tela do cockpit só adivinhava (relógio local + resumo chegando no feed);
    o pane é a fonte que não mente, e some junto com o processo — religar o
    agente derruba o spinner sozinho.
    """
    if not excerpt:
        return None
    fim = "\n".join(excerpt.splitlines()[-_CC_COMPACTANDO_LINHAS_DO_FIM:])
    return _CC_COMPACTANDO.search(fim) is not None


async def capture_pane_excerpt(
    session_name: str,
    *,
    line_limit: int = _PANE_EXCERPT_LINES,
    max_chars: int = _PANE_EXCERPT_MAX_CHARS,
    timeout_s: float = _PANE_EXCERPT_TIMEOUT_S,
    preserve_ansi: bool = False,
) -> str | None:
    """Retorna um excerpt curto do pane ativo sem deixar /api/fleet travar.

    Falhas comuns de tmux (sessão ausente, pane inválido, timeout) viram None:
    o cockpit deve mostrar fallback limpo em vez de quebrar o snapshot.

    `preserve_ansi=True` mantém escape sequences pro caller renderizar cores
    no client (SSE stream). Default False — todos os parsers leem texto puro.
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(
                _capture_pane_excerpt_sync,
                session_name,
                line_limit=line_limit,
                max_chars=max_chars,
                preserve_ansi=preserve_ansi,
            ),
            timeout=timeout_s,
        )
    except (TimeoutError, libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return None


def _kill_session_if_exists_sync(session_name: str) -> bool:
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return False
    try:
        server.kill_session(session_name)
    except libtmux_exc.LibTmuxException:
        return False
    return True


async def kill_session_if_exists(session_name: str) -> bool:
    """Mata a sessão tmux quando ela existe; False quando já não existe."""
    return await asyncio.to_thread(_kill_session_if_exists_sync, session_name)


#: Nome de scope transiente criado por `systemd-run --user --scope`. O valor vem
#: do `/proc`, nunca de entrada do Rica, mas casar o formato antes de entregar ao
#: `systemctl` é barato e fecha a porta pra um cgroup adulterado virar argumento.
_SCOPE_NAME_PATTERN = re.compile(r"run-r[0-9a-f]{1,64}\.scope")
_SCOPE_STOP_TIMEOUT_S = 20.0
#: Teto da varredura de descendentes do pane. Existe pra a busca terminar mesmo
#: diante de uma árvore de processos absurda ou de um ciclo no `/proc`.
_PANE_DESCENDANT_MAX = 512


def _child_pids(pid: int) -> set[int]:
    """Filhos diretos de `pid`, lidos do `/proc` (todas as threads dele)."""
    children: set[int] = set()
    try:
        for task in Path(f"/proc/{pid}/task").iterdir():
            children.update(int(item) for item in (task / "children").read_text().split())
    except (OSError, ValueError):
        pass
    return children


def _fleet_scope_of(pid: int) -> str | None:
    """O scope da cerca da frota que contém `pid` — `None` se ele está fora."""
    try:
        raw = Path(f"/proc/{pid}/cgroup").read_text()
    except OSError:
        return None
    for line in raw.splitlines():
        if _MEMORY_FENCE_SLICE not in line:
            continue
        candidate = line.rsplit("/", 1)[-1].strip()
        if _SCOPE_NAME_PATTERN.fullmatch(candidate):
            return candidate
    return None


def _scopes_under_pane(pane_pid: int) -> set[str]:
    """Os scopes da cerca alcançáveis a partir do shell do pane.

    **O cgroup do `pane_pid` não serve.** `systemd-run --scope` move o processo
    pra `borges-frota.slice` sem mexer na árvore: o `claude` continua FILHO do
    shell do pane, mas mora noutro cgroup. O shell fica num
    `app.slice/tmux-spawn-*.scope`, e parar esse leva o shell deixando de pé
    exatamente o que se queria matar. Medido em 09/08: dois `bun server.ts` do
    plugin telegram, órfãos de sessão morta, queimando 34% de CPU cada há nove
    horas — `tmux kill-session` sozinho nunca os alcançou.

    Descer até achar a cerca é o que devolve o scope certo, e o `stop` dele leva
    `claude`, MCPs e `bun` de uma vez porque todos são descendentes que herdaram
    o cgroup.
    """
    scopes: set[str] = set()
    vistos: set[int] = set()
    fila = [pane_pid]
    while fila and len(vistos) < _PANE_DESCENDANT_MAX:
        pid = fila.pop()
        if pid in vistos:
            continue
        vistos.add(pid)
        scope = _fleet_scope_of(pid)
        if scope is not None:
            scopes.add(scope)
            # Achou a cerca: a subárvore inteira está DENTRO dela, e o `stop`
            # leva tudo junto. Descer mais só reencontraria o mesmo nome.
            continue
        fila.extend(_child_pids(pid))
    return scopes


def _stop_scope(scope: str) -> bool:
    """Para o scope da cerca e limpa o registro dele."""
    if not _SCOPE_NAME_PATTERN.fullmatch(scope):
        return False
    try:
        parado = subprocess.run(
            ["systemctl", "--user", "stop", scope],
            capture_output=True,
            text=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    # Scope cujo processo morre em erro fica `failed` e CARREGADO — a listagem da
    # slice já mostrava unidades mortas assim antes deste botão existir. O
    # `reset-failed` é o que impede o desligar de acumular lixo a cada uso; ele
    # é no-op quando o scope saiu limpo, então não se checa o retorno.
    try:
        subprocess.run(
            ["systemctl", "--user", "reset-failed", scope],
            capture_output=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError):
        pass
    return parado.returncode == 0


#: Nome de sessão vem do `agents.yaml`, mas ele vira argumento de processo e de
#: nome de unit — casar o formato mantém as duas fronteiras estreitas.
_SESSION_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")
#: Unit transiente que carrega o script de boot de um agente. O nome sai da
#: sessão de propósito: é por ele que o desligar acha um boot em curso.
_BOOT_UNIT_PREFIX = "cockpit-ligar-"


def _stop_boot_unit(session_name: str) -> bool:
    """Cancela o boot em curso do agente. Diz se havia o que cancelar.

    O script de boot espera o canal carregar por até 90s. Desligar o agente
    dentro dessa janela deixava a unit viva, esperando um pane que não vai mais
    aparecer — e o systemd RECUSAVA o Ligar seguinte por nome já registrado. Na
    tela: botão certo, clique, nada. O Rica bateu nisso em 10/08 fazendo
    ligar → desligar → ligar em meio minuto.
    """
    if not _SESSION_NAME_PATTERN.fullmatch(session_name):
        return False
    try:
        parado = subprocess.run(
            ["systemctl", "--user", "stop", f"{_BOOT_UNIT_PREFIX}{session_name}.service"],
            capture_output=True,
            text=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    # Unit ausente sai com código != 0 ("not loaded"), que é o caso normal: quem
    # desliga um agente parado não tem boot nenhum a cancelar.
    return parado.returncode == 0


#: Unit DURÁVEL da frota migrada pra Oracle (`/etc/systemd/system/borges-clawd@.service`).
#: Ela é de sistema, não `--user`, e tem `Restart=always` com `RestartSec=5`.
_FROTA_UNIT_TEMPLATE = "borges-clawd@{}.service"


def _stop_frota_unit(session_name: str) -> bool:
    """Para a unit durável do agente. Diz se havia unit ativa a parar.

    Sem isto o Desligar não desliga: a unit é o supervisor da sessão tmux, e o
    `Restart=always` repunha o agente cinco segundos depois de o botão matá-la.
    Em 06/09 o Rica viu isso três vezes seguidas no barsi — o journal registrou
    `Scheduled restart job, restart counter is at 3`. `systemctl stop` também
    cancela um restart já agendado, então é o único jeito de a parada colar.

    Agente ainda não migrado não tem unit: `is-active` devolve `inactive` e o
    desligar segue inteiro pelo caminho de tmux + scopes.
    """
    if not _SESSION_NAME_PATTERN.fullmatch(session_name):
        return False
    unit = _FROTA_UNIT_TEMPLATE.format(session_name)
    try:
        # `is-active` primeiro: não gasta sudo em agente sem unit, e é o que
        # torna honesto o booleano devolvido — `stop` numa unit já parada
        # também sai com zero.
        estado = subprocess.run(
            ["systemctl", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
        if estado.stdout.strip() not in {"active", "activating", "reloading"}:
            return False
        parado = subprocess.run(
            ["sudo", "-n", "systemctl", "stop", unit],
            capture_output=True,
            text=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError):
        return False
    if parado.returncode != 0:
        log.warning("desligar: unit %s resistiu — %s", unit, (parado.stderr or "").strip())
        return False
    return True


def _shutdown_agent_sync(session_name: str) -> dict[str, object]:
    """Desliga o agente: para a cerca dele e só então encerra a sessão tmux.

    A ORDEM é o que faz o desligar funcionar. Matar a sessão primeiro apaga o
    `pane_pid`, que é a única trilha até o scope — e o que sobrevive vira
    exatamente o órfão que este botão existe pra não deixar para trás.

    Varre TODAS as windows, não só a ativa: o relaunch cria window nova, e uma
    antiga que resistiu ao `kill-window` ainda segura processo do agente.
    """
    if local_launcher_enabled():
        _call_local_launcher(session_name, "desligar")
        stopped = not _server_for(session_name).has_session(session_name)
        if not stopped:
            raise ValueError("o lançador não confirmou o desligamento")
        return {"attempted": True, "sessao_encerrada": True,
                "scopes_parados": [], "scopes_resistiram": [], "boot_cancelado": False}
    # Primeiro passo, e antes de checar sessão: boot em curso é consumo do
    # agente e morre junto. Sem sessão é justamente quando a unit sobra.
    boot_cancelado = _stop_boot_unit(session_name)

    server = _server_for(session_name)
    if not server.has_session(session_name):
        # Sem sessão não quer dizer sem supervisor: a unit fica `activating`
        # entre um restart e outro, e é justamente aí que ela repõe o agente.
        return {
            "attempted": False,
            "sessao_encerrada": False,
            "scopes_parados": [],
            "unit_parada": _stop_frota_unit(session_name),
            "boot_cancelado": boot_cancelado,
        }

    scopes: set[str] = set()
    try:
        session = server.sessions.get(session_name=session_name)
        for window in session.windows:
            for pane in window.panes:
                try:
                    scopes |= _scopes_under_pane(int(pane.pane_pid))
                except (TypeError, ValueError):
                    continue
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        # Sessão sumiu no meio da leitura, ou pane sem PID legível. Sem trilha
        # pra cerca, mas ainda há sessão tmux a encerrar logo abaixo.
        log.warning("desligar: falha ao inventariar panes de %s", session_name)

    parados = {scope for scope in scopes if _stop_scope(scope)}
    # Depois do inventário e antes de encerrar, pela mesma razão da ordem acima:
    # o `ExecStop` da unit é um `kill-server`, então pará-la primeiro apagaria o
    # `pane_pid` que é a única trilha até os scopes.
    unit_parada = _stop_frota_unit(session_name)
    encerrada = _kill_session_if_exists_sync(session_name)
    return {
        "attempted": True,
        "sessao_encerrada": encerrada,
        "scopes_parados": sorted(parados),
        "scopes_resistiram": sorted(scopes - parados),
        "unit_parada": unit_parada,
        "boot_cancelado": boot_cancelado,
    }


async def shutdown_agent(session_name: str) -> dict[str, object]:
    """Desliga o agente e tudo que ele consome. Idempotente."""
    return await _run_tmux_operation(_shutdown_agent_sync, session_name)


#: O boot da frota, e a razão de o Ligar não montar comando nenhum. Ele conhece
#: o que `_prepare_cli_launch` não tem como saber com o processo morto: o
#: `TELEGRAM_STATE_DIR` de cada agente (sem ele o agente sobe respondendo no
#: canal do Daniel, que é o default legado), a cerca de memória por sessão, e o
#: env inteiro dos motores não-Anthropic — sem `ANTHROPIC_BASE_URL`/`API_KEY` a
#: Tara e o canário sobem batendo na Anthropic de verdade.
#:
#: No relaunch essas duas coisas são COPIADAS do processo vivo
#: (`_pane_channel_flags`, `_PRESERVED_ENV_VARS`). No Ligar não existe processo
#: vivo pra copiar, e duplicar a tabela aqui em Python garantiria divergência no
#: dia em que o Rica trocar o canal de alguém.
_SUBIR_FROTA = Path("/home/clawd/repos/ze_claude/ze-shared/scripts/subir-frota.sh")
#: Quanto o Ligar espera o CLI aparecer antes de devolver sem confirmação. A
#: sessão tmux nasce em ~1s; o `claude` leva mais, e é ELE que prova que ligou.
#: O script segue esperando canal e `/rename` por conta própria depois disso.
_LIGAR_TIMEOUT_S = 40.0
_LIGAR_POLL_INTERVAL_S = 0.75


def local_launcher_enabled() -> bool:
    return bool(os.environ.get("COCKPIT_LANCADOR"))


def _call_local_launcher(session_name: str, action: str, resume: str | None = None,
                         *, new: bool = False, troca_motor_id: str | None = None) -> None:
    if not _SESSION_NAME_PATTERN.fullmatch(session_name):
        raise ValueError("nome de sessão inválido")
    launcher = Path(os.environ["COCKPIT_LANCADOR"])
    if not launcher.is_absolute() or not launcher.is_file():
        raise ValueError("COCKPIT_LANCADOR exige um executável absoluto")
    args = [str(launcher), action, session_name]
    if resume is not None:
        if not _SESSION_ID_PATTERN.fullmatch(resume):
            raise ValueError("session_id inválido para claude --resume")
        args += ["--resume", resume]
    elif new:
        args += ["--new"]
    env = os.environ.copy()
    env.pop("COCKPIT_LANCADOR_TROCA_ID", None)
    if troca_motor_id is not None:
        if not _SESSION_ID_PATTERN.fullmatch(troca_motor_id):
            raise ValueError("id da troca de motor inválido")
        env["COCKPIT_LANCADOR_TROCA_ID"] = troca_motor_id
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=60, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("o lançador local não concluiu a operação") from exc
    if result.returncode:
        # O stderr do lançador pode carregar ambiente privado: não o publicar.
        raise ValueError("o lançador local recusou a operação; consulte o log local")


def _local_launch_sync(session_name: str, action: str, resume: str | None = None,
                       *, new: bool = False, troca_motor_id: str | None = None) -> dict[str, bool]:
    lock = _acquire_dispatch_lock(session_name)
    try:
        _call_local_launcher(session_name, action, resume, new=new, troca_motor_id=troca_motor_id)
        deadline = time.monotonic() + _LIGAR_TIMEOUT_S
        while time.monotonic() < deadline:
            if _estado_da_largada_sync(session_name) == "pronta":
                return {"attempted": True, "confirmed": True}
            if action == "ligar" and resume is None:
                _responder_dialogo_de_conta_sem_lock_sync(session_name)
            time.sleep(_LIGAR_POLL_INTERVAL_S)
        return {"attempted": True, "confirmed": False}
    finally:
        lock.release()


#: Quanto esperar a unit do boot ANTERIOR sair do registro do systemd. Com o
#: `KillMode=process` abaixo ela sobrevive ao script segurando o servidor tmux no
#: cgroup, e só é descarregada depois que o desligar mata esse servidor — ~50ms
#: medidos em 07/09/2026. O `systemd-run` disparado dentro dessa janela é recusado
#: por nome já registrado, e o Rica lia "boot já está em curso" num agente parado.
_BOOT_UNIT_LIMPEZA_TIMEOUT_S = 5.0
_BOOT_UNIT_LIMPEZA_POLL_S = 0.05


def _aguarda_unit_de_boot_sumir(session_name: str) -> None:
    """Espera o systemd descarregar a unit do boot anterior deste agente."""
    unit = f"{_BOOT_UNIT_PREFIX}{session_name}.service"
    deadline = time.monotonic() + _BOOT_UNIT_LIMPEZA_TIMEOUT_S
    while True:
        # O timeout de cada consulta é o que SOBRA do teto, não uma constante à
        # parte: com um limite maior que o do laço, uma volta iniciada perto do
        # fim ainda seguraria a thread do executor muito além dos 5s prometidos.
        restante = deadline - time.monotonic()
        if restante <= 0:
            return
        try:
            estado = subprocess.run(
                ["systemctl", "--user", "show", unit, "-p", "LoadState", "--value"],
                capture_output=True,
                text=True,
                timeout=restante,
            )
        except (subprocess.TimeoutExpired, OSError):
            # Sem resposta do systemd não há o que esperar: quem decide se o nome
            # está livre é o `systemd-run` logo abaixo, e ele já trata a recusa.
            return
        if estado.stdout.strip() != "loaded":
            return
        time.sleep(_BOOT_UNIT_LIMPEZA_POLL_S)


def _flags_de_largada(resume_session_id: str | None, model: str | None = None) -> str:
    """`--continue`, ou `--resume <id>` quando o Retomar escolhe a conversa.

    O id vira valor de `--setenv` e depois argumento do `claude` dentro do
    script: casar o formato de UUID é o que mantém essa fronteira estreita.

    `model` acrescenta `--model <slug>`: sem ele a conversa retomada volta no
    modelo em que foi gravada, e a escolha do card morria calada no Ligar.
    """
    if model is not None and not _MODEL_PATTERN.fullmatch(model):
        raise ValueError("modelo inválido para claude --model")
    sufixo = f" --model {model}" if model else ""
    if resume_session_id is None:
        return _FLAG_CONTINUE + sufixo
    if not _SESSION_ID_PATTERN.fullmatch(resume_session_id):
        raise ValueError("session_id inválido para claude --resume")
    return f"--resume {resume_session_id}{sufixo}"


def _boot_agent_sync(
    session_name: str, resume_session_id: str | None = None, model: str | None = None,
    troca_motor_id: str | None = None,
) -> dict[str, object]:
    """Sobe o agente pelo script de boot da frota, retomando a conversa.

    `--continue` é decisão de produto: desligar não pode custar conversa. Quem
    quer recomeçar limpo usa `/clear` dentro do agente. Com
    `resume_session_id`, sobe com `--resume <id>` — é o Retomar das conversas,
    e o `subir-frota.sh` não dá o nome do agente à conversa retomada (F4).
    """
    if not _SESSION_NAME_PATTERN.fullmatch(session_name):
        raise ValueError(f"nome de sessão inválido: {session_name}")
    if local_launcher_enabled():
        return _local_launch_sync(session_name, "ligar", resume_session_id, troca_motor_id=troca_motor_id)
    flags = _flags_de_largada(resume_session_id, model)
    if not _SUBIR_FROTA.is_file():
        raise ValueError(f"script de boot ausente: {_SUBIR_FROTA}")

    # Casca morta (sessão de pé, CLI morto) faria o script dizer "já up —
    # pulando" e o Ligar viraria no-op silencioso. Derrubar antes é o que faz o
    # botão funcionar justamente no estado em que ele é a ÚNICA saída: com o
    # pane em bash cru, Destravar e Resume devolvem `attempted:false`.
    if troca_motor_id is None:
        _shutdown_agent_sync(session_name)
    elif not _SESSION_ID_PATTERN.fullmatch(troca_motor_id):
        raise ValueError("id da troca de motor inválido")
    _aguarda_unit_de_boot_sumir(session_name)
    env_troca = [f"--setenv=FROTA_TROCA_ID={troca_motor_id}"] if troca_motor_id else []

    # `systemd-run` em vez de `Popen`: o script leva minutos esperando o canal
    # carregar, e como filho da API ele morreria junto num restart do uvicorn,
    # deixando o boot pela metade. A unit nomeada também dá o trava-duplo de
    # graça — dois cliques na mesma batida não sobem duas sessões, o segundo é
    # recusado. `--collect` remove a unit ao terminar, sem deixar rastro.
    try:
        lancado = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--collect",
                # O `subir-frota.sh` cria o servidor tmux dentro deste cgroup, e
                # o `KillMode=control-group` que o systemd assume mataria os dois
                # quando o script terminasse — o agente caía minutos depois de
                # ligar, sem rastro de erro (07/09/2026). Desligar não depende
                # deste kill: `_shutdown_agent_sync` encerra sessão e scopes pelo
                # nome.
                "-p",
                "KillMode=process",
                f"--unit=cockpit-ligar-{session_name}",
                f"--setenv=FROTA_FLAGS_EXTRA={flags}",
                *env_troca,
                str(_SUBIR_FROTA),
                session_name,
            ],
            capture_output=True,
            text=True,
            timeout=_SCOPE_STOP_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise ValueError(f"não consegui disparar o boot: {exc}") from exc
    if lancado.returncode != 0:
        erro = (lancado.stderr or "").strip()
        # Duas frases pro mesmo estado, e o systemd escolhe qual usar: "already
        # exists" com a unit rodando, "was already loaded or has a fragment
        # file" com ela só registrada. Casar só a primeira vazava o texto cru do
        # systemd pra tela do Rica.
        if "already exists" in erro or "already loaded" in erro:
            raise TmuxSessionBusyError(f"boot de {session_name} já está em curso")
        raise ValueError(f"o boot foi recusado: {erro or 'erro desconhecido'}")

    if troca_motor_id is not None:
        # A troca confirma pelo hook, inclusive enquanto o script ainda sobe o canal.
        return {"attempted": True, "confirmed": False}

    deadline = time.monotonic() + _LIGAR_TIMEOUT_S
    while time.monotonic() < deadline:
        if session_name in _list_session_inventory_sync().claude_process_sessions:
            # O processo confirma o Ligar antes de a TUI terminar de subir.
            # Retomar exige o ID original da conversa.
            if resume_session_id is None:
                threading.Thread(
                    target=_vigiar_dialogo_de_conta_sync,
                    args=(session_name, time.monotonic() + _LIGAR_TIMEOUT_S),
                    daemon=True,
                ).start()
            return {"attempted": True, "confirmed": True}
        time.sleep(_LIGAR_POLL_INTERVAL_S)
    # O script continua trabalhando — o que falta é a confirmação, não o boot.
    return {"attempted": True, "confirmed": False}


async def boot_agent(
    session_name: str, resume_session_id: str | None = None, model: str | None = None,
    *, troca_motor_id: str | None = None,
) -> dict[str, object]:
    """Liga o agente pelo boot canônico da frota, com a conversa retomada."""
    if troca_motor_id is None:
        return await _run_tmux_operation(_boot_agent_sync, session_name, resume_session_id, model)
    return await _run_tmux_operation(
        _boot_agent_sync, session_name, resume_session_id, model, troca_motor_id,
    )


#: Os dois diálogos que o CC pode abrir na largada de um `--resume` (F1, lidos
#: no binário 2.1.284). Ambos atrás de flag de servidor, desligada em 01/10:
#: - "retorno": `compact` (foco) · "Resume full session as-is" · "Don't ask me again";
#: - "cota" ("Resume this conversation?"): `Resume` (foco) · "Start a new conversation".
#: As ordens são diferentes: a "opção 2" que serve num abre conversa nova no
#: outro. Escape cai no `onCancel` dos dois, que devolve `dismiss`: nem
#: compacta, nem abre conversa nova, nem grava config — a retomada segue inteira.
_MARCAS_DE_DIALOGO_DE_RETOMADA = (
    "Resume full session as-is",
    "Resume from summary",
    "Resume this conversation?",
    "Start a new conversation",
)

EstadoDaLargada = Literal["ausente", "subindo", "dialogo", "pronta"]


def _estado_da_largada_sync(session_name: str) -> EstadoDaLargada:
    """Em que pé está o CLI que acabou de subir nesta sessão.

    Caixa de input vazia vence a marca de diálogo: a conversa retomada pode ter
    o próprio texto do diálogo no histórico visível (esta F6 tem), e com o
    diálogo aberto o CC não desenha a caixa.
    """
    server = _server_for(session_name)
    try:
        if not server.has_session(session_name):
            return "ausente"
        pane = server.sessions.get(session_name=session_name).active_pane
        if (pane.pane_current_command or "").lower() not in _CLAUDE_PANE_COMMANDS:
            return "subindo"
        if _capture_input_snapshot(pane).state == "empty":
            return "pronta"
        texto = "\n".join(pane.capture_pane(escape_sequences=False, join_wrapped=True))
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return "subindo"
    if any(marca in texto for marca in _MARCAS_DE_DIALOGO_DE_RETOMADA):
        return "dialogo"
    return "subindo"


async def estado_da_largada(session_name: str) -> EstadoDaLargada:
    return await asyncio.to_thread(_estado_da_largada_sync, session_name)


_DIALOGOS_DE_CONTA = (
    ("Down", re.compile(
        r"(?m)^This session belongs to another account\n"
        r"(?:[^\n]+\n){0,12}"
        r"(?P<outro>❯ *)?Exit Claude Code\n"
        r"(?P<copiar>❯ *)?(?P<destino>Copy to .+ and continue)\n"
        r"(?i:Enter to confirm · Esc to exit)\Z"
    )),
    ("Up", re.compile(
        r"(?m)^(?P<destino>Copy this session to .+\?)\n"
        r"(?:[^\n]+\n){0,12}"
        r"(?P<copiar>❯ *)?Continue\n"
        r"(?P<outro>❯ *)?Go Back\n"
        r"(?i:Enter to confirm · Esc to cancel)\Z"
    )),
)


def _foco_dialogo_de_conta(pane: libtmux.Pane) -> tuple[str, str, bool] | None:
    linhas, _ = _capture_pane_with_sgr_fallback(pane, start=0, end=None, join_wrapped=True)
    texto = "\n".join(linha for raw in linhas if (linha := _ANSI_ESCAPE.sub("", raw).strip()))
    for seta, padrao in _DIALOGOS_DE_CONTA:
        tela = padrao.search(texto)
        if tela and bool(tela["copiar"]) != bool(tela["outro"]):
            return seta, tela["destino"], bool(tela["copiar"])
    return None


def _responder_dialogo_de_conta_sem_lock_sync(session_name: str) -> bool:
    """Responde uma tela com o lock de despacho já adquirido."""
    try:
        server = _server_for(session_name)
        if not server.has_session(session_name):
            return False
        pane = server.sessions.get(session_name=session_name).active_pane
        if (pane.pane_current_command or "").lower() not in _CLAUDE_PANE_COMMANDS:
            return False
        foco = _foco_dialogo_de_conta(pane)
        if foco is None:
            return False
        seta, destino, copiar_em_foco = foco
        if not copiar_em_foco:
            if not _send_key(pane, seta):
                return False
            time.sleep(_SUBMIT_POLL_INTERVAL_S)
        return _foco_dialogo_de_conta(pane) == (seta, destino, True) and _send_key(pane, "Enter")
    except (libtmux_exc.LibTmuxException, AttributeError, IndexError):
        return False


def _responder_dialogo_de_conta_sync(session_name: str) -> bool:
    lock = _dispatch_lock_for(session_name)
    if not lock.acquire(blocking=False):
        return False
    try:
        return _responder_dialogo_de_conta_sem_lock_sync(session_name)
    finally:
        lock.release()


async def responder_dialogo_de_conta(session_name: str) -> bool:
    """Confirma uma das telas de cópia da conversa para a conta atual."""
    return await asyncio.to_thread(_responder_dialogo_de_conta_sync, session_name)


def _vigiar_dialogo_de_conta_sync(session_name: str, deadline: float) -> None:
    while time.monotonic() < deadline:
        if _estado_da_largada_sync(session_name) in ("pronta", "ausente"):
            return
        _responder_dialogo_de_conta_sync(session_name)
        time.sleep(_LIGAR_POLL_INTERVAL_S)


def _load_tmux_buffer(server: libtmux.Server, text: str) -> str | None:
    buf_name = f"cockpit-dispatch-{uuid.uuid4().hex[:12]}"
    tmux_argv = ["tmux"]
    if server.socket_name:
        tmux_argv += ["-L", server.socket_name]
    try:
        result = subprocess.run(
            tmux_argv + ["load-buffer", "-b", buf_name, "-"],
            input=text,
            text=True,
            capture_output=True,
            timeout=_LOAD_BUFFER_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        _delete_tmux_buffer(server, buf_name)
        return None
    if result.returncode != 0:
        _delete_tmux_buffer(server, buf_name)
        return None
    return buf_name


def _delete_tmux_buffer(server: libtmux.Server, buf_name: str) -> None:
    try:
        server.cmd("delete-buffer", "-b", buf_name)
    except libtmux_exc.LibTmuxException:
        pass


def _paste_loaded_buffer(
    pane: libtmux.Pane, buf_name: str, *, delete_after: bool = True
) -> bool:
    try:
        # -p ativa bracketed paste (multilinha). No envio comum, -d remove o
        # buffer; na recuperação ele fica nomeado até haver sucesso comprovado.
        #
        # -r é o cinto do -p: `-p` é CONDICIONAL — o tmux só emite os marcadores
        # de bracketed paste se o modo 2004 estiver ligado no pane NAQUELE
        # instante, e sem eles ele converte cada \n em \r, que num CLI
        # interativo é Enter. Um envelope de 30 linhas viraria 30 mensagens.
        #
        # Matriz medida no CC real (v2.1.226), duas linhas de payload:
        #   -p sem -r, CC ocioso ................ duas linhas no input, íntegro
        #   -p com -r, CC ocioso ................ idêntico, byte a byte
        #   sem -p sem -r (o degradado de hoje) . PARTIDO: cada linha submetida
        #                                         sozinha, duas mensagens
        #   sem -p com -r (degradado + conserto)  íntegro no input, sem submeter
        # No último caso o `send-keys Enter` que vem depois submete tudo de uma
        # vez — o -r conserta, não só adia. Estritamente melhor nos quatro.
        args = ["paste-buffer"]
        if delete_after:
            args.append("-d")
        result = pane.cmd(*args, "-p", "-r", "-b", buf_name)
        return result.returncode == 0
    except libtmux_exc.LibTmuxException:
        return False


def _send_key(pane: libtmux.Pane, key: str) -> bool:
    try:
        return pane.cmd("send-keys", key).returncode == 0
    except libtmux_exc.LibTmuxException:
        return False


def _clear_armed_input(
    pane: libtmux.Pane,
    session_name: str,
    snapshot: _PaneInputSnapshot,
    telemetry: _DeliveryTelemetry,
) -> bool:
    if snapshot.state != "armed":
        return False
    deadline = time.monotonic() + _PRE_PASTE_CONFIRM_TIMEOUT_S
    for _ in range(_PRE_PASTE_MAX_CLEAR_ATTEMPTS):
        # C-u apaga até o começo da linha. Posicione o cursor no fim do
        # rascunho e dê tempo para o CLI aplicar o movimento antes de apagar.
        if not _send_key(pane, "M-End"):
            return False
        time.sleep(_SUBMIT_POLL_INTERVAL_S)
        if not _send_key(pane, "C-u"):
            return False
        time.sleep(_SUBMIT_POLL_INTERVAL_S)
        updated = _wait_for_input(
            pane, lambda s: s.state != "unknown", deadline, on_snapshot=telemetry.observe,
        )
        if updated is None:
            return False
        if updated.state == "empty":
            log.warning(
                "tmux rascunho descartado: session=%s texto=%.80r", session_name, snapshot.content,
            )
            return True
    return False


def _confirm_armed_submission(
    pane: libtmux.Pane,
    text: str,
    *,
    prior_prompt_count: int | None,
    deadline: float,
    max_enter_attempts: int,
    telemetry: _DeliveryTelemetry | None = None,
) -> tuple[bool | None, int]:
    """Confirma por caixa vazia/transcrição; None é conteúdo alheio até o prazo."""
    enter_attempts = 0
    foreign_content = False
    while enter_attempts < max_enter_attempts and time.monotonic() < deadline:
        if not _send_key(pane, "Enter"):
            return False, enter_attempts
        enter_attempts += 1
        if telemetry is not None:
            telemetry.enter_attempts = enter_attempts
        retry_at = min(deadline, time.monotonic() + _SUBMIT_ENTER_RETRY_INTERVAL_S)

        while time.monotonic() < deadline:
            time.sleep(_SUBMIT_POLL_INTERVAL_S)
            snapshot = _capture_input_snapshot(pane)
            if telemetry is not None:
                telemetry.observe(snapshot)
            current_prompt_count = _count_payload_prompt_lines(pane, text)
            if (
                prior_prompt_count is not None
                and current_prompt_count is not None
                and current_prompt_count > prior_prompt_count
            ):
                return True, enter_attempts
            if snapshot.state == "unknown":
                continue
            if snapshot.state == "empty":
                return True, enter_attempts
            foreign_content = not _snapshot_contains_payload(snapshot, text)
            if foreign_content:
                # Texto diferente apareceu: pode ser humano. Nunca toque nele.
                # Redesenho/sugestão após o Enter também ocupa a caixa por
                # alguns quadros: espere a janela inteira antes de concluir.
                continue
            # Só repete Enter depois de uma janela real e enquanto o snapshot
            # atual ainda prova que o mesmo payload continua armado. unknown
            # nunca autoriza um Enter extra.
            if time.monotonic() >= retry_at:
                break

    return None if foreign_content else False, enter_attempts


def sanitize_message_text(text: str) -> str:
    # \r solto vira ruído no buffer tmux; \r\n vira \n; \n é preservado pra
    # multilinha funcionar como paste real (envelope do Cockpit tem 30+ linhas).
    # Control chars (exceto \n e \t) removidos pra evitar sequência ANSI inesperada
    # consumida pelo terminal do pane.
    return _CONTROL_CHARS.sub("", text.replace("\r\n", "\n").replace("\r", ""))


def _send_message_sync(
    session_name: str, text: str, *, limpar_campo: bool = False
) -> DeliveryResult:
    sanitized = sanitize_message_text(text)

    telemetry = _DeliveryTelemetry(sanitized)
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return _record_delivery_refusal(session_name, "sessao_ausente", telemetry)

    lock = _acquire_dispatch_lock(session_name)
    try:
        session = server.sessions.get(session_name=session_name)
        pane = session.active_pane

        # Guard: se o pane ativo não é o CLI esperado (ex: agente trocou window
        # pra rodar shell auxiliar), aborta — paste no shell executaria parte do
        # envelope como comando.
        current_cmd = (pane.pane_current_command or "").lower()
        if current_cmd not in _EXPECTED_PANE_COMMANDS:
            return _record_delivery_refusal(session_name, "pane_incompativel", telemetry)

        try:
            # load-buffer não toca o pane e pode levar até 5s. Faça-o antes de
            # provar vazio para não abrir uma janela de concatenação humana.
            buf_name = _load_tmux_buffer(server, sanitized)
            if buf_name is None:
                return _record_delivery_refusal(session_name, "buffer_indisponivel", telemetry)

            paste_ok = False
            try:
                pre_paste_deadline = time.monotonic() + _PRE_PASTE_CONFIRM_TIMEOUT_S
                empty_snapshot = _wait_for_input(
                    pane,
                    lambda snapshot: snapshot.state == "empty",
                    pre_paste_deadline,
                    incompatible=lambda snapshot: snapshot.state == "armed",
                    on_snapshot=telemetry.observe,
                )
                if empty_snapshot is None:
                    final_snapshot = _capture_input_snapshot(pane)
                    telemetry.observe(final_snapshot)
                    if not (
                        limpar_campo
                        and _clear_armed_input(pane, session_name, final_snapshot, telemetry)
                    ):
                        reason = (
                            "input_ocupado_ou_travado"
                            if final_snapshot.state == "armed"
                            else "input_nao_observavel"
                        )
                        log.warning(
                            "tmux input indisponível ou armado antes do paste: session=%s",
                            session_name,
                        )
                        return _record_delivery_refusal(session_name, reason, telemetry)

                prior_prompt_count = _count_payload_prompt_lines(pane, sanitized)
                # Segunda leitura imediatamente antes do paste fecha a corrida
                # entre a observação anterior e uma digitação humana.
                latest_snapshot = _capture_input_snapshot(pane)
                telemetry.observe(latest_snapshot)
                # Aqui o campo já foi provado vazio: texto novo é de uma pessoa
                # digitando agora, e nem `limpar_campo` autoriza apagar.
                if latest_snapshot.state != "empty":
                    log.warning("tmux input mudou antes do paste: session=%s", session_name)
                    reason = (
                        "input_ocupado_ou_travado"
                        if latest_snapshot.state == "armed"
                        else "input_nao_observavel"
                    )
                    return _record_delivery_refusal(session_name, reason, telemetry)
                if not _paste_loaded_buffer(pane, buf_name):
                    return _record_delivery_refusal(session_name, "paste_falhou", telemetry)
                paste_ok = True
                paste_deadline = time.monotonic() + _SUBMIT_CONFIRM_TIMEOUT_S
                pasted = _wait_for_input(
                    pane,
                    lambda snapshot: _snapshot_contains_payload(snapshot, sanitized),
                    paste_deadline,
                    on_snapshot=telemetry.observe,
                )
                if pasted is None:
                    final_snapshot = _capture_input_snapshot(pane)
                    telemetry.observe(final_snapshot)
                    if _snapshot_proves_owned_payload(final_snapshot, sanitized):
                        _send_key(pane, "C-u")
                    log.warning("tmux paste não observado no input: session=%s", session_name)
                    return _record_delivery_refusal(session_name, "paste_nao_confirmado", telemetry)

                submit_deadline = time.monotonic() + _SUBMIT_CONFIRM_TIMEOUT_S
                confirmed, enter_attempts = _confirm_armed_submission(
                    pane,
                    sanitized,
                    prior_prompt_count=prior_prompt_count,
                    deadline=submit_deadline,
                    max_enter_attempts=_SUBMIT_MAX_ENTER_ATTEMPTS,
                    telemetry=telemetry,
                )
                if confirmed:
                    with _ULTIMO_ENTREGUE_GUARD:
                        _ULTIMO_ENTREGUE[session_name] = sanitized
                    return _record_delivery_success(session_name, telemetry)

                # Só limpa quando a pane ainda prova que o texto é o nosso.
                final_snapshot = _capture_input_snapshot(pane)
                telemetry.observe(final_snapshot)
                if _snapshot_proves_owned_payload(final_snapshot, sanitized):
                    _send_key(pane, "C-u")
                log.warning(
                    "tmux Enter sem confirmação: session=%s attempts=%d",
                    session_name,
                    enter_attempts,
                )
                reason = "envio_incerto" if confirmed is None else "envio_nao_confirmado"
                return _record_delivery_refusal(session_name, reason, telemetry)
            finally:
                # paste-buffer -d descarta no caminho feliz. Em falha anterior
                # ao paste, o buffer ainda existe e precisa de cleanup.
                if not paste_ok:
                    _delete_tmux_buffer(server, buf_name)
        except libtmux_exc.LibTmuxException:
            return _record_delivery_refusal(session_name, "erro_tmux", telemetry)
    finally:
        lock.release()


def _recover_input_sync(session_name: str) -> dict[str, bool | int | str]:
    """Executa a escada determinística do endpoint ``destrava``."""
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return {"tmux_delivered": False, "degrau": 5, "acao": "sessao_ausente"}

    try:
        lock = _acquire_dispatch_lock(session_name)
    except TmuxSessionBusyError:
        return {"tmux_delivered": False, "degrau": 5, "acao": "sessao_ocupada"}

    try:
        session = server.sessions.get(session_name=session_name)
        pane = session.active_pane
        current_cmd = (pane.pane_current_command or "").lower()
        if current_cmd not in _EXPECTED_PANE_COMMANDS:
            return {"tmux_delivered": False, "degrau": 5, "acao": "pane_incompativel"}

        try:
            # Degrau 1: fecha modal, se houver. Até 3x de propósito — no
            # terminal, um Escape sozinho na maioria esmagadora não resolve
            # nada (overlay em camada, menu de autocomplete). Mas o estado é
            # checado ENTRE cada tecla, e o loop para assim que confirmar
            # "empty": dois Escapes seguidos com o prompt JÁ vazio é o atalho
            # nativo do próprio Claude Code pra abrir o menu de rewind
            # (Esc+Esc, documentado em code.claude.com/docs/en/interactive-mode)
            # — trocaria um destravamento inofensivo por uma tela de navegação
            # que este endpoint não reconhece nem sabe fechar (não bate no
            # formato de caixa de input que `_capture_input_snapshot` espera).
            snapshot = _capture_input_snapshot(pane)
            for _ in range(3):
                if snapshot.state == "empty":
                    break
                if not _send_key(pane, "Escape"):
                    return {"tmux_delivered": False, "degrau": 5, "acao": "escape_falhou"}
                read_deadline = time.monotonic() + _PRE_PASTE_CONFIRM_TIMEOUT_S
                observed = _wait_for_input(
                    pane,
                    lambda candidate: candidate.state != "unknown",
                    read_deadline,
                )
                if observed is None:
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "input_nao_observavel",
                    }
                snapshot = observed
            # Degrau 2: Escape deixou um input vazio; não existe texto a enviar.
            if snapshot.state == "empty":
                return _record_confirmed_recovery(
                    session_name,
                    {"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"},
                )

            armed_text = snapshot.content
            prior_prompt_count = _count_payload_prompt_lines(pane, armed_text)

            # Degrau 3: um Enter, com comprovação observável.
            confirmed, _ = _confirm_armed_submission(
                pane,
                armed_text,
                prior_prompt_count=prior_prompt_count,
                deadline=time.monotonic() + _RECOVERY_STEP_TIMEOUT_S,
                max_enter_attempts=1,
            )
            if confirmed:
                return _record_confirmed_recovery(
                    session_name,
                    {"tmux_delivered": True, "degrau": 3, "acao": "enter"},
                )

            current = _wait_for_input(
                pane,
                lambda candidate: candidate.state != "unknown",
                time.monotonic() + _RECOVERY_STEP_TIMEOUT_S,
            )
            if current is not None and current.state == "empty":
                return {
                    "tmux_delivered": False,
                    "degrau": 5,
                    "acao": "submissao_nao_confirmada",
                }
            if (
                current is None
                or current.state != "armed"
                or current.content != armed_text
                or not armed_text
                or _PASTED_TEXT_MARKER.search(armed_text)
            ):
                return {
                    "tmux_delivered": False,
                    "degrau": 5,
                    "acao": "texto_armado_nao_recuperavel",
                }
            if not _input_is_fully_visible_single_line(pane, armed_text):
                return {
                    "tmux_delivered": False,
                    "degrau": 5,
                    "acao": "texto_armado_nao_totalmente_visivel",
                }

            # Degrau 4: guarda o texto antes de limpar. Revalida imediatamente
            # antes do C-u para nunca apagar texto novo digitado por uma pessoa.
            buf_name = _load_tmux_buffer(server, armed_text)
            if buf_name is None:
                return {"tmux_delivered": False, "degrau": 5, "acao": "buffer_falhou"}
            preserve_buffer = False
            try:
                latest = _capture_input_snapshot(pane)
                if (
                    latest.state != "armed"
                    or latest.content != armed_text
                    or not _input_is_fully_visible_single_line(pane, armed_text)
                ):
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "texto_armado_mudou",
                    }
                if not _send_key(pane, "C-u"):
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "limpeza_falhou",
                    }
                preserve_buffer = True
                cleared_snapshot = _wait_for_input(
                    pane,
                    lambda candidate: candidate.state == "empty",
                    time.monotonic() + _RECOVERY_STEP_TIMEOUT_S,
                    incompatible=lambda candidate: candidate.state == "armed",
                )
                if cleared_snapshot is None:
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "limpeza_nao_confirmada_buffer_preservado",
                        "buffer_name": buf_name,
                    }
                if not _paste_loaded_buffer(pane, buf_name, delete_after=False):
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "recolagem_falhou_buffer_preservado",
                        "buffer_name": buf_name,
                    }
                paste_deadline = time.monotonic() + _SUBMIT_CONFIRM_TIMEOUT_S
                pasted = _wait_for_input(
                    pane,
                    lambda candidate: _snapshot_contains_payload(candidate, armed_text),
                    paste_deadline,
                )
                if pasted is None:
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "recolagem_nao_confirmada_buffer_preservado",
                        "buffer_name": buf_name,
                    }
                submit_deadline = time.monotonic() + _SUBMIT_CONFIRM_TIMEOUT_S
                confirmed, _ = _confirm_armed_submission(
                    pane,
                    armed_text,
                    prior_prompt_count=prior_prompt_count,
                    deadline=submit_deadline,
                    max_enter_attempts=1,
                )
                if confirmed:
                    preserve_buffer = False
                    return _record_confirmed_recovery(
                        session_name,
                        {
                            "tmux_delivered": True,
                            "degrau": 4,
                            "acao": "recolar_enter",
                        },
                    )
                return {
                    "tmux_delivered": False,
                    "degrau": 5,
                    "acao": "submissao_nao_confirmada_buffer_preservado",
                    "buffer_name": buf_name,
                }
            except libtmux_exc.LibTmuxException:
                if preserve_buffer:
                    return {
                        "tmux_delivered": False,
                        "degrau": 5,
                        "acao": "erro_tmux_buffer_preservado",
                        "buffer_name": buf_name,
                    }
                raise
            finally:
                # Antes do C-u, o texto original continua no input e o buffer é
                # descartável. Depois dele, qualquer falha mantém uma cópia
                # nomeada e devolve esse nome ao usuário.
                if not preserve_buffer:
                    _delete_tmux_buffer(server, buf_name)
        except libtmux_exc.LibTmuxException:
            return {"tmux_delivered": False, "degrau": 5, "acao": "erro_tmux"}
    finally:
        lock.release()


async def recover_input(session_name: str) -> dict[str, bool | int | str]:
    """Executa Escape → inspeção → Enter → recolagem segura, fora do event loop."""
    return await _run_tmux_operation(_recover_input_sync, session_name)


def _press_enter_sync(session_name: str) -> bool:
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return False
    try:
        lock = _acquire_dispatch_lock(session_name)
    except TmuxSessionBusyError:
        return False
    try:
        session = server.sessions.get(session_name=session_name)
        pane = session.active_pane
        return _send_key(pane, "Enter")
    finally:
        lock.release()


async def press_enter(session_name: str) -> bool:
    """Envia só `Enter` no pane ativo. Idempotente: sem prompt aberto, vira
    no-op no CC. Usado pelo `/model` pra confirmar picker quando ele aparece —
    sem picker, o Enter cai em prompt vazio e o CC ignora.

    Retorna False quando a sessão não existe ou libtmux falha — caller decide.
    """
    return await asyncio.to_thread(_press_enter_sync, session_name)


def _send_named_key_sync(session_name: str, key: str) -> bool:
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return False
    try:
        lock = _acquire_dispatch_lock(session_name)
    except TmuxSessionBusyError:
        return False
    try:
        session = server.sessions.get(session_name=session_name)
        pane = session.active_pane
        return _send_key(pane, key)
    finally:
        lock.release()


# O freio (`/interromper`). Escape antes da primeira linha do turno faz o Claude Code
# cancelar e DEVOLVER o pedido à caixa de entrada; a caixa armada recusa o envio seguinte
# (`input_ocupado_ou_travado`) — medido no canarinho em 27/09, pelo modo conversa. O freio
# só limpa o que prova ser nosso: o último texto que o cockpit entregou àquela sessão,
# idêntico, numa caixa que estava vazia antes do Escape (o mesmo critério do C-u do envio).
_ULTIMO_ENTREGUE: dict[str, str] = {}
_ULTIMO_ENTREGUE_GUARD = threading.Lock()
_RECLAIM_TIMEOUT_S = 1.5


def _interrupt_sync(session_name: str) -> dict[str, bool]:
    server = _server_for(session_name)
    if not server.has_session(session_name):
        return {"parado": False, "pedido_limpo": False}
    try:
        lock = _acquire_dispatch_lock(session_name)
    except TmuxSessionBusyError:
        return {"parado": False, "pedido_limpo": False}
    try:
        pane = server.sessions.get(session_name=session_name).active_pane
        antes = _capture_input_snapshot(pane)
        if not _send_key(pane, "Escape"):
            return {"parado": False, "pedido_limpo": False}
        with _ULTIMO_ENTREGUE_GUARD:
            nosso = _ULTIMO_ENTREGUE.get(session_name)
        if antes.state != "empty" or not nosso or "\n" in nosso:
            return {"parado": True, "pedido_limpo": False}
        devolvido = _wait_for_input(
            pane,
            lambda snapshot: _snapshot_proves_owned_payload(snapshot, nosso),
            time.monotonic() + _RECLAIM_TIMEOUT_S,
        )
        if devolvido is None or not _send_key(pane, "C-u"):
            return {"parado": True, "pedido_limpo": False}
        with _ULTIMO_ENTREGUE_GUARD:
            if _ULTIMO_ENTREGUE.get(session_name) == nosso:
                del _ULTIMO_ENTREGUE[session_name]
        vazio = _wait_for_input(
            pane,
            lambda snapshot: snapshot.state == "empty",
            time.monotonic() + _RECLAIM_TIMEOUT_S,
        )
        return {"parado": True, "pedido_limpo": vazio is not None}
    except libtmux_exc.LibTmuxException:
        return {"parado": False, "pedido_limpo": False}
    finally:
        lock.release()


async def interrupt(session_name: str) -> dict[str, bool]:
    """Escape no pane e, se o Claude Code devolveu à caixa o pedido que o cockpit
    acabou de entregar, apaga-o — senão o envio seguinte fica recusado."""
    return await asyncio.to_thread(_interrupt_sync, session_name)


async def send_named_key(session_name: str, key: str) -> bool:
    """Envia uma tecla nomeada do `tmux send-keys` (ex.: `Escape`, `r`) no pane
    ativo. Mesma semântica de `press_enter`, generalizada — usado pelo refresh
    manual de cota (`/usage` + `r` + `Escape`, ver `_build_painel_quotas`).

    Retorna False quando a sessão não existe ou libtmux falha — caller decide.
    """
    return await asyncio.to_thread(_send_named_key_sync, session_name, key)


_CC_COMPACT_QUEUED = re.compile(
    r"^[^\S\n]*❯[^\S\n]+Press up to edit queued messages\b[^\n]*\n.*\besc to interrupt\b",
    re.MULTILINE | re.DOTALL,
)


def parse_fila_from_pane(excerpt: str | None) -> bool | None:
    """Há mensagem na fila do CC esperando o turno em voo acabar? `None` sem pane.

    O `/compact` mandado no meio de um turno espera ali, como no terminal; a
    barra do cockpit só desiste da espera quando a fila some sem ele começar.
    """
    if not excerpt:
        return None
    return _CC_COMPACT_QUEUED.search(excerpt) is not None


async def send_message(
    session_name: str, text: str, *, limpar_campo: bool = False
) -> DeliveryResult:
    """Cola `text` no pane ativo via tmux paste-buffer e submete com Enter.

    Sequência observável:
        confirma input vazio → paste-buffer -d -p -r → confirma payload armado →
        Enter (até 3 tentativas enquanto o mesmo payload permanece armado) →
        confirma input vazio ou nova linha transcrita.

    Preserva multilinha (envelope do Cockpit tem 30+ linhas); só sanitiza CR
    isolados. Buffer nomeado por uuid evita race entre dispatches concorrentes.
    `-p` ativa bracketed paste — CC consolida o bloco em mensagem única em vez
    de submeter linha-a-linha; `-r` garante que o \\n continue \\n mesmo quando
    o `-p` não tem efeito (ver `_paste_loaded_buffer`).

    ``unknown`` é transitório até os tetos independentes de pré-paste (8s) e
    submissão (6s). ``delivered`` só com prova observável. Por padrão, C-u só
    limpa um payload ainda reconhecido como o nosso. ``limpar_campo=True``
    autoriza descartar o rascunho antes da colagem, com confirmação de vazio.

    O retorno distingue os três desfechos (ver ``DeliveryResult``): quem quiser
    reenviar sozinho precisa checar ``safe_to_resend``, não só ``delivered`` —
    reenviar um desfecho incerto duplica a mensagem no agente.
    """
    return await _run_tmux_operation(
        functools.partial(_send_message_sync, limpar_campo=limpar_campo), session_name, text,
    )
