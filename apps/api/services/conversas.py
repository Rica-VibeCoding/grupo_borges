"""A lista de conversas do Claude Code de um agente (F2 de `docs/conversas/PLANO.md`).

Lê a pasta do cwd do agente em `~/.claude/projects/` e devolve um resumo por
JSONL: título, turnos, tamanho, hora da última escrita. O estado que o JSONL
não guarda (título estacionado, nota, estrela) vem da `conversa_meta`, que o
chamador passa pronta.

**JSONL não é formato documentado.** Por isso o parser só olha o que precisa —
as linhas curtas de metadado (`custom-title`, `ai-title`, `last-prompt`) e as
mensagens do usuário — e engole qualquer linha que não entenda. Linha quebrada
(arquivo truncado, ou a última linha ainda sendo escrita) é pulada, nunca
derruba a lista.

**Custo.** Contar turnos pede o arquivo inteiro: a contagem não mora no fim.
O catálogo persistente usa este parser em lotes. A leitura pontual de títulos
e arquivos mantém também o cache local. Três coisas mantêm isso barato:

- a janela de 30 dias (mais as ⭐) filtra por `mtime` ANTES de abrir arquivo;
- o cache é por `(inode, mtime, tamanho)`, e conversa que só cresceu é lida
  **do ponto onde parou** — o JSONL do CC é só-acréscimo, então depois da
  primeira leitura só a conversa viva custa alguma coisa, e só o trecho novo;
- a linha grande (resultado de ferramenta, anexo, resposta) não passa pelo
  `json.loads`: ela é descartada pelos bytes antes.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import threading
import unicodedata
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any, Collection, Iterable, Iterator

from orchestrator.lifecycle_ruido import eh_interrupcao, eh_ruido_de_lifecycle
from services import briefing_retorno, checkpoints
from services.operacao_conversa import PREFIXO_DO_PEDIDO
from services.residuo_de_troca import eh_residuo_de_troca
from services.tmux_driver import _SESSION_ID_PATTERN

logger = logging.getLogger(__name__)

JANELA_SEGUNDOS = 30 * 24 * 3600
#: JSONL escrito há menos que isso e que não é a conversa desta linha está
#: aberta em outro lugar (outro terminal, outro agente) — 🔒.
ESCRITA_RECENTE_SEGUNDOS = 120
#: Até este número de turnos a conversa é "curta" e fica escondida por padrão.
TURNOS_CURTA = 2
_TITULO_MAX = 80

_PREFIXOS_METADADOS = tuple(
    f'{{"type":"{tipo}"'.encode()
    for tipo in ("custom-title", "ai-title", "last-prompt", "file-history-snapshot")
)
_MARCA_USER = re.compile(rb'"type"\s*:\s*"user"')
_MARCA_TOOL_RESULT = re.compile(rb'"type"\s*:\s*"tool_result"')
_MARCA_TOOL_USE = re.compile(rb'"type"\s*:\s*"tool_use"')
_TIMESTAMP_RE = re.compile(rb'"timestamp"\s*:\s*"([^"\\]+)"')
#: Ferramentas que escrevem arquivo, e a chave do caminho no `input` delas.
_FERRAMENTAS_DE_EDICAO = {
    "Write": "file_path", "Edit": "file_path", "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
_MARCAS_DE_EDICAO = tuple(f'"name":"{nome}"'.encode() for nome in _FERRAMENTAS_DE_EDICAO)
_SYSTEM_REMINDER_RE = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)


@dataclass
class _Resumo:
    """O que a leitura do JSONL extrai. Sempre a ÚLTIMA ocorrência do metadado."""

    custom: str | None = None
    ai: str | None = None
    prompt: str | None = None
    primeira: str | None = None
    iniciada_em: int | None = None
    turnos: int = 0
    #: Caminhos que a conversa mexeu, como o JSONL grava (absolutos ou relativos ao cwd).
    arquivos: set[str] = field(default_factory=set)
    cwd: str | None = None


@dataclass
class _Entrada:
    ino: int
    mtime_ns: int
    tamanho: int
    lido_ate: int
    resumo: _Resumo = field(default_factory=_Resumo)


_cache: dict[str, _Entrada] = {}
_trava = threading.Lock()


def _normalizar(texto: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    )
    return " ".join(sem_acento.casefold().split())


def nomes_do_agente(agent: dict[str, Any]) -> set[str]:
    """Os nomes que, como título, valem por "sem título".

    O boot dá o nome do agente a toda conversa (`/rename` do `subir-frota.sh`),
    e medido em 01/10 a `custom-title` do Pavan é "Pavan" ou "José Pavan". Por
    isso entram o slug, a sessão tmux, o nome inteiro e cada palavra dele.
    """
    nomes: set[str] = set()
    for valor in (agent.get("slug"), agent.get("tmux_session"), agent.get("name")):
        if not isinstance(valor, str) or not valor.strip():
            continue
        normal = _normalizar(valor)
        nomes.add(normal)
        nomes.update(p for p in re.split(r"[\s\-_]+", normal) if len(p) >= 3)
    return nomes


def _linha_curta(texto: str | None) -> str | None:
    if not isinstance(texto, str):
        return None
    limpo = " ".join(_SYSTEM_REMINDER_RE.sub(" ", texto).split())
    if not limpo:
        return None
    return limpo if len(limpo) <= _TITULO_MAX else limpo[: _TITULO_MAX - 1].rstrip() + "…"


def _texto_do_usuario(payload: dict[str, Any]) -> str | None:
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        partes = [
            b.get("text")
            for b in content
            if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
        ]
        return "\n".join(partes) if partes else None
    return None


def _eh_turno(payload: dict[str, Any]) -> str | None:
    """O texto do pedido, se a linha é um turno de verdade do usuário."""
    if payload.get("type") != "user":
        return None
    if payload.get("isSidechain") or payload.get("isMeta") or payload.get("isCompactSummary"):
        return None
    texto = _texto_do_usuario(payload)
    if not texto or not texto.strip():
        return None
    if eh_ruido_de_lifecycle(texto) or eh_interrupcao(texto):
        return None
    return texto


def eh_pedido_do_cockpit(texto: str) -> bool:
    """O pedido de estacionar que o cockpit manda na troca — a régua do feed (F13)."""
    return texto.lstrip().startswith(PREFIXO_DO_PEDIDO)


#: Cabeçalho de recado entre agentes e o invólucro de texto colado: o assunto vem depois.
_CABECALHO_RE = re.compile(r"^\s*(?:<pasted_content\b[^>]*>\s*|\[(?:recado|volta:?)\b[^\]]*(?:\]\s*|$))+")
_AVISO_DE_MAQUINA_RE = re.compile(r"^\s*(?:<task-notification\b|The \S+ plugin sent a message:)")


def _fala_que_da_nome(texto: str | None) -> str | None:
    """A fala sem o cabeçalho de máquina; `None` se ela é só aviso (Checkpoint, tarefa que acabou)."""
    if not isinstance(texto, str):
        return None
    limpo = _CABECALHO_RE.sub("", _SYSTEM_REMINDER_RE.sub(" ", texto))
    return None if _AVISO_DE_MAQUINA_RE.match(limpo) else _linha_curta(limpo)


def _prompt_aproveitavel(texto: str | None) -> str | None:
    """`last-prompt` que é comando (`/clear`, `/rename`) não serve de título."""
    curto = _fala_que_da_nome(texto)
    if curto is None or curto.startswith("/"):
        return None
    return curto


def _absorver(resumo: _Resumo, linha: bytes) -> None:
    if resumo.iniciada_em is None:
        timestamp = _TIMESTAMP_RE.search(linha)
        if timestamp is not None:
            try:
                texto = timestamp.group(1).decode("ascii").replace("Z", "+00:00")
                instante = datetime.fromisoformat(texto)
                if instante.utcoffset() is not None:
                    resumo.iniciada_em = int(instante.timestamp() * 1000)
            except (UnicodeDecodeError, ValueError):
                pass
    if linha.startswith(_PREFIXOS_METADADOS):
        try:
            payload = json.loads(linha)
        except ValueError:
            return
        tipo = payload.get("type")
        if tipo == "custom-title":
            resumo.custom = _linha_curta(payload.get("customTitle")) or resumo.custom
        elif tipo == "ai-title":
            resumo.ai = _linha_curta(payload.get("aiTitle")) or resumo.ai
        elif tipo == "last-prompt":
            resumo.prompt = _prompt_aproveitavel(payload.get("lastPrompt")) or resumo.prompt
        elif tipo == "file-history-snapshot":
            _absorver_snapshot(resumo, payload)
        return
    if _MARCA_TOOL_USE.search(linha) and any(m in linha for m in _MARCAS_DE_EDICAO):
        _absorver_edicoes(resumo, linha)
        return
    if not _MARCA_USER.search(linha) or _MARCA_TOOL_RESULT.search(linha):
        return
    try:
        payload = json.loads(linha)
    except ValueError:
        return
    if not isinstance(payload, dict):
        return
    if resumo.cwd is None and isinstance(payload.get("cwd"), str):
        resumo.cwd = payload["cwd"]
    texto = _eh_turno(payload)
    if texto is None or eh_pedido_do_cockpit(texto):
        return
    resumo.turnos += 1
    if resumo.primeira is None:
        resumo.primeira = _fala_que_da_nome(texto)


def _absorver_snapshot(resumo: _Resumo, payload: dict[str, Any]) -> None:
    """Os arquivos com backup no `file-history-snapshot` (F7).

    O CC grava um snapshot no começo de cada turno do usuário, com os arquivos
    que a conversa editou até ali — caminho absoluto, ou relativo ao cwd quando
    o arquivo mora dentro dele.
    """
    snapshot = payload.get("snapshot")
    backups = snapshot.get("trackedFileBackups") if isinstance(snapshot, dict) else None
    if isinstance(backups, dict):
        resumo.arquivos.update(c for c in backups if isinstance(c, str) and c)


def _absorver_edicoes(resumo: _Resumo, linha: bytes) -> None:
    """Os caminhos das chamadas `Write`/`Edit` de uma resposta do assistente.

    O snapshot só registra o que foi editado ATÉ o turno do usuário seguinte:
    o que o último turno da conversa escreveu não aparece nele. Medido no
    Omarchy (01/10): 24 de 100 arquivos escritos ficavam de fora assim.
    """
    try:
        payload = json.loads(linha)
    except ValueError:
        return
    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, list):
        return
    for bloco in content:
        if not isinstance(bloco, dict) or bloco.get("type") != "tool_use":
            continue
        chave = _FERRAMENTAS_DE_EDICAO.get(bloco.get("name"))
        entrada = bloco.get("input")
        caminho = entrada.get(chave) if chave and isinstance(entrada, dict) else None
        if isinstance(caminho, str) and caminho:
            resumo.arquivos.add(caminho)


def _iterar_linhas_completas(arquivo, inicio: int, limite: int) -> Iterator[tuple[bytes, int]]:
    """Linhas completas até o tamanho observado, com offset em bytes."""
    arquivo.seek(inicio)
    posicao = inicio
    while posicao < limite:
        linha = arquivo.readline(limite - posicao)
        if not linha.endswith(b"\n"):
            return
        posicao += len(linha)
        yield linha[:-1], posicao


def _linhas_completas(caminho: Path, inicio: int) -> Iterator[tuple[bytes, int]]:
    with caminho.open("rb") as arquivo:
        yield from _iterar_linhas_completas(arquivo, inicio, os.fstat(arquivo.fileno()).st_size)


def _resumir(caminho: Path, st: os.stat_result) -> _Resumo:
    """Resumo do JSONL, relendo só o trecho que o cache ainda não viu."""
    chave = str(caminho)
    entrada = _cache.get(chave)
    if (
        entrada is not None
        and entrada.ino == st.st_ino
        and entrada.mtime_ns == st.st_mtime_ns
        and entrada.tamanho == st.st_size
    ):
        return entrada.resumo
    if entrada is not None and entrada.ino == st.st_ino and st.st_size > entrada.tamanho:
        resumo = replace(entrada.resumo, arquivos=set(entrada.resumo.arquivos))
        inicio = entrada.lido_ate
    else:
        resumo = _Resumo()
        inicio = 0
    lido_ate = inicio
    try:
        for linha, lido_ate in _linhas_completas(caminho, inicio):
            _absorver(resumo, linha)
    except OSError as exc:
        logger.warning("conversas: leitura de %s falhou (%s)", caminho, exc)
    _cache[chave] = _Entrada(
        ino=st.st_ino, mtime_ns=st.st_mtime_ns, tamanho=st.st_size,
        lido_ate=lido_ate, resumo=resumo,
    )
    return resumo


def _titulo(
    session_id: str, resumo: _Resumo, meta: dict[str, Any] | None, nomes: set[str]
) -> tuple[str, str]:
    """Ordem de queda do contrato, com o nome dado pelo Rica na frente (F14). Nunca vazio."""
    renomeada = _linha_curta(meta.get("renomeada")) if meta else None
    if renomeada:
        return renomeada, "renomeada"
    estacionado = _linha_curta(meta.get("titulo")) if meta else None
    if estacionado:
        return estacionado, "estacionada"
    if resumo.custom and _normalizar(resumo.custom) not in nomes:
        return resumo.custom, "custom"
    # O nome do Checkpoint também é automático: para a tela, a origem é a mesma.
    automatico = checkpoints.titulo(session_id) or resumo.ai
    if automatico:
        return automatico, "ai"
    # O catálogo ainda guarda resumos de antes desta régua: limpa também aqui.
    if prompt := _fala_que_da_nome(resumo.prompt):
        return prompt, "prompt"
    if primeira := _fala_que_da_nome(resumo.primeira):
        return primeira, "primeira"
    return f"Conversa {session_id[:8]}", "primeira"


def titulo_de(
    pasta: Path | None,
    session_id: str,
    *,
    nomes: set[str],
    meta: dict[str, Any] | None,
) -> str:
    """O título de uma conversa só, pela ordem de queda — o do `/clear` da Nova conversa."""
    achada = localizar(pasta, session_id) if pasta is not None else None
    if achada is None:
        resumo = _Resumo()
    else:
        with _trava:
            resumo = _resumir(*achada)
    return _titulo(session_id, resumo, meta, nomes)[0]


def _absolutos(resumo: _Resumo, cwd_padrao: str | None) -> list[str]:
    """Os arquivos da conversa em caminho absoluto; relativo resolve no cwd dela."""
    base = resumo.cwd or cwd_padrao
    saida: set[str] = set()
    for caminho in resumo.arquivos:
        if os.path.isabs(caminho):
            saida.add(os.path.normpath(caminho))
        elif base:
            saida.add(os.path.normpath(os.path.join(base, caminho)))
    return sorted(saida)


def arquivos_de(caminho: Path, st: os.stat_result, *, cwd_padrao: str | None) -> list[str]:
    """Os arquivos que a conversa mexeu (snapshot + `Write`/`Edit`), absolutos.

    Arquivo mexido só por Bash (`sed -i`, `cat >`, `git mv`) não aparece: o
    JSONL não diz qual caminho um comando tocou.
    """
    with _trava:
        resumo = _resumir(caminho, st)
    return _absolutos(resumo, cwd_padrao)


def _arquivos(pasta: Path) -> Iterable[tuple[str, Path, os.stat_result]]:
    try:
        itens = list(os.scandir(pasta))
    except (FileNotFoundError, NotADirectoryError):
        return
    for item in itens:
        if not item.name.endswith(".jsonl"):
            continue
        session_id = item.name[: -len(".jsonl")]
        if not _SESSION_ID_PATTERN.fullmatch(session_id):
            continue
        try:
            if not item.is_file(follow_symlinks=False):
                continue
            st = item.stat(follow_symlinks=False)
        except OSError:
            continue
        yield session_id, Path(item.path), st


def ids_na_pasta(pasta: Path) -> set[str]:
    """Os IDs com JSONL na pasta, para detectar o nascimento após /clear."""
    return {session_id for session_id, _, _ in _arquivos(pasta)}


def mais_recente(pasta: Path) -> str | None:
    """O ID do JSONL com mtime mais novo, atualizado pelo --resume na largada."""
    melhor = max(_arquivos(pasta), key=lambda item: item[2].st_mtime_ns, default=None)
    return melhor[0] if melhor is not None else None


def trava(
    session_id: str,
    st: os.stat_result,
    *,
    atual: str | None,
    atuais_de_outras: dict[str, str],
    agora: float,
    deixadas: Collection[str] = (),
) -> tuple[bool, str | None]:
    """🔒 e quem tem a conversa aberta.

    `atuais_de_outras` é `session_id → slug` da conversa atual de cada outra
    linha viva. Escrita há < 2 min sem ser a atual desta linha também trava,
    mas sem dono conhecido (outro terminal, `claude` solto): `(True, None)`.
    `deixadas` são as conversas que esta linha trocou há pouco pelo cockpit —
    a escrita recente delas foi desta linha, que já saiu delas.
    """
    dono = atuais_de_outras.get(session_id)
    if dono:
        return True, dono
    if (
        session_id != atual
        and session_id not in deixadas
        and agora - st.st_mtime < ESCRITA_RECENTE_SEGUNDOS
    ):
        return True, None
    return False, None


#: Fala na parte antiga depois deste prazo é gente que voltou a ela.
_FOLGA_DO_CHECKPOINT_S = 120


def _ultima_fala(caminho: Path) -> float | None:
    """Epoch s do último turno no fim do arquivo; `None` se não achou nenhum com hora."""
    with caminho.open("rb") as arquivo:
        arquivo.seek(max(0, os.fstat(arquivo.fileno()).st_size - LEITURA_MAX_BYTES))
        linhas = arquivo.read().splitlines()
    for linha in reversed(linhas):
        if not _MARCA_USER.search(linha) or _MARCA_TOOL_RESULT.search(linha):
            continue
        try:
            payload = json.loads(linha)
            if isinstance(payload, dict) and _eh_turno(payload):
                return datetime.fromisoformat(payload["timestamp"].replace("Z", "+00:00")).timestamp()
        except (ValueError, KeyError, AttributeError):
            continue
    return None


def parou_no_checkpoint(pasta: Path, session_id: str, quando: float) -> bool:
    """A parte existe e ninguém falou nela depois. Só abrir (`--resume`) mexe no arquivo, e não conta."""
    achada = localizar(pasta, session_id)
    if achada is None:
        return False
    limite = quando + _FOLGA_DO_CHECKPOINT_S
    if not quando or achada[1].st_mtime <= limite:
        return True
    try:
        fala = _ultima_fala(achada[0])
    except OSError:
        return False
    return fala is not None and fala <= limite


def partes_de_antes(pasta: Path, session_id: str) -> list[str]:
    """As partes que o Checkpoint deixou para trás nesta conversa, com arquivo na pasta."""
    return checkpoints.partes_de_antes(
        session_id, lambda sid, quando: parou_no_checkpoint(pasta, sid, quando)
    )


def localizar(pasta: Path, session_id: str) -> tuple[Path, os.stat_result] | None:
    """O JSONL da conversa, só se o id é um sessionId e o arquivo mora na pasta.

    Id fora do padrão (`../`, caminho, lixo) nem vira caminho. Depois do
    padrão, o caminho resolvido ainda tem de cair dentro da pasta, e link
    simbólico não conta — a mesma régua de `_arquivos`.
    """
    if not _SESSION_ID_PATTERN.fullmatch(session_id):
        return None
    caminho = pasta / f"{session_id}.jsonl"
    try:
        if caminho.resolve().parent != pasta.resolve():
            return None
        st = caminho.lstat()
    except OSError:
        return None
    if not caminho.is_file() or caminho.is_symlink():
        return None
    return caminho, st


class LixeiraIndisponivel(RuntimeError):
    """`gio` não existe no servidor. Nada foi apagado."""


class LixeiraFalhou(RuntimeError):
    """`gio trash` recusou o JSONL. Nada foi apagado."""


def _comando_gio() -> str | None:
    return shutil.which("gio")


def _gio_trash(gio: str, alvo: Path) -> str | None:
    """Manda para a lixeira; devolve a mensagem de erro, ou `None` se deu certo."""
    try:
        feito = subprocess.run(
            [gio, "trash", str(alvo)], capture_output=True, text=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return str(exc) or exc.__class__.__name__
    if feito.returncode != 0:
        return (feito.stderr or feito.stdout).strip() or f"gio saiu com {feito.returncode}"
    return None


def mandar_para_lixeira(pasta: Path, session_id: str, caminho: Path) -> dict[str, Any]:
    """Manda o JSONL e a pasta irmã `<id>/` (subagentes, anexos) para a lixeira.

    O JSONL vai primeiro: se ele falhar, nada saiu do lugar. A pasta irmã só
    vai depois; se ela falhar, a conversa já sumiu da lista e o que sobra é
    resto órfão — fica registrado em `pasta_irma`, não vira erro.
    """
    gio = _comando_gio()
    if gio is None:
        raise LixeiraIndisponivel("gio não está instalado no servidor; nada foi apagado")
    erro = _gio_trash(gio, caminho)
    if erro is not None:
        raise LixeiraFalhou(f"gio trash recusou a conversa ({erro}); nada foi apagado")
    with _trava:
        _cache.pop(str(caminho), None)

    irma = pasta / session_id
    if irma.is_symlink() or not irma.is_dir():
        pasta_irma = "ausente"
    elif irma.resolve().parent != pasta.resolve():
        pasta_irma = "ausente"
    else:
        erro = _gio_trash(gio, irma)
        if erro is None:
            pasta_irma = "lixeira"
        else:
            logger.warning("conversas: pasta irmã %s ficou (%s)", irma, erro)
            pasta_irma = "ficou"
    return {"id": session_id, "pasta_irma": pasta_irma}


def listar(
    pasta: Path,
    *,
    nomes: set[str],
    metas: dict[str, dict[str, Any]],
    atual: str | None,
    atuais_de_outras: dict[str, str],
    agora: float,
    deixadas: Collection[str] = (),
    cwd_padrao: str | None = None,
    com_pendencia: bool = True,
    anterior: str | None = None,
) -> list[dict[str, Any]]:
    """Todas as conversas da janela (30 dias + ⭐), da mais recente para a mais antiga.

    Filtro, busca e `curtas` ficam com quem chama (`filtrar`): aqui sai a lista
    inteira da janela, que é o que o cache precisa ver. A `pendencia` (F7) é
    contada fora da trava do parser: ela chama o `git`.
    """
    conversas: list[dict[str, Any]] = []
    arquivos: dict[str, tuple[list[str], float]] = {}
    with _trava:
        for session_id, caminho, st in _arquivos(pasta):
            meta = metas.get(session_id)
            estrela = bool(meta and meta.get("estrela"))
            if not estrela and agora - st.st_mtime > JANELA_SEGUNDOS:
                continue
            resumo = _resumir(caminho, st)
            arquivos[session_id] = (_absolutos(resumo, cwd_padrao), st.st_mtime)
            titulo, origem = _titulo(session_id, resumo, meta, nomes)
            eh_atual = session_id == atual
            bloqueada, bloqueada_por = trava(
                session_id,
                st,
                atual=atual,
                atuais_de_outras=atuais_de_outras,
                agora=agora,
                deixadas=deixadas,
            )
            conversas.append(
                {
                    "id": session_id,
                    "titulo": titulo,
                    "titulo_origem": origem,
                    "nota": (meta or {}).get("nota") or None,
                    "atualizada_em": st.st_mtime_ns // 1_000_000,
                    "iniciada_em": resumo.iniciada_em,
                    "turnos": resumo.turnos,
                    "bytes": st.st_size,
                    "estrela": estrela,
                    "concluida": bool(meta and meta.get("concluida")),
                    "atual": eh_atual,
                    "bloqueada": bloqueada,
                    "bloqueada_por": bloqueada_por,
                    "pendencia": None,
                    "guardada": session_id == anterior or _guardada(meta),
                }
            )
    if com_pendencia:
        for conversa in conversas:
            mexidos, ate = arquivos[conversa["id"]]
            conversa["pendencia"] = briefing_retorno.pendencia(mexidos, ate=ate, agora=agora)
    conversas.sort(key=lambda c: c["atualizada_em"], reverse=True)
    return conversas


def _guardada(meta: dict[str, Any] | None) -> bool:
    """A conversa tem marca do cockpit: estacionada, título, nota, estrela ou nome dado."""
    if not meta:
        return False
    campos = ("estacionada_em", "titulo", "nota", "estrela", "renomeada")
    return any(meta.get(campo) for campo in campos)


def filtrar(
    conversas: list[dict[str, Any]], *, filtro: str, q: str | None, curtas: bool
) -> tuple[list[dict[str, Any]], int]:
    """Aplica filtro e busca; depois esconde as curtas e conta quantas sumiram.

    A conversa atual e as ⭐ nunca são escondidas por serem curtas: a atual de
    um agente recém-limpo tem zero turnos e precisa aparecer, e a estrela é
    escolha explícita de guardar. A `guardada` (deixada por uma troca do
    cockpit, com título ou nota, renomeada ou a `anterior` da linha) também
    não (F17): a tela disse "ficou guardada no Histórico", e o Rica procura.

    Concluída (F14) só aparece no filtro `concluidas` — a não ser que seja a
    atual, que está em uso e não some de lista nenhuma.
    """
    if filtro == "concluidas":
        conversas = [c for c in conversas if c["concluida"]]
    else:
        conversas = [c for c in conversas if not c["concluida"] or c["atual"]]
    if filtro == "estrela":
        conversas = [c for c in conversas if c["estrela"]]
    elif filtro == "pendencia":
        conversas = [c for c in conversas if c["pendencia"]]
    termos = _normalizar(q or "").split()
    if termos:
        encontradas = []
        for conversa in conversas:
            texto = _normalizar(f'{conversa["titulo"]} {conversa["nota"] or ""}')
            if all(termo in texto for termo in termos):
                encontradas.append(conversa)
        conversas = encontradas
    if curtas:
        return conversas, 0
    visiveis = [
        c for c in conversas
        if c["turnos"] > TURNOS_CURTA or c["atual"] or c["estrela"] or c.get("guardada")
    ]
    return visiveis, len(conversas) - len(visiveis)


# ---------- F14: leitura da conversa ----------

#: Quantas mensagens a leitura devolve por padrão, e o teto do pedido.
LEITURA_PADRAO = 20
LEITURA_MAX = 100
#: Orçamento de bytes por janela de leitura reversa. Uma linha visível maior
#: que a janela pode exigir uma leitura adicional para preservar a mensagem.
LEITURA_MAX_BYTES = 4 << 20
_BLOCO_DO_FIM = 256 << 10
_TEXTO_MAX = 8000
_MARCA_ASSISTANT = re.compile(rb'"type"\s*:\s*"assistant"')
_MARCA_TEXTO = re.compile(rb'"type"\s*:\s*"text"')
_MARCA_CONTENT_STRING = re.compile(rb'"content"\s*:\s*"')


def _abrir_binario(caminho: Path):
    return caminho.open("rb")


def _em_ms(payload: dict[str, Any]) -> int | None:
    valor = payload.get("timestamp")
    if not isinstance(valor, str):
        return None
    try:
        return int(datetime.fromisoformat(valor.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
        return None


def _cortar(texto: str) -> str:
    return texto if len(texto) <= _TEXTO_MAX else texto[: _TEXTO_MAX - 1].rstrip() + "…"


def _fala_do_rica(payload: dict[str, Any]) -> str | None:
    if eh_residuo_de_troca(payload):
        return None
    texto = _eh_turno(payload)
    if texto is None:
        return None
    limpo = _SYSTEM_REMINDER_RE.sub("", texto).strip()
    return limpo or None


def _texto_do_agente(payload: dict[str, Any]) -> str | None:
    """Os blocos `text` de uma linha do assistente — sem ferramenta, sem pensamento."""
    if (payload.get("isSidechain") or payload.get("isApiErrorMessage")
            or payload.get("isMeta") or payload.get("isCompactSummary")):
        return None
    message = payload.get("message")
    if not isinstance(message, dict) or message.get("model") == "<synthetic>":
        return None
    content = message.get("content")
    if isinstance(content, str):
        return _SYSTEM_REMINDER_RE.sub("", content).strip() or None
    if not isinstance(content, list):
        return None
    partes = [
        b["text"].strip()
        for b in content
        if isinstance(b, dict) and b.get("type") == "text" and isinstance(b.get("text"), str)
    ]
    return _SYSTEM_REMINDER_RE.sub("", "\n\n".join(p for p in partes if p)).strip() or None


def _mensagem(linha: bytes) -> tuple[dict[str, Any], str | None] | None:
    """`(mensagem, id da resposta)` se a linha é fala do Rica ou texto do agente.

    Os bytes descartam antes do `json.loads` o que não pode ser mensagem:
    resultado de ferramenta e resposta do assistente sem bloco de texto.
    """
    if _MARCA_USER.search(linha):
        if _MARCA_TOOL_RESULT.search(linha):
            return None
    elif not _MARCA_ASSISTANT.search(linha) or not (
        _MARCA_TEXTO.search(linha) or _MARCA_CONTENT_STRING.search(linha)
    ):
        return None
    try:
        payload = json.loads(linha)
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    tipo = payload.get("type")
    if tipo == "user":
        message = payload.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return None
        texto, papel, resposta = _fala_do_rica(payload), "rica", None
    elif tipo == "assistant":
        texto, papel = _texto_do_agente(payload), "agente"
        message = payload.get("message")
        resposta = message.get("id") if isinstance(message, dict) else None
    else:
        return None
    if texto is None:
        return None
    return {"papel": papel, "texto": texto, "em": _em_ms(payload)}, resposta


def ler_fim(caminho: Path, st: os.stat_result, limite: int) -> tuple[list[dict[str, Any]], bool]:
    """Interface histórica de leitura de uma página, sobre o leitor paginado."""
    from services.conversas_leitura import ler_pagina

    mensagens, cursor = ler_pagina(caminho, st, limite, slug="", session_id=caminho.stem, cursor=None)
    return mensagens, cursor is not None


def ficha(
    caminho: Path,
    st: os.stat_result,
    session_id: str,
    *,
    meta: dict[str, Any] | None,
    nomes: set[str],
) -> dict[str, Any]:
    """Título, origem e turnos de uma conversa — a mesma leitura (e o cache) da lista."""
    with _trava:
        resumo = _resumir(caminho, st)
    titulo, origem = _titulo(session_id, resumo, meta, nomes)
    return {
        "titulo": titulo,
        "titulo_origem": origem,
        "turnos": resumo.turnos,
        "iniciada_em": resumo.iniciada_em,
    }
