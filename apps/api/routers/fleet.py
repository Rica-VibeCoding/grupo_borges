"""
GET /api/fleet — snapshot agregado da frota para a UI montar o dashboard em 1 request.

Combina o que `/api/agents` + N× `/instances` + N× `/sparkline` + agregados de
tasks devolveriam, num único payload. Resposta inclui status derivado (`offline`
quando a sessão tmux ou o Claude Code está ausente), pra UI não replicar regra.
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from config import get_settings

from db.store import GrupoBorgesDB, RUN_STALE_THRESHOLD_SECONDS
from services import claude_runtime, tmux_driver
from services.pergunta_motor import detecta_pergunta_motor
from services.pergunta_plano import OpcaoPlano, PlanoPendente, detecta_pergunta_plano
from services.voo_unico import VooUnico

router = APIRouter()
_CC_STATUS_PREFIX = "cc-status-"
# Par do `_AGENT_PAINEL_CONTEXTO_STALE_AFTER_SECONDS` (routers/agents.py): mesmo
# limiar do OFFLINE da frota, pra card e painel não julgarem o mesmo número com
# réguas diferentes.
CONTEXT_STALE_AFTER_SECONDS = 300

AgentStatus = Literal["ocioso", "trabalhando", "aguardando", "offline"]


class SparklineBucket(BaseModel):
    bucket: str  # ISO UTC "%Y-%m-%dT%H:00:00Z"
    count: int
    tokens: int = 0  # DS-58: SUM(input+output) da hora; altura da sparkline.


class PerguntaPlanoOut(BaseModel):
    id: str | None
    plano: str | None
    opcoes: list[OpcaoPlano]
    em_foco: int | None


class FleetAgent(BaseModel):
    # campos da tabela agents
    slug: str
    name: str
    role: str | None
    emoji: str | None
    tmux_session: str
    workspace_path: str
    cli_default: str
    model_default: str
    # Família de modelos do agente (agents.yaml). Drive o seletor de
    # modelo/effort do front; None = família Anthropic padrão.
    model_family: str | None = None
    capabilities: list[str]
    created_at: int
    updated_at: int
    # state agregado (LEFT JOIN agent_state)
    state_cli: str | None
    state_model: str | None
    current_task_id: str | None
    current_task_last_heartbeat: int | None = None
    last_seen: int | None
    pane_excerpt: str | None
    # A pergunta "trocar mesmo?" do CC aberta na tela (`{tipo: 'modelo' |
    # 'esforco', destino, opcao_em_foco}`), lida do MESMO `pane_excerpt` acima —
    # nenhuma captura a mais. None = tela sem a pergunta. A barra do chat
    # responde por `POST /api/agents/{slug}/confirmacao-motor`.
    pergunta_motor: dict[str, str | None] | None = None
    pergunta_plano: PerguntaPlanoOut | None = None
    executor_kind: str | None = None
    status_line: str | None = None
    active_task_label: str | None = None
    context_pct: float | None = None
    # O mesmo contexto em tokens. Vive ao lado do percentual porque a pílula do
    # composer mostra o tamanho, não a fração (Rica, 16/08: "sem teto, só tokens").
    context_tokens: int | None = None
    # Quando o `context_pct` foi MEDIDO, e se essa medida já não vale como atual.
    # Sem isto o card mostrava número de run morto com cara de leitura de agora.
    context_updated_at: int | None = None
    context_stale: bool = False
    session_started_at: int | None = None
    last_assistant_message: str | None = None
    token_usage_json: str | None = None
    lifecycle_status: str | None = None
    lifecycle_detail: str | None = None
    lifecycle_event: str | None = None
    lifecycle_updated_at: int | None = None
    pane_session_started_at: int | None = None
    # Posição na sidebar, arrastada pelo Rica. NULL = nunca foi arrastado, e aí
    # quem decide a posição é a ordem ditada que o front carrega.
    ordem: int | None = None
    # campos derivados/hidratados pelo snapshot
    status: AgentStatus
    sparkline: list[SparklineBucket]


class FleetKpis(BaseModel):
    total: int
    trabalhando: int
    aguardando: int
    ocioso: int
    offline: int
    tasks_active: int
    tasks_running: int
    tasks_blocked: int
    tasks_done: int


class FleetHealth(BaseModel):
    last_sync: int | None = Field(
        default=None, description="max(agents.last_seen). NULL se nenhum heartbeat ainda.",
    )
    server_now: int = Field(description="unix ts do servidor — UI calcula 'há Xs' contra isso")
    offline_threshold_seconds: int
    stale_threshold_seconds: int
    # JsonlWatcher (jsonl_watcher.py): alimenta o feed de todos os agentes. Task
    # viva não basta — em 01/09 o laço de religar ficou preso e a API seguiu
    # respondendo 200 por 1h19 sem ninguém acusar. `watcher_alive` já cruza task
    # viva com progresso recente; os dois campos abaixo são pro front explicar o
    # "desde quando" sem reimplementar a conta.
    watcher_alive: bool = False
    watcher_started_at: int | None = None
    watcher_last_progress_at: int | None = None
    watcher_stale_after_seconds: int | None = None


class FleetSnapshot(BaseModel):
    agents: list[FleetAgent]
    kpis: FleetKpis
    health: FleetHealth


_PASTA_DOS_PLANOS = Path.home() / ".claude" / "plans"
_PLANO_MAX_BYTES = 200_000


def _plano_do_arquivo(arquivo: str | None) -> str | None:
    """O plano pelo arquivo que o rodapé do menu mostra.

    Reserva de quando o gancho não entregou o texto: plano aberto antes de o
    gancho existir, ou API reiniciada (a memória dos pendentes some). O menu
    roda nesta máquina, então o arquivo é local; só vale dentro de
    `~/.claude/plans/`.
    """
    if not arquivo:
        return None
    caminho = Path(arquivo).expanduser()
    try:
        if caminho.resolve().parent != _PASTA_DOS_PLANOS.resolve() or caminho.stat().st_size > _PLANO_MAX_BYTES:
            return None
        return caminho.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None


async def _hydrate_pane_excerpts(
    agents: list[dict],
    sessoes_no_ar: set[str] | None = None,
    planos_pendentes: dict[str, PlanoPendente] | None = None,
) -> None:
    """`sessoes_no_ar` é o inventário que o snapshot já leu: sessão fora dele
    não tem tela, e perguntar ao tmux por ela custava subprocesso por agente
    desligado a cada leitura da frota — pra devolver o mesmo None."""
    async def capture(agent: dict) -> tuple[str, str | None]:
        session_name = agent.get("tmux_session")
        if not session_name:
            return agent["slug"], None
        if sessoes_no_ar is not None and session_name not in sessoes_no_ar:
            return agent["slug"], None
        return agent["slug"], await tmux_driver.capture_pane_excerpt(session_name)

    results = await asyncio.gather(*(capture(agent) for agent in agents))
    by_slug = dict(results)
    now = int(time.time())
    for agent in agents:
        excerpt = by_slug.get(agent["slug"])
        agent["pane_excerpt"] = excerpt
        pergunta = detecta_pergunta_motor(excerpt)
        agent["pergunta_motor"] = pergunta.como_dict() if pergunta is not None else None
        menu = detecta_pergunta_plano(excerpt)
        pendente = planos_pendentes.get(agent["slug"]) if planos_pendentes is not None else None
        agent["pergunta_plano"] = None if menu is None else PerguntaPlanoOut(
            id=pendente["id"] if pendente is not None else None,
            plano=pendente["plano"] if pendente is not None else _plano_do_arquivo(menu.arquivo),
            opcoes=menu.opcoes,
            em_foco=menu.em_foco,
        )
        elapsed = tmux_driver.parse_session_elapsed_from_pane(excerpt)
        # statusline do CLI é mais fresco que agent_instances quando o usuário
        # fez /clear ou reiniciou o claude dentro da mesma tmux session.
        agent["pane_session_started_at"] = now - elapsed if elapsed is not None else None


def _num_or_none(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def pct_do_contexto(context_window: dict) -> float | None:
    # O CC 2.1.336 calcula used_percentage pelo autoCompactWindow (250 mil no
    # Sobral). Por ordem do Rica em 05/12, a régua única da frota usa a janela
    # inteira do modelo e só os tokens de entrada.
    usage = context_window.get("current_usage")
    size = _int_or_none(context_window.get("context_window_size"))
    if not isinstance(usage, dict) or not usage or size is None or size <= 0:
        return _num_or_none(context_window.get("used_percentage"))
    tokens = sum(
        _int_or_none(usage.get(campo)) or 0
        for campo in ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    )
    return round(tokens / size * 100)


def _read_cc_context(session_id: str) -> tuple[float | None, int | None, int | None]:
    """O percentual, o TAMANHO em tokens e a hora em que foram medidos.

    Devolver só o percentual era o que deixava `_marca_contexto_velho` cego no
    caminho Claude Code: sem carimbo não há como um número envelhecer.

    Os tokens saem da soma de `current_usage`, e não do `total_input_tokens` ao
    lado: é a conta que o painel do agente já faz (`agents.py`), e o mesmo
    contexto não pode render dois números diferentes em duas telas do cockpit.
    """
    path = Path("/tmp") / f"{_CC_STATUS_PREFIX}{session_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None, None
    if not isinstance(payload, dict):
        return None, None, None
    context_window = payload.get("context_window")
    if not isinstance(context_window, dict):
        return None, None, None
    usage = context_window.get("current_usage")
    tokens = (
        sum(
            _int_or_none(usage.get(campo)) or 0
            for campo in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
            )
        )
        if isinstance(usage, dict)
        else None
    )
    return (
        pct_do_contexto(context_window),
        tokens,
        _int_or_none(payload.get("updated_at")),
    )


async def _hydrate_cc_context_pct(db: GrupoBorgesDB, agents: list[dict]) -> None:
    """O contexto é o da sessão que está NO AR — ou zero.

    Andava pra trás nas sessões recentes até achar um arquivo legível, e era
    isso que publicava o percentual de uma sessão morta como se fosse de agora:
    depois do `/clear` a sessão nova leva minutos até escrever a primeira
    statusline (medido no Canário em 10/08 — clear 16h01, arquivo só 16h24), e
    nessa janela inteira o card mostrava os 16% da conversa que o Rica tinha
    acabado de apagar.

    Sem número da sessão atual o valor é zero, nunca o da anterior: ordem do
    Rica — *"ou mostra a verdade, se o harness não entrega, então colocar 0"*.
    E zero é o que o próprio harness diz nesse estado — sessão recém-aberta
    grava `used_percentage: null` com `total_input_tokens: 0`.
    """
    async def hydrate(agent: dict) -> None:
        runtime = await claude_runtime.runtime_for_agent(agent)
        session_id = runtime.session_id if runtime is not None else None
        if get_settings().local_claude_telemetry:
            if runtime is not None and session_id is None:
                session_id = await claude_runtime.session_from_db(db, agent["slug"])
            status = await asyncio.to_thread(claude_runtime.read_status, session_id) if session_id else None
            pct, tokens, measured = await asyncio.to_thread(_read_cc_context, session_id) if status else (None, None, None)
            agent["context_pct"] = pct
            agent["context_tokens"] = tokens
            agent["context_updated_at"] = measured
            model = status.get("model") if status else None
            if isinstance(model, dict) and isinstance(model.get("id"), str):
                agent["state_model"] = model["id"]
            if runtime is not None and runtime.session_id is not None and runtime.status is not None:
                lifecycle = "trabalhando" if runtime.status == "busy" else "ocioso"
                agent["lifecycle_status"] = lifecycle
                agent["status"] = lifecycle
            return
        # Só a sessão mais nova importa aqui. `recent_jsonl_session_ids` varre
        # até 4.000 eventos por agente pra montar uma lista que este laço jogava
        # fora: era 90% da CPU do `/api/fleet`, que o cockpit chama a cada 5 s
        # (medido 27/09: ~210 ms → ~10 ms na frota inteira, mesma sessão nos 10).
        if session_id is None:
            session_id = await claude_runtime.session_from_db(db, agent["slug"])
        if not session_id:
            return
        pct, tokens, medido_em = await asyncio.to_thread(_read_cc_context, session_id)
        # O tamanho em tokens vem do arquivo mesmo quando o percentual já veio do
        # banco: o `context_pct` gravado tem caminho próprio (o POST do hook) e
        # sair antes daqui deixaria a pílula do composer vazia justo no agente
        # que está reportando.
        agent["context_tokens"] = tokens
        # Zero gravado é ausência de medida, não medida de ausência — é o valor
        # que a linha de baixo escreve quando não há número. Persistido no banco
        # por um caminho de escrita que já não existe, ele barrava a leitura do
        # arquivo pra sempre: a Tara ficou em 0% no card com a sessão em 15%, e
        # os tokens da MESMA leitura chegavam à tela logo acima.
        gravado = agent.get("context_pct")
        if gravado is not None and gravado > 0:
            return
        agent["context_pct"] = pct if pct is not None else 0.0
        agent["context_updated_at"] = medido_em

    await asyncio.gather(*(hydrate(agent) for agent in agents))


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _ms_to_s(value_ms: int | None) -> int | None:
    return value_ms // 1000 if value_ms is not None else None


def _marca_contexto_velho(agents: list[dict]) -> None:
    """A idade do número vai junto com o número — quem lê o card decide por ela.

    Duas maneiras de estar velho, as mesmas do painel: medida anterior ao início
    da sessão é de outro run, e medida parada além do limiar é de agente que
    dormiu. O número CONTINUA na tela; o que muda é o que a tela afirma sobre ele.

    Só age quando o carimbo é da mesma leitura que produziu o número — enquanto
    o card bebia do pane isso não valia, porque texto de terminal não tem hora e
    carimbá-lo com a idade do cc-status seria trocar uma afirmação errada por
    outra. Desde 10/08 as duas pontas vêm do mesmo arquivo.
    """
    agora = int(time.time())
    for agent in agents:
        medido_em = _int_or_none(agent.get("context_updated_at"))
        if agent.get("context_pct") is None or medido_em is None:
            continue
        iniciou = _int_or_none(agent.get("session_started_at"))
        agent["context_stale"] = (
            (iniciou is not None and medido_em < iniciou)
            or agora - medido_em > CONTEXT_STALE_AFTER_SECONDS
        )


# Carona só em leitura que começou há menos disto — abaixo dos 250 ms que o front
# espera depois de um evento do SSE antes de reler (`lib/usa-frota-ao-vivo.ts`).
# Ver `services/voo_unico.py` pelo porquê de não haver cache depois da leitura.
_FLEET_CARONA_MAX_S = 0.2


@router.get("", response_model=FleetSnapshot)
async def get_fleet(
    request: Request,
    sparkline_hours: int = Query(default=24, ge=1, le=168),
):
    # Por app, não por módulo: cada app (e cada teste) tem o seu banco.
    voo = getattr(request.app.state, "fleet_voo_unico", None)
    if voo is None:
        voo = VooUnico(idade_maxima_s=_FLEET_CARONA_MAX_S)
        request.app.state.fleet_voo_unico = voo
    return await voo.executa(
        sparkline_hours, lambda: _monta_snapshot(request, sparkline_hours)
    )


async def _monta_snapshot(request: Request, sparkline_hours: int) -> dict:
    db: GrupoBorgesDB = request.app.state.db
    await db.mark_stale_runs()
    tmux_inventory = await tmux_driver.list_session_inventory()
    snapshot = await db.fleet_snapshot(
        sparkline_hours=sparkline_hours,
        active_tmux_sessions=tmux_inventory.sessions,
        active_claude_process_sessions=tmux_inventory.claude_process_sessions,
    )
    snapshot["health"]["stale_threshold_seconds"] = RUN_STALE_THRESHOLD_SECONDS
    watcher = getattr(request.app.state, "watcher", None)
    if watcher is not None:
        watcher_health = watcher.health()
        snapshot["health"]["watcher_alive"] = watcher_health["alive"]
        snapshot["health"]["watcher_started_at"] = _ms_to_s(watcher_health["started_at_ms"])
        snapshot["health"]["watcher_last_progress_at"] = _ms_to_s(watcher_health["last_progress_ms"])
        snapshot["health"]["watcher_stale_after_seconds"] = watcher_health["stale_after_seconds"]
    await _hydrate_pane_excerpts(
        snapshot["agents"], tmux_inventory.sessions, getattr(request.app.state, "planos_pendentes", None)
    )
    await _hydrate_cc_context_pct(db, snapshot["agents"])
    if get_settings().local_claude_telemetry:
        for status in ("ocioso", "trabalhando", "aguardando", "offline"):
            snapshot["kpis"][status] = sum(a["status"] == status for a in snapshot["agents"])
    _marca_contexto_velho(snapshot["agents"])
    return snapshot


class OrdemDaTropaRequest(BaseModel):
    slugs: list[str] = Field(
        min_length=1,
        description="A tropa inteira, na ordem nova. Posição = índice.",
    )


class OrdemDaTropaResponse(BaseModel):
    slugs: list[str]
    source: str = "agent_state.ordem"
    written: bool = True


@router.patch("/ordem", response_model=OrdemDaTropaResponse)
async def patch_ordem_da_tropa(patch: OrdemDaTropaRequest, request: Request):
    """Recebe a lista COMPLETA, não o item que se moveu.

    Arrastar uma linha muda a posição de todas as outras; mandar só a que se
    moveu deixaria o resto sem número e o front teria de desempatar contra a
    ordem ditada. A lista inteira mantém uma fonte só.
    """
    db: GrupoBorgesDB = request.app.state.db
    slugs = patch.slugs

    if len(set(slugs)) != len(slugs):
        raise HTTPException(status_code=422, detail="slug repetido na ordem")

    conhecidos = {agente["slug"] for agente in await db.list_agents()}
    desconhecidos = [slug for slug in slugs if slug not in conhecidos]
    if desconhecidos:
        raise HTTPException(
            status_code=422, detail=f"slug fora da frota: {', '.join(desconhecidos)}"
        )

    # Lista incompleta grava posição repetida: o UPDATE só toca quem veio, e
    # quem ficou de fora mantém o número velho. Com `a=0,b=1,c=2` e um PATCH
    # `["c","a"]` sobra `c=0, a=1, b=1` — duas linhas na mesma posição, cada
    # ponta desempatando por critério diferente. Também é a defesa do agente
    # que entrou no `agents.yaml` depois de a tela ter carregado.
    faltando = sorted(conhecidos - set(slugs))
    if faltando:
        raise HTTPException(
            status_code=422,
            detail=f"a ordem tem que vir completa; faltou: {', '.join(faltando)}",
        )

    await db.set_ordem_da_tropa(slugs)
    return OrdemDaTropaResponse(slugs=slugs)
