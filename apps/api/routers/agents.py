"""
GET  /api/agents                       — lista 6 agentes da frota com state agregado
GET  /api/agents/{slug}                — detalhe + state de um agente
GET  /api/agents/{slug}/sparkline      — eventos por hora (mini-chart de atividade)
GET  /api/agents/{slug}/skills         — skills do workspace (.claude/skills/*/SKILL.md)
GET  /api/agents/{slug}/docs           — docs do workspace (lista + resolved com @include)
GET  /api/agents/{slug}/tables         — tabelas do domínio do agente (de agents.yaml)
GET  /api/agents/{slug}/commands       — comandos de barra do Claude Code (projeto, usuário e plugins)
GET  /api/agents/{slug}/pane/stream    — DS-2: SSE com excerpt do pane (poll 1 Hz, dedupe sha1)
POST /api/agents/{slug}/input          — DS-2: envia texto pro pane via paste-buffer
POST /api/agents/{slug}/voice          — DS-54: upload áudio → STT (gpt-4o-transcribe) → send-keys
POST /api/agents/{slug}/image          — DS-54: upload imagem → path absoluto → send-keys
POST /api/agents/{slug}/file           — upload imagem/vídeo/documento → path absoluto → send-keys
POST /api/agents/{slug}/model          — DS-2: troca modelo (Claude Code `/model` em runtime)
PATCH /api/agents/{slug}/motor-familia — Fase 2: persiste a família escolhida (vale no próximo boot)
POST /api/agents/{slug}/subagents/spawn — LB-9: tool MCP spawn_subsession via HTTP
GET  /api/agents/{slug}/subagents      — LB-9: snapshot de subsessões ativas (polling REST 5s)
"""
from __future__ import annotations

import asyncio
import fcntl
import hashlib
import io
import ipaddress
import json
import logging
import os
import re
import signal
import sqlite3
import stat
import subprocess
import tempfile
import time
import httpx
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, AsyncGenerator, Literal, NamedTuple, get_args

import yaml
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse
from libtmux import exc as libtmux_exc
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sse_starlette import EventSourceResponse, ServerSentEvent
from config import get_settings

from db.store import (
    LIFECYCLE_FRESH_THRESHOLD_SECONDS,
    GrupoBorgesDB,
    build_hour_series,
    hour_window,
)
from mcp_tools.spawn_subsession import (
    SkillNotFoundError,
    SpawnSubsessionInput,
    TooManySubsessionsError,
    spawn_subsession,
)
from orchestrator.jsonl_watcher import (
    mark_stalled_subagents,
    subagent_active_snapshot,
    subagent_status_events_since,
)
from orchestrator.synthetic_message import (
    detect_synthetic_kind,
    explicit_synthetic_meta,
)
from routers.fleet import pct_do_contexto
from services import (
    claude_runtime,
    codex_reader,
    desligamento_deliberado,
    lateral,
    motor_catalog,
    proxy_catalog,
    rewind,
    tmux_driver,
    workspace_reader,
)
from services.encerrar import expandir_encerrar
from services.pergunta_motor import (
    TECLA_DA_RESPOSTA,
    PerguntaMotor,
    TipoPergunta,
    destino_do_modelo,
    detecta_pergunta_motor,
    pergunta_e_do_pedido,
)
from services.feed_enxuto import enxuga_para_feed
from services.agent_mcp_config import load_config as _load_mcp_config
from services.residuo_de_troca import eh_residuo_de_troca as _eh_residuo_de_troca
from services.session_reset import session_reset_events_since
from services import mcp_recarga, operacao_conversa

router = APIRouter()
log = logging.getLogger(__name__)
voice_log = logging.getLogger("uvicorn.error")

_CLAUDE_HOME = Path.home() / ".claude"
_CLAUDE_JSON = Path.home() / ".claude.json"
_SECRET_KEY_RE = re.compile(r"token|secret|password|authorization", re.IGNORECASE)
_PLUGIN_INSTALL_PATH_KEYS = ("installPath", "install_path", "path", "dir")
_PLUGIN_ID_KEYS = ("id", "pluginId", "plugin_id")
_CLAUDE_AI_PREFIX = "claude.ai "
_PLUGIN_DISABLED_PREFIX = "plugin:"
_AGENT_PAINEL_ALLOWED_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# Claude Code também aceita `auto`: ele restaura o default do modelo ativo
# (docs: https://code.claude.com/docs/en/commands e /en/model-config).
_CLAUDE_PAINEL_ALLOWED_EFFORTS = [*_AGENT_PAINEL_ALLOWED_EFFORTS, "auto"]
_AGENT_PAINEL_ALLOWED_MODELS = ["fable", "opus", "sonnet", "haiku"]
# Domínio do que a statusline REPORTA, que não é o domínio do que a UI oferece.
# A doc lista `effort.level` como low/medium/high/xhigh/max e trata `auto` só
# como argumento ("reset to the model default") — a palavra nunca chega no JSON,
# como `_claude_effort_convergiu` já descrevia. Validar leitura pela lista do seletor
# aceitaria um `auto` que não existe. São listas separadas de propósito.
_STATUSLINE_REPORTED_EFFORTS = ["low", "medium", "high", "xhigh", "max"]
_AGENT_PAINEL_QUOTA_STALE_AFTER_SECONDS = 20
# A cota da assinatura ChatGPT é mais generosa porque não é medida aqui: quem a
# lê é o cron do `scripts/codex-cota`, de 3 em 3 minutos. Com os 20s do CC a
# Tara apareceria "stale" entre uma passada e a seguinte, trabalhando.
_CODEX_PAINEL_QUOTA_STALE_AFTER_SECONDS = 300
# OpenCode Go: o plano tem teto em dólar por janela ($12/5h, $30/semana,
# $60/mês) e o endpoint devolve os três já em percentual. É a única fonte —
# o motor não é Anthropic, então o `cc-status` do Canário nunca traz
# `rate_limits` (medido 20/08: campo ausente na sessão deepseek).
_OPENCODE_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
_OPENCODE_USAGE_CACHE_TTL_SECONDS = 60
_OPENCODE_USAGE_FAILURE_TTL_SECONDS = 30
# Contexto: cc-status só atualiza em turno; idade > 5min = agente dormindo
# (mesmo limiar do OFFLINE da frota) -> UI marca "dados antigos".
_AGENT_PAINEL_CONTEXTO_STALE_AFTER_SECONDS = 300
_AGENT_PAINEL_SETTINGS_PATH = "settings.json"
_CC_STATUS_PREFIX = "cc-status-"
AgentPainelEffortValue = Literal["low", "medium", "high", "xhigh", "max", "auto"]
AgentPainelPermissionMode = Literal["ask", "bypassPermissions", "plan", "acceptEdits"]
# Fase 2 (troca de motor): as famílias da matriz cheia. `None` não é uma
# família — é "herda o agents.yaml" (no yaml, Anthropic é a ausência do campo).
AgentMotorFamiliaValue = Literal["anthropic", "opencode", "codex-proxy"]


class AgentPainelTokens(BaseModel):
    input: int = 0
    output: int = 0
    cache_creation: int = 0
    cache_read: int = 0
    total: int = 0


class AgentPainelContexto(BaseModel):
    model: str | None = None
    model_family: str | None = None
    context_window: int | None = None
    tokens: AgentPainelTokens
    pct: float | None = None
    source: str
    updated_at: int | None = None
    available: bool
    stale: bool = False
    #: Leitura de uma sessão ANTERIOR — a viva não escreveu statusline. Separado
    #: de `stale`, que é leitura da PRÓPRIA sessão, só velha: agente ocioso não
    #: reescreve o arquivo, e o que está nele segue sendo o último turno dele.
    de_outra_sessao: bool = False
    #: O nome que o Rica deu com `/rename`. Ausente até alguém nomear a sessão —
    #: o nome de exibição padrão (`my-app-3f`) não preenche o campo.
    session_name: str | None = None
    #: `None` = a statusline daquele agente ainda não reporta o campo. Distinguir
    #: de `False` importa: `False` é "não cruzou", `None` é "não sei".
    exceeds_200k: bool | None = None


class AgentPainelEffort(BaseModel):
    value: str | None = None
    allowed: list[str] = Field(default_factory=lambda: list(_AGENT_PAINEL_ALLOWED_EFFORTS))
    source: str
    session_may_diverge: bool = True
    # O que o painel pediu, preenchido só quando `value` veio de fonte viva. A UI
    # compara os dois: iguais não dizem nada, diferentes significam que a troca
    # não pegou, e `requested=None` com `value` lido significa que ninguém
    # escolheu — é o default do motor, não uma decisão de alguém.
    requested: str | None = None


class AgentPainelModel(BaseModel):
    labels: dict[str, str] = Field(default_factory=dict)
    context_length: int | None = None
    value: str | None = None
    allowed: list[str] = Field(default_factory=lambda: list(_AGENT_PAINEL_ALLOWED_MODELS))
    source: str
    session_may_diverge: bool = True
    runtime_switch: bool = True


class AgentPainelPermission(BaseModel):
    mode: AgentPainelPermissionMode
    source: str
    session_may_diverge: bool = True


class AgentPainelQuotaWindow(BaseModel):
    used_percentage: float | None = None
    resets_at: int | None = None
    remaining_seconds: int | None = None


class AgentPainelConta(BaseModel):
    email: str | None = None
    display_name: str | None = None


class AgentPainelQuotas(BaseModel):
    status: Literal["available", "missing", "stale", "unknown"]
    source: str | None = None
    session_id: str | None = None
    updated_at: int | None = None
    stale_after_seconds: int = _AGENT_PAINEL_QUOTA_STALE_AFTER_SECONDS
    five_hour: AgentPainelQuotaWindow | None = None
    seven_day: AgentPainelQuotaWindow | None = None
    #: Terceira janela, só de quem tem plano com teto mensal (OpenCode Go).
    #: `None` significa "esta família não tem janela mensal" e o painel não
    #: desenha a linha — diferente de janela presente sem leitura, que vira
    #: "sem leitura". Anthropic nunca preenche.
    monthly: AgentPainelQuotaWindow | None = None
    #: Quem paga esta cota. Mora junto da cota porque é a mesma pergunta.
    #: Só no Claude: OpenCode tem login próprio, fora do `.claude.json`.
    conta: AgentPainelConta | None = None


class AgentPainelSubagentEntry(BaseModel):
    id: str | None = None
    name: str | None = None
    state: str | None = None
    sessionId: str | None = None
    cwd: str | None = None
    model: str | None = None
    context_pct: float | None = None
    context_tokens: int | None = None
    context_window_size: int | None = None
    started_at: int | None = None
    sender: str | None = None


class AgentPainelSubagents(BaseModel):
    count: int
    active_count: int
    items: list[AgentPainelSubagentEntry]


class AgentPainelCanalEntrega(BaseModel):
    estado: Literal["entregando", "bloqueado", "sem_dados"]
    entregando: bool | None
    outcome: Literal["delivered", "refused", "uncertain"] | None
    safe_to_resend: bool
    motivo: str | None = None
    mensagem: str
    recusas_consecutivas: int
    bloqueado_desde: int | None = None
    bloqueado_ha_segundos: int
    ultima_tentativa_em: int | None = None
    acao_recomendada: str


class AgentPainelVida(BaseModel):
    """Se o agente está de pé — as DUAS metades, porque elas divergem.

    O `TmuxSessionInventory` já separava as duas desde sempre; o painel é que
    não expunha, e o front só tinha `offline` pra tudo. A diferença é o que
    decide qual botão o Rica vê:

    - `sessao=False` — DESLIGADO. Não há o que destravar nem o que retomar.
    - `sessao=True, processo=False` — CASCA MORTA: a sessão tmux está de pé com
      o pane em bash cru (foi o core dump que matou lucas, barsi e felipe em
      09/08). Aqui Destravar e Resume devolvem `attempted:false` em silêncio —
      o Rica clicava e não acontecia nada, sem erro na tela. Ligar é a saída.
    - `sessao=True, processo=True` — VIVO.
    """

    sessao: bool
    processo: bool


class AgentPainelMotor(BaseModel):
    """Família de motor do agente, como o painel a enxerga (Fase 2).

    - `familia`: a efetiva — o `agent_state.motor_familia` escolhido no card
      quando existe, senão o `agents.model_family` do yaml. Normalizada pras
      quatro (o yaml representa o padrão Anthropic como ausência de campo, e o
      painel devolve "anthropic" no lugar do `None`).
    - `override`: só a escolha persistida no card. `None` = ninguém escolheu;
      o agente herda o yaml e o painel roda no `model_family` de lá.
    - `source`: de onde veio a família, pra UI avisar quando o override vale
      só no próximo boot (Desligar + Ligar).
    """

    familia: str
    override: str | None = None
    source: str
    session_may_diverge: bool = True
    ultimo_por_familia: dict[str, str] = Field(default_factory=dict)


class AgentPainelResponse(BaseModel):
    slug: str
    generated_at: int
    vida: AgentPainelVida
    contexto: AgentPainelContexto
    motor: AgentPainelMotor
    catalogo: dict[str, tuple[proxy_catalog.Modelo, ...]]
    model: AgentPainelModel | None = None
    effort: AgentPainelEffort
    permission: AgentPainelPermission
    quotas: AgentPainelQuotas
    subagents: AgentPainelSubagents
    canal_entrega: AgentPainelCanalEntrega
    # false = o botão Relançar não entra na gaveta. Default `True` porque é o
    # que o painel fazia antes deste campo existir — payload sem ele não muda
    # a tela de ninguém.
    relaunch_suportado: bool = True


class AgentPainelEffortPatchRequest(BaseModel):
    effort: AgentPainelEffortValue
    # Mesmo contrato do `POST /model`: ocupado sem `force` é 409 e nada vai ao tmux.
    force: bool = False


class PerguntaMotorOut(BaseModel):
    """A pergunta "trocar mesmo?" do Claude Code aberta na tela do agente.

    `destino` vem como o CC escreve: "Haiku 4.5" no modelo, "medium" no esforço.
    """

    tipo: Literal["modelo", "esforco"]
    destino: str
    opcao_em_foco: Literal["sim", "nao"] | None = None


class ConfirmacaoMotorRequest(BaseModel):
    resposta: Literal["sim", "nao"]
    # A pergunta que o Rica VIU — os mesmos `tipo` e `destino` que a fleet
    # publicou. Se a tela agora pergunta outra coisa, a resposta não vale.
    tipo: Literal["modelo", "esforco"]
    destino: str = Field(min_length=1, max_length=128)


class ConfirmacaoMotorResponse(BaseModel):
    #: A pergunta que estava na tela e foi respondida.
    pergunta: PerguntaMotorOut
    resposta: Literal["sim", "nao"]
    #: A tecla saiu E a pergunta sumiu da tela depois dela.
    respondida: bool
    #: Só no `sim`: a statusline já mostra o destino (modelo) ou o nível (esforço).
    confirmed: bool = False


class AgentPainelPermissionPatchRequest(BaseModel):
    mode: AgentPainelPermissionMode


class AgentPainelEffortPatchResponse(BaseModel):
    slug: str
    effort: str
    source: str
    session_may_diverge: bool = True
    written: bool = True
    # Presentes apenas no caminho Claude Code; opcionais preservam o contrato
    # enxuto do caminho persist-only da Tara.
    tmux_delivered: bool | None = None
    confirmed: bool | None = None
    runtime_switch: bool | None = None
    # True = o nível pedido já era o da sessão: nada foi mandado ao tmux.
    ja_estava: bool | None = None
    # O cockpit respondeu "sim" sozinho à pergunta "trocar mesmo?" do CC.
    pergunta_respondida: bool | None = None
    # A pergunta ficou aberta na tela (destino diferente do pedido, ou a tecla
    # não a fechou). A barra do chat responde por `POST /confirmacao-motor`.
    pergunta_aberta: PerguntaMotorOut | None = None


class AgentPainelPermissionPatchResponse(BaseModel):
    slug: str
    mode: AgentPainelPermissionMode
    source: str
    session_may_diverge: bool = True
    written: bool = True


class AgentPainelMotorPatchRequest(BaseModel):
    """Escolha de família no card (Fase 2).

    `familia: null` limpa o override — o agente volta a herdar o `agents.yaml`.
    Só as famílias da matriz cheia passam: `anthropic | opencode |
    codex-proxy`. Nenhuma preferência de motor mora no código; quem escolhe é o
    Rica, na hora, com a cota na frente.
    """

    familia: AgentMotorFamiliaValue | None = None


class AgentPainelMotorPatchResponse(BaseModel):
    slug: str
    #: O override gravado em `agent_state.motor_familia` (`None` = herda o yaml).
    override: str | None = None
    source: str
    #: Persist-only por desenho: sessão viva não troca de motor (medido —
    #: thinking blocks não sobrevivem à troca de família). Quem aplica é o boot.
    session_may_diverge: bool = True
    runtime_switch: bool = False
    written: bool = True


@router.get("")
async def list_agents(request: Request):
    db: GrupoBorgesDB = request.app.state.db
    return await db.list_agents()


@router.get("/{slug}")
async def get_agent(slug: str, request: Request):
    db: GrupoBorgesDB = request.app.state.db
    agent = await db.get_agent(slug)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")
    return agent


@router.get("/{slug}/sparkline")
async def get_agent_sparkline(
    slug: str,
    request: Request,
    hours: int = Query(default=24, ge=1, le=168),
) -> list[dict[str, Any]]:
    """Série horária de `task_events` do agente.

    Retorna `hours` buckets cobrindo `[hora_corrente_UTC - (hours-1), hora_corrente_UTC]`,
    inclusive — ou seja, a hora atual + (hours-1) anteriores. Horas sem evento entram
    com `count=0` pra UI consumir série contínua sem gap-fill no cliente.
    """
    db: GrupoBorgesDB = request.app.state.db
    if await db.get_agent(slug) is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")

    start_dt, _ = hour_window(hours)
    since_unix = int(start_dt.timestamp())
    counts = await db.event_counts_per_hour(slug, since_unix=since_unix)
    tokens = await db.event_tokens_per_hour(slug, since_unix=since_unix)
    return build_hour_series(counts, start_dt, hours, token_sums=tokens)


@router.get("/{slug}/pulso")
async def get_agent_pulso(
    slug: str,
    request: Request,
    minutos: int = Query(default=30, ge=5, le=120),
) -> dict[str, Any]:
    """Atividade por minuto do agente — a faixa do topo da gaveta.

    `baldes` vai do minuto mais velho pro mais novo. `ultimo_evento` é o que
    distingue "parado há 40 min" de "nunca rodou": a faixa sozinha só enxerga
    a própria janela.
    """
    db: GrupoBorgesDB = request.app.state.db
    if await db.get_agent(slug) is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")

    agora = int(time.time())
    baldes, ultimo = await db.event_pulse(slug, now_unix=agora, minutes=minutos)
    return {"agora": agora, "ultimo_evento": ultimo, "baldes": baldes}


@router.get("/{slug}/compact")
async def get_agent_compact(slug: str, request: Request) -> dict[str, Any]:
    """O agente está compactando agora? Lido do pane, não do relógio da tela.

    Rota própria e leve (um `capture-pane` curto): a barra do `/compact` a
    consulta a cada poucos segundos enquanto espera, e o `/painel` inteiro
    custaria cota, contexto e subagentes a cada leitura. `em_andamento` é
    `null` quando o pane não pôde ser lido — quem consulta não conclui nada
    disso.
    """
    agent = await _get_agent_or_404(request, slug)
    excerpt = await tmux_driver.capture_pane_excerpt(
        agent["tmux_session"], line_limit=30, max_chars=3000
    )
    return {
        "em_andamento": tmux_driver.parse_compactando_from_pane(excerpt),
        "na_fila": tmux_driver.parse_fila_from_pane(excerpt),
    }


# ----- Fase 3: skills / docs / tables (alimenta o AgentModal) ---------------

@router.get("/{slug}/skills")
async def list_agent_skills(slug: str, request: Request) -> dict[str, Any]:
    """Skills disponíveis no workspace (parse de `.claude/skills/*/SKILL.md`).

    Detecta symlinks pra skills compartilhadas (`ze-shared/.claude/skills/`).
    """
    agent = await _get_agent_or_404(request, slug)
    skills = await asyncio.to_thread(workspace_reader.read_skills_cached, agent["workspace_path"])
    return {"slug": slug, "skills": skills, "count": len(skills)}


@router.get("/{slug}/docs")
async def list_agent_docs(
    slug: str,
    request: Request,
    filename: str | None = Query(default=None, description="Quando preenchido, devolve o conteúdo do doc"),
    resolve: bool = Query(default=False, description="Se true, expande @include inline (default: false — conteúdo cru)"),
) -> dict[str, Any]:
    """Docs do workspace (CLAUDE/SOUL/IDENTITY/AGENTS/TOOLS/OPS).

    Sem `filename`: lista os docs existentes (metadados leves).
    Com `filename`: devolve `content_md` cru (default) ou com `@include`
    expandido inline quando `resolve=true` (cap profundidade 5, cap 256KB).
    """
    agent = await _get_agent_or_404(request, slug)
    if filename:
        resolved = await asyncio.to_thread(
            workspace_reader.read_doc_resolved,
            agent["workspace_path"],
            filename,
            resolve=resolve,
        )
        if resolved is None:
            raise HTTPException(status_code=404, detail=f"Doc {filename} não encontrado em {slug}")
        return {"slug": slug, **resolved}

    docs = await asyncio.to_thread(workspace_reader.read_docs_cached, agent["workspace_path"])
    return {"slug": slug, "docs": docs, "count": len(docs)}


@router.get("/{slug}/tables")
async def list_agent_tables(slug: str, request: Request) -> dict[str, Any]:
    """Tabelas do domínio do agente — fonte de verdade: `agents.yaml`.

    Cada item: `{ name, db, description }`. Lista vazia é resposta válida
    (agente sem domínio de dados próprio).
    """
    await _get_agent_or_404(request, slug)
    config = request.app.state.agents_config
    tables: list[dict[str, Any]] = []
    for entry in config.get("agents", []):
        if entry.get("slug") == slug:
            tables = list(entry.get("domain_tables") or [])
            break
    return {"slug": slug, "tables": tables, "count": len(tables)}


async def _get_agent_or_404(request: Request, slug: str) -> dict[str, Any]:
    db: GrupoBorgesDB = request.app.state.db
    agent = await db.get_agent(slug)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")
    return agent


def _fora_da_recarga(slug: str) -> None:
    """Com os comandos da recarga de MCP saindo, nada mais escreve na sessão nem
    a derruba: o segundo comando some (medido), e o nosso some junto."""
    if slug in operacao_conversa.recarregando_mcp:
        raise HTTPException(status_code=409, detail=operacao_conversa.AVISO_RECARGA_MCP)


#: Para as rotas que escrevem na sessão. O `/interromper` fica livre de fora.
_FORA_DA_RECARGA = [Depends(_fora_da_recarga)]


def _esta_ocupado(agent: dict[str, Any]) -> bool:
    """O agente está no meio de um turno AGORA — com a mesma régua da tela.

    `lifecycle_status` sozinho não responde isso: ele só sai de `trabalhando`
    por `end_turn`, `result` ou `turn_duration` (ver `derive_lifecycle_from_event`),
    e turno interrompido não gera nenhum dos três. O campo fica preso para
    sempre, e quem lê cru passa a recusar operação em agente parado.

    Aconteceu com a Tara em 09/09: turno morto às 22:34 sem `end_turn`, e onze
    minutos depois a operação única foi recusada TRÊS vezes seguidas com o
    agente ocioso no prompt vazio. O card ao lado mostrava "ocioso" o tempo
    todo, porque `derive_agent_status` sempre descartou lifecycle mais velho que
    `LIFECYCLE_FRESH_THRESHOLD_SECONDS`. A divergência não era de opinião: era a
    mesma coluna lida por duas réguas, e só uma delas tinha prazo de validade.
    """
    if agent.get("lifecycle_status") != "trabalhando":
        return False
    carimbo = agent.get("lifecycle_updated_at")
    if not isinstance(carimbo, int):
        # Sem carimbo não há como saber se é fresco. Vale a leitura literal:
        # proteger o turno em voo é o motivo de a guarda existir.
        return True
    return int(time.time()) - carimbo <= LIFECYCLE_FRESH_THRESHOLD_SECONDS


# ----- Troca segura de modelo/esforço (27/09) ------------------------------
# O CC 2.1.283 pergunta "Switch model?" / "Change effort level?" sempre que a
# conversa tem cache no valor atual — com o agente ocioso também (medido em
# 27/09, ver `services/pergunta_motor.py`). O Enter cego que vinha depois do
# comando só funcionava porque o foco nasce no "Yes"; com o agente no meio do
# turno o Rica ficava preso num modal que nenhuma tecla do cockpit alcançava.
# Agora: ocupado não recebe nada (409 `agent_busy_wait`, o front espera e
# reenvia); ocioso recebe o comando, e o cockpit só responde "sim" depois de
# VER na tela a pergunta com o destino que ele mesmo pediu.

_TROCA_LEITURA_INTERVALO_S = 0.25
_TROCA_LEITURAS = 10
_RESPOSTA_LEITURAS = 6


class _DesfechoTroca(NamedTuple):
    confirmed: bool
    respondida: bool
    #: A pergunta que ficou aberta no fim — None quando a tela está limpa.
    pergunta: PerguntaMotor | None


def _pergunta_out(pergunta: PerguntaMotor | None) -> PerguntaMotorOut | None:
    return PerguntaMotorOut(**pergunta.como_dict()) if pergunta is not None else None


async def _le_pergunta_motor(session: str) -> tuple[str | None, PerguntaMotor | None]:
    excerpt = await tmux_driver.capture_pane_excerpt(session)
    return excerpt, detecta_pergunta_motor(excerpt)


def _recusa_pergunta_de_outro_destino(pergunta: PerguntaMotor) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={"code": "pergunta_motor_aberta", "pergunta": pergunta.como_dict()},
    )


async def _conduz_troca(
    session: str,
    tipo: TipoPergunta,
    alvo: str,
    convergiu: Any,
    *,
    ja_respondida: bool = False,
) -> _DesfechoTroca:
    """Depois do comando entregue: lê a tela até a troca convergir.

    Pergunta com o destino pedido → `1` (uma vez só; o dígito escolhe o "Yes"
    sem depender do foco e sem Enter). Pergunta com OUTRO destino → para e
    devolve, sem tocar em nada. Sem pergunta na tela → `convergiu(excerpt)`
    decide pela statusline. Nunca lê a statusline com modal aberto: o
    "Switching to Haiku 4.5" do corpo casaria com o regex do modelo e daria
    confirmação falsa.
    """
    respondida = ja_respondida
    pergunta: PerguntaMotor | None = None
    for _ in range(_TROCA_LEITURAS):
        await asyncio.sleep(_TROCA_LEITURA_INTERVALO_S)
        excerpt, pergunta = await _le_pergunta_motor(session)
        if pergunta is None:
            if await convergiu(excerpt):
                return _DesfechoTroca(True, respondida, None)
            continue
        if not pergunta_e_do_pedido(pergunta, tipo, alvo):
            return _DesfechoTroca(False, respondida, pergunta)
        if not respondida:
            respondida = await tmux_driver.send_named_key(session, TECLA_DA_RESPOSTA["sim"])
    return _DesfechoTroca(False, respondida, pergunta)


async def _manda_comando_de_motor(session: str, comando: str) -> tmux_driver.DeliveryResult | None:
    """Manda `/model X` ou `/effort X`. None = recusado, nada foi escrito.

    `uncertain` conta como chegou, e não é otimismo: medido em 27/09, quando a
    pergunta abre ela TOMA o lugar da caixa de entrada e esconde a linha do
    comando no transcrito — as duas provas que o `send_message` procura. O
    envio que abre o modal volta sempre `uncertain`. Quem decide depois é
    `_conduz_troca`, que só age sobre o que VÊ na tela. `refused` prova que
    nada foi escrito, e aí não há o que conduzir.
    """
    resultado = await _send_tmux_result_or_409(session, comando)
    return None if resultado.outcome == "refused" else resultado


def _entregue(
    envio: tmux_driver.DeliveryResult | None, ja_respondida: bool, desfecho: _DesfechoTroca
) -> bool:
    return ja_respondida or (envio is not None and envio.delivered) or _chegou(desfecho)


def _chegou(desfecho: _DesfechoTroca) -> bool:
    """A tela provou que o comando chegou: convergiu, ou a pergunta apareceu."""
    return desfecho.confirmed or desfecho.respondida or desfecho.pergunta is not None


class AgentCommandResponse(BaseModel):
    """Um comando de barra disponível para o agente no Claude Code."""

    comando: str
    descricao: str | None = None
    origem: Literal["native", "project", "user", "plugin"]
    cockpit: bool = False


_NATIVE_SLASH_COMMANDS: tuple[tuple[str, str], ...] = ()


def _frontmatter_de_comando(path: Path) -> dict:
    """Lê o frontmatter YAML de um comando Markdown.

    A lista abre no gesto de digitar `/`, portanto faz uma leitura pequena e
    tolera arquivo incompleto ou YAML inválido em vez de deixar um comando ruim
    esconder os demais.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as command_file:
            head = command_file.read(4096)
    except OSError:
        return {}

    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    frontmatter: list[str] = []
    for line in lines[1:]:
        if line.strip() == "---":
            break
        frontmatter.append(line)
    else:
        return {}

    try:
        metadata = yaml.safe_load("\n".join(frontmatter))
    except yaml.YAMLError:
        return {}
    return metadata if isinstance(metadata, dict) else {}


def _descricao_de_comando(metadata: dict) -> str | None:
    descricao = metadata.get("description")
    return descricao.strip() if isinstance(descricao, str) and descricao.strip() else None


def _arquivos_de_comando(root: Path, pattern: str) -> list[Path]:
    """Encontra Markdown sem deixar permissão ruim interromper a lista."""
    try:
        if not root.is_dir():
            return []
        return sorted((path for path in root.glob(pattern) if path.is_file()), key=lambda path: str(path))
    except OSError:
        return []


def _comandos_de_arquivos(paths: list[Path], origem: Literal["project", "user", "plugin"]):
    comandos = []
    for path in paths:
        metadata = _frontmatter_de_comando(path)
        comandos.append(
            {
                "comando": f"/{path.stem}",
                "descricao": _descricao_de_comando(metadata),
                "origem": origem,
                # `cockpit: true` no frontmatter põe o comando no menu da barra do card.
                "cockpit": metadata.get("cockpit") is True,
            }
        )
    return comandos


def _comandos_de_plugins_instalados(workspace: Path) -> list[dict[str, str | None]]:
    """Comandos de plugin restritos ao que está INSTALADO e HABILITADO.

    Espelha o filtro que `list_agent_mcp` já aplica pro mesmo recurso (plugin)
    — sem isso a bolha varria `~/.claude/plugins` inteiro e misturava clone de
    marketplace nunca instalado com cache duplicado do mesmo plugin em vários
    escopos, listando comando repetido 2-3x e comando de plugin inexistente.
    """
    settings = _read_json_file(_CLAUDE_HOME / "settings.json", {})
    enabled_plugins = settings.get("enabledPlugins") if isinstance(settings, dict) else {}
    if not isinstance(enabled_plugins, dict):
        enabled_plugins = {}
    local_settings = _read_json_file(workspace / ".claude" / "settings.local.json", {})
    local_ep = local_settings.get("enabledPlugins") if isinstance(local_settings, dict) else {}
    if isinstance(local_ep, dict):
        enabled_plugins = {**enabled_plugins, **local_ep}

    installed = _read_json_file(_CLAUDE_HOME / "plugins" / "installed_plugins.json", {})
    comandos: list[dict[str, str | None]] = []
    for plugin_id, install_path, _metadata in _iter_installed_plugins(installed):
        if enabled_plugins.get(plugin_id, True) is False:
            continue
        if install_path is None:
            continue
        comandos.extend(
            _comandos_de_arquivos(
                _arquivos_de_comando(install_path / "commands", "*.md"),
                "plugin",
            )
        )
    return comandos


def _listar_comandos_do_agente(workspace_path: str) -> list[dict[str, str | None]]:
    """Lista comandos próprios, do usuário e de plugins."""
    comandos: list[dict[str, str | None]] = [
        {"comando": comando, "descricao": descricao, "origem": "native"}
        for comando, descricao in _NATIVE_SLASH_COMMANDS
    ]
    workspace = Path(workspace_path) if workspace_path else None
    if workspace:
        comandos.extend(
            _comandos_de_arquivos(
                _arquivos_de_comando(workspace / ".claude" / "commands", "*.md"),
                "project",
            )
        )
    comandos.extend(
        _comandos_de_arquivos(
            _arquivos_de_comando(_CLAUDE_HOME / "commands", "*.md"),
            "user",
        )
    )
    if workspace:
        comandos.extend(_comandos_de_plugins_instalados(workspace))
    return comandos


@router.get("/{slug}/commands", response_model=list[AgentCommandResponse])
async def list_agent_commands(slug: str, request: Request) -> list[dict[str, str | None]]:
    """Comandos de barra que o composer pode sugerir para este workspace."""
    agent = await _get_agent_or_404(request, slug)
    return await asyncio.to_thread(_listar_comandos_do_agente, agent["workspace_path"])


class _InputOrigin(NamedTuple):
    meta: dict[str, Any]


async def _send_tmux_result_or_409(
    session_name: str,
    text: str,
    *,
    limpar_campo: bool = False,
    input_origin: _InputOrigin | None = None,
    db: GrupoBorgesDB | None = None,
    agent_slug: str | None = None,
) -> tmux_driver.DeliveryResult:
    origin_id: str | None = None
    if input_origin is not None:
        if db is None or agent_slug is None:
            raise RuntimeError("input_origin requer db e agent_slug")
        origin_id = await db.create_message_origin(
            agent_slug=agent_slug,
            executor_kind="tmux",
            expected_text=tmux_driver.sanitize_message_text(text),
            meta=input_origin.meta,
        )
    try:
        result = await tmux_driver.send_message(
            session_name, text, **({"limpar_campo": True} if limpar_campo else {}),
        )
    except tmux_driver.TmuxSessionBusyError as exc:
        if origin_id is not None:
            await db.discard_message_origin(origin_id)
        raise HTTPException(status_code=409, detail="agent_tmux_busy") from exc
    if getattr(result, "outcome", None) == "refused" and origin_id is not None:
        await db.discard_message_origin(origin_id)
    return result


async def _send_tmux_or_409(
    session_name: str,
    text: str,
    *,
    input_origin: _InputOrigin | None = None,
    db: GrupoBorgesDB | None = None,
    agent_slug: str | None = None,
) -> bool:
    result = await _send_tmux_result_or_409(
        session_name,
        text,
        input_origin=input_origin,
        db=db,
        agent_slug=agent_slug,
    )
    return result.delivered


async def _build_painel_vida(agent: dict[str, Any]) -> AgentPainelVida:
    """Lê o inventário do tmux e separa sessão de processo.

    Falha de observação NÃO vira "desligado": o `list_session_inventory`
    propaga erro de propósito para não marcar a frota inteira como offline por
    um `list-panes` que não rodou, e aqui um falso desligado trocaria os botões
    do Rica pelo Ligar bem no meio de um agente vivo. Sem leitura confiável, a
    resposta é a que preserva os controles.
    """
    try:
        inventario = await tmux_driver.list_session_inventory(agent["tmux_session"])
    except libtmux_exc.LibTmuxException:
        log.warning("painel: inventário tmux indisponível para %s", agent.get("slug"))
        return AgentPainelVida(sessao=True, processo=True)

    sessao = agent["tmux_session"]
    return AgentPainelVida(
        sessao=sessao in inventario.sessions,
        processo=sessao in inventario.claude_process_sessions,
    )


@router.get(
    "/{slug}/painel",
    response_model=AgentPainelResponse,
)
async def get_agent_painel(slug: str, request: Request) -> AgentPainelResponse:
    db: GrupoBorgesDB = request.app.state.db
    agent = await _get_agent_or_404(request, slug)
    vida = await _build_painel_vida(agent)
    cc_status = await _load_cc_status(db, slug)
    # Fase 2 (troca de motor): o painel segue a família ESCOLHIDA no card quando
    # existe — o override manda no próximo boot, e a régua é a cota dessa família
    # na tela. Até o restart a sessão viva pode divergir (session_may_diverge);
    # o contexto, que vem da statusline, continua mostrando o motor que roda.
    agent["model_family"] = _effective_model_family(agent)
    motor = _painel_motor(agent, cc_status)
    is_opencode = agent.get("model_family") == "opencode"
    opencode_usage = None
    if is_opencode:
        opencode_api_key = getattr(request.app.state, "settings", None)
        opencode_api_key = getattr(opencode_api_key, "opencode_api_key", None)
        if opencode_api_key:
            opencode_usage = await _get_opencode_usage(opencode_api_key)
    # OpenCode entra mesmo com leitura vazia: cair no leitor do Claude
    # devolveria a conta da máquina e duas janelas em branco, atribuindo ao
    # Canário uma cota que não é a dele.
    # Mesma razão pro codex-proxy (Tara): a assinatura é do ChatGPT, e o leitor
    # do Claude mostraria a cota da máquina no lugar dela. O snapshot vem do
    # `scripts/codex-cota`.
    if agent.get("model_family") == "codex-proxy":
        quotas_task = asyncio.to_thread(_build_codex_painel_quotas, agent)
    elif is_opencode:
        quotas_task = asyncio.to_thread(_build_opencode_painel_quotas, opencode_usage)
    else:
        quotas_task = asyncio.to_thread(_build_painel_quotas, cc_status)
    contexto, effort, permission, quotas, subagents, catalogo, ultimos_modelos = await asyncio.gather(
        asyncio.to_thread(_build_painel_contexto, agent, cc_status),
        # Tara: o pedido mora em agent_state (vira env var no próximo boot),
        # mas o nível em vigor é o que a statusline da sessão reporta — o
        # settings.json global mostraria o effort dos agentes Anthropic.
        asyncio.to_thread(
            _build_painel_effort_por_env_de_boot,
            agent,
            cc_status,
            campo="codex_reasoning_effort",
            allowed=_CLAUDE_PAINEL_ALLOWED_EFFORTS,
        )
        if agent.get("model_family") == "codex-proxy"
        else asyncio.to_thread(_build_claude_painel_effort, agent, cc_status),
        asyncio.to_thread(_read_agent_permission),
        quotas_task,
        asyncio.to_thread(_build_agent_subagents, agent.get("workspace_path")),
        asyncio.to_thread(lambda: {f: motor_catalog.catalogo(f) for f in motor_catalog.FAMILIAS}),
        db.ultimos_modelos_por_familia(slug),
    )
    if model_default := agent.get("model_default"):
        resolvido = motor_catalog.resolver_relato(model_default)
        if any(m.modelo_resolvido == resolvido for m in catalogo["anthropic"]):
            ultimos_modelos.setdefault("anthropic", model_default)
    motor.ultimo_por_familia = ultimos_modelos
    return AgentPainelResponse(
        slug=slug,
        generated_at=int(time.time()),
        vida=vida,
        contexto=contexto,
        motor=motor,
        catalogo=catalogo,
        model=await asyncio.to_thread(_build_painel_model, agent, contexto),
        effort=effort,
        permission=permission,
        quotas=quotas,
        subagents=subagents,
        canal_entrega=tmux_driver.get_delivery_channel_state(agent["tmux_session"]),
        relaunch_suportado=_relanca_com_resume(agent),
    )


@router.patch(
    "/{slug}/effort", dependencies=_FORA_DA_RECARGA,
    response_model=AgentPainelEffortPatchResponse,
    response_model_exclude_none=True,
)
async def patch_agent_effort(
    slug: str,
    patch: AgentPainelEffortPatchRequest,
    request: Request,
) -> AgentPainelEffortPatchResponse:
    agent = await _get_agent_or_404(request, slug)
    agent["model_family"] = _effective_model_family(agent)
    if patch.effort not in _CLAUDE_PAINEL_ALLOWED_EFFORTS:
        raise HTTPException(status_code=422, detail="claude_effort_not_allowed")

    db: GrupoBorgesDB = request.app.state.db
    if agent.get("model_family") == "codex-proxy":
        # Persist-only, como o `/model` dela — escolha do Rica em 07/09
        # ("mantenha o máximo no boot"). O `subir-frota.sh` lê este campo do
        # `GET /api/agents/{slug}` e é dele que sai o `CLAUDE_CODE_EFFORT_LEVEL`.
        # Mandar o slash junto não seria só redundante, seria mentira: com a env
        # exportada o CC recusa a troca, e o `confirmed: false` resultante fazia
        # o painel pollar 60s por uma convergência que nunca vinha.
        await db.update_agent_runtime_state(slug, codex_reasoning_effort=patch.effort)
        return AgentPainelEffortPatchResponse(
            slug=slug,
            effort=patch.effort,
            source="agent_state.codex_reasoning_effort",
            session_may_diverge=True,
            written=True,
        )

    session = agent["tmux_session"]
    before = await _load_cc_status(db, slug)

    def resposta(
        *,
        delivered: bool,
        confirmed: bool,
        status: _CCStatus | None,
        ja_estava: bool = False,
        respondida: bool = False,
        pergunta: PerguntaMotor | None = None,
    ) -> AgentPainelEffortPatchResponse:
        fonte = status if status is not None and status.path is not None else before
        return AgentPainelEffortPatchResponse(
            slug=slug,
            effort=patch.effort,
            source=str(fonte.path) if fonte.path is not None else "claude_code.runtime",
            session_may_diverge=not confirmed,
            written=True,
            tmux_delivered=delivered,
            confirmed=confirmed,
            runtime_switch=True,
            ja_estava=ja_estava,
            pergunta_respondida=respondida,
            pergunta_aberta=_pergunta_out(pergunta),
        )

    # Pergunta já aberta na tela: se é a deste pedido, responder É a troca; se é
    # de outro destino, quem decide é o Rica pela barra do chat, não este clique.
    _, aberta = await _le_pergunta_motor(session)
    ja_respondida = False
    if aberta is not None:
        if not pergunta_e_do_pedido(aberta, "esforco", patch.effort):
            raise _recusa_pergunta_de_outro_destino(aberta)
        ja_respondida = await tmux_driver.send_named_key(session, TECLA_DA_RESPOSTA["sim"])
    elif patch.effort != "auto" and _nivel_da_sessao_viva(before) == patch.effort:
        # O nível pedido já é o da sessão: nada a mandar. `auto` fica fora — a
        # statusline reporta o nível efetivo, nunca a palavra `auto`.
        await db.update_agent_runtime_state(slug, motor_esforco=patch.effort)
        return resposta(delivered=False, confirmed=True, status=before, ja_estava=True)
    elif _esta_ocupado(agent) and not patch.force:
        raise HTTPException(status_code=409, detail="agent_busy_wait")

    envio = None if aberta is not None else await _manda_comando_de_motor(session, f"/effort {patch.effort}")
    # O boot lê o esforço do card mesmo quando a sessão viva ainda não confirmou.
    await db.update_agent_runtime_state(slug, motor_esforco=patch.effort)
    if envio is None and not ja_respondida:
        return resposta(delivered=False, confirmed=False, status=None, pergunta=aberta)

    ultimo: list[_CCStatus] = []

    async def convergiu(_excerpt: str | None) -> bool:
        ok, status = await _claude_effort_convergiu(db, slug, patch.effort, before)
        if status is not None:
            ultimo[:] = [status]
        return ok

    desfecho = await _conduz_troca(
        session, "esforco", patch.effort, convergiu, ja_respondida=ja_respondida
    )
    return resposta(
        delivered=_entregue(envio, ja_respondida, desfecho),
        confirmed=desfecho.confirmed,
        status=ultimo[0] if ultimo else None,
        respondida=desfecho.respondida,
        pergunta=desfecho.pergunta,
    )


@router.patch(
    "/{slug}/motor-familia", dependencies=_FORA_DA_RECARGA,
    response_model=AgentPainelMotorPatchResponse,
)
async def patch_agent_motor_familia(
    slug: str,
    payload: AgentPainelMotorPatchRequest,
    request: Request,
) -> AgentPainelMotorPatchResponse:
    """Persiste a família escolhida no card (Fase 2) — persist-only.

    Sessão viva NÃO troca de motor: é o achado que fundou o plano (thinking
    blocks não sobrevivem à troca de família — `anthropics/claude-code#63229`,
    fechado como not planned). Quem aplica é o boot seguinte: o `subir-frota.sh`
    lê `motor_familia` do `GET /api/agents/{slug}` e monta o settings daquele
    workspace. Até o boot, a sessão segue no motor antigo e o painel marca
    `session_may_diverge`.

    `familia: null` limpa a escolha — o agente volta a herdar o `agents.yaml`.
    Matriz cheia, sem preferência: qualquer agente pode ir pra qualquer família.
    """
    agent = await _get_agent_or_404(request, slug)
    db: GrupoBorgesDB = request.app.state.db
    de = agent.get("motor_familia") or agent.get("model_family")
    para = payload.familia
    await db.update_agent_runtime_state(slug, motor_familia=para)
    await db.insert_task_event(
        kind="agent.motor_change",
        agent_slug=slug,
        payload={
            "from": de,
            "to": para,
            "actor": "cockpit",
            "runtime_switch": False,
        },
    )
    return AgentPainelMotorPatchResponse(
        slug=slug,
        override=para,
        source="agent_state.motor_familia",
        session_may_diverge=True,
        runtime_switch=False,
        written=True,
    )


@router.patch("/{slug}/permission-mode", response_model=AgentPainelPermissionPatchResponse)
async def patch_agent_permission_mode(
    slug: str,
    patch: AgentPainelPermissionPatchRequest,
    request: Request,
) -> AgentPainelPermissionPatchResponse:
    await _get_agent_or_404(request, slug)
    return await asyncio.to_thread(_write_agent_permission_mode, slug, patch.mode)


# ----- JP-25: MCP inventory / toggles --------------------------------------


class McpToggleRequest(BaseModel):
    enabled: bool


class McpToggleResponse(BaseModel):
    applied: bool
    requires_reload: bool


class McpServidorRecarregado(BaseModel):
    kind: str
    id: str
    nome: str
    estado: mcp_recarga.Estado


class McpReloadResponse(BaseModel):
    tmux_delivered: bool
    detail: str
    id: str
    fase: mcp_recarga.Fase
    iniciada_em: int
    encerrada_em: int | None = None
    #: O POST achou outra recarga andando e devolveu essa.
    ja_em_curso: bool = False
    pergunta: PerguntaMotorOut | None = None
    servidores: list[McpServidorRecarregado] = []


def _read_json_file(path: Path, default: Any) -> Any:
    try:
        with path.open("r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=500, detail=f"JSON inválido em {path}") from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"erro lendo {path}: {exc}") from exc


def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
        text=True,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
            except FileNotFoundError:
                pass
            else:
                os.fchmod(f.fileno(), mode)
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp_path, path)
    except OSError as exc:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail=f"erro escrevendo {path}: {exc}") from exc


def _model_family(model: str | None) -> str | None:
    if not model:
        return None
    lowered = model.lower()
    for family in ("fable", "opus", "sonnet", "haiku", "gpt"):
        if family in lowered:
            return family
    return model


def _effective_model_family(agent: dict[str, Any]) -> str | None:
    """A família em vigor — o override do card quando existe, senão a do yaml.

    `agents.model_family` é reescrito a cada boot a partir do agents.yaml e por
    isso NÃO pode guardar a escolha do Rica (a armadilha da Fase 2). A escolha
    mora em `agent_state.motor_familia`; quem aplica é o boot seguinte. `None`
    quando nenhum dos dois diz nada = a família padrão (Anthropic).
    """
    override = agent.get("motor_familia")
    if override:
        return override
    return agent.get("model_family")


def _painel_motor(agent: dict[str, Any], cc_status: _CCStatus) -> AgentPainelMotor:
    """Bloco `motor` do painel: o que está em vigor e o que está escolhido.

    `familia` é a efetiva, normalizada pras quatro (None vira "anthropic" —
    é assim que o yaml representa o padrão). `override` é só a escolha
    persistida no card: `None` = ninguém escolheu, o agente herda o yaml.

    `session_may_diverge` responde uma pergunta concreta: a sessão VIVA já
    assumiu a família em vigor? Era um default fixo em `True` que nenhum dos
    dois construtores sobrescrevia — sempre verdadeiro, para todo agente. A UI
    lia dele e por isso o aviso "Vale no próximo boot" ficava na tela para
    sempre, mesmo depois de Desligar + Ligar ter aplicado (Rica, 09/09). Quem
    sabe responder é o modelo da statusline contra a família escolhida, que é
    exatamente o que `_sessao_compativel` mede.
    """
    familia = _effective_model_family(agent)
    override = agent.get("motor_familia")
    bloco = cc_status.payload.get("model") if cc_status.payload else None
    modelo_vivo = (
        (bloco.get("id") or bloco.get("display_name")) if isinstance(bloco, dict) else None
    )
    diverge = not _sessao_compativel(agent, modelo_vivo)
    if override:
        return AgentPainelMotor(
            familia=familia, override=override, source="agent_state.motor_familia",
            session_may_diverge=diverge,
        )
    return AgentPainelMotor(
        familia=familia or "anthropic",
        override=None,
        source="agents.model_family",
        session_may_diverge=diverge,
    )


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _string_or_none(value: Any) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _num_or_none(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _build_painel_effort_por_env_de_boot(
    agent: dict[str, Any],
    cc_status: _CCStatus,
    *,
    campo: str,
    allowed: tuple[str, ...],
) -> AgentPainelEffort:
    requested = agent.get(campo)
    if requested not in allowed:
        requested = None

    effective = _cc_effort_level(cc_status.payload)
    model = (cc_status.payload or {}).get("model") or {}
    model = (model.get("id") or model.get("display_name")) if isinstance(model, dict) else None
    updated_at = _int_or_none((cc_status.payload or {}).get("updated_at"))
    stale = cc_status.fell_back or (
        updated_at is not None
        and int(time.time()) - updated_at > _AGENT_PAINEL_CONTEXTO_STALE_AFTER_SECONDS
    )
    if (effective not in allowed or cc_status.path is None or stale
            or not _sessao_compativel(agent, model)):
        return AgentPainelEffort(
            value=requested,
            allowed=list(allowed),
            source=f"agent_state.{campo}",
            requested=requested if effective is not None and cc_status.path is not None else None,
            session_may_diverge=True,
        )

    return AgentPainelEffort(
        value=effective,
        allowed=list(allowed),
        source=str(cc_status.path),
        session_may_diverge=cc_status.fell_back,
        requested=requested,
    )


class _CCStatus(NamedTuple):
    session_id: str | None
    path: Path | None
    payload: dict[str, Any] | None
    fell_back: bool = False
    sessao_confirmada: bool = True


async def _load_cc_status(db: GrupoBorgesDB, slug: str) -> _CCStatus:
    """Lê /tmp/cc-status-<sessionId>.json escrito pela statusline do CC.

    Fonte única pra `_build_painel_contexto` (contexto/tokens) E pra
    `_build_painel_quotas` (rate limits): payload é parseado uma vez
    e propagado pra ambos via `asyncio.gather`.

    Fallback: a sessão mais recente pode não ter arquivo (sessão curta ou
    headless não roda statusline). Nesse caso anda pra trás nas sessões
    recentes até achar uma com arquivo legível, marcando `fell_back` —
    melhor mostrar o último contexto conhecido do que painel vazio.
    """
    agent = await db.get_agent(slug)
    runtime = await claude_runtime.runtime_for_agent(agent) if agent is not None else None
    confirmada = runtime.session_id if runtime is not None else None
    local = get_settings().local_claude_telemetry
    if runtime is None and local:
        return _CCStatus(None, None, None)
    atual = confirmada or await claude_runtime.session_from_db(db, slug)
    if atual is not None and (confirmada is not None or local):
        path = Path("/tmp") / f"{_CC_STATUS_PREFIX}{atual}.json"
        return _CCStatus(
            atual, path, await asyncio.to_thread(claude_runtime.read_status, atual),
            sessao_confirmada=confirmada is not None,
        )
    if local:
        return _CCStatus(None, None, None)
    session_ids = await db.recent_jsonl_session_ids(slug)
    if atual is not None:
        session_ids = [atual, *(sid for sid in session_ids if sid != atual)]
    if not session_ids:
        return _CCStatus(None, None, None)
    for session_id in session_ids:
        path = Path("/tmp") / f"{_CC_STATUS_PREFIX}{session_id}.json"
        if not path.exists():
            continue
        payload = await asyncio.to_thread(_read_json_file, path, None)
        if not isinstance(payload, dict):
            continue
        return _CCStatus(session_id, path, payload, session_id != session_ids[0])
    return _CCStatus(session_ids[0], Path("/tmp") / f"{_CC_STATUS_PREFIX}{session_ids[0]}.json", None)


def _modelo_da_statusline(payload: dict[str, Any] | None) -> str | None:
    bloco = payload.get("model") if payload else None
    relatado = bloco.get("id") if isinstance(bloco, dict) else None
    return motor_catalog.resolver_relato(relatado) if isinstance(relatado, str) else None


def _nivel_da_sessao_viva(status: _CCStatus) -> str | None:
    """O nível da statusline só quando ela é da sessão ATUAL.

    Logo após `/clear` ou religar, `_load_cc_status` cai no arquivo da sessão
    anterior (`fell_back`); o nível dele não diz nada da sessão nova.
    """
    if status.fell_back or not status.sessao_confirmada or status.payload is None:
        return None
    return _cc_effort_level(status.payload)


def _cc_effort_level(payload: dict[str, Any] | None) -> str | None:
    effort = payload.get("effort") if isinstance(payload, dict) else None
    level = effort.get("level") if isinstance(effort, dict) else None
    return level if level in _STATUSLINE_REPORTED_EFFORTS else None


async def _claude_effort_convergiu(
    db: GrupoBorgesDB,
    slug: str,
    target: AgentPainelEffortValue,
    before: _CCStatus,
) -> tuple[bool, _CCStatus | None]:
    """Uma leitura: o JSON da statusline da sessão alvo já mostra `/effort`?

    Schema documentado em https://code.claude.com/docs/en/statusline. Quem
    repete a leitura é `_conduz_troca`, intercalada com a checagem do modal.

    A statusline pode rodar em sessões simultâneas, então um arquivo de uma
    sessão anterior nunca confirma a troca. `auto` é especial: o CC expõe no
    JSON o nível efetivo do modelo, não a palavra `auto`; nesse caso exigimos
    uma atualização do arquivo ou uma mudança do nível observado.
    """
    before_level = _nivel_da_sessao_viva(before)
    before_updated_at = _int_or_none(before.payload.get("updated_at")) if before.payload else None
    before_session_id = before.session_id if before.sessao_confirmada and not before.fell_back else None

    candidate = await _load_cc_status(db, slug)
    if before_session_id is not None and candidate.session_id != before_session_id:
        return False, candidate
    level = _nivel_da_sessao_viva(candidate)
    if level is None:
        return False, candidate
    if target != "auto":
        return level == target, candidate
    updated_at = _int_or_none(candidate.payload.get("updated_at"))
    mudou = before_level is None or level != before_level or (
        updated_at is not None
        and (before_updated_at is None or updated_at > before_updated_at)
    )
    return mudou, candidate


def _build_painel_contexto(agent: dict[str, Any], cc_status: _CCStatus) -> AgentPainelContexto:
    payload = cc_status.payload or {}
    model_block = payload.get("model") if isinstance(payload.get("model"), dict) else {}
    model = model_block.get("display_name") or model_block.get("id")
    updated_at = _int_or_none(payload.get("updated_at"))
    session_name = payload.get("session_name")
    session_name = session_name if isinstance(session_name, str) and session_name else None
    exceeds = payload.get("exceeds_200k_tokens")
    exceeds = exceeds if isinstance(exceeds, bool) else None
    context_window_block = payload.get("context_window")
    if not isinstance(context_window_block, dict):
        return AgentPainelContexto(
            model=model,
            model_family=_model_family(model_block.get("id") or model),
            tokens=AgentPainelTokens(),
            pct=None,
            source=str(cc_status.path) if cc_status.path else "cc_status:missing",
            updated_at=updated_at,
            available=False,
            de_outra_sessao=cc_status.fell_back,
            session_name=session_name,
            exceeds_200k=exceeds,
        )
    stale = cc_status.fell_back or (
        updated_at is not None
        and int(time.time()) - updated_at > _AGENT_PAINEL_CONTEXTO_STALE_AFTER_SECONDS
    )

    usage = context_window_block.get("current_usage") if isinstance(context_window_block.get("current_usage"), dict) else {}
    input_tokens = _int_or_none(usage.get("input_tokens")) or 0
    output_tokens = _int_or_none(usage.get("output_tokens")) or 0
    cache_creation = _int_or_none(usage.get("cache_creation_input_tokens")) or 0
    cache_read = _int_or_none(usage.get("cache_read_input_tokens")) or 0
    total = input_tokens + output_tokens + cache_creation + cache_read
    context_window = _int_or_none(context_window_block.get("context_window_size"))
    pct = pct_do_contexto(context_window_block)
    return AgentPainelContexto(
        model=model,
        model_family=_model_family(model_block.get("id") or model),
        context_window=context_window,
        tokens=AgentPainelTokens(
            input=input_tokens,
            output=output_tokens,
            cache_creation=cache_creation,
            cache_read=cache_read,
            total=total,
        ),
        pct=pct,
        source=str(cc_status.path),
        updated_at=updated_at,
        available=True,
        stale=stale,
        de_outra_sessao=cc_status.fell_back,
        session_name=session_name,
        exceeds_200k=exceeds,
    )


def _claude_model_slug(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    # A janela de 1M aparece de DUAS formas: `[1m]` no `id` e ` (1M context)` no
    # `display_name`. O painel do contexto prefere o display (`_build_painel_contexto`),
    # então só o segundo formato chegava aqui — e não casava.
    matched = re.fullmatch(r"(?:claude-)?(fable|opus|sonnet|haiku)(?:[- ][0-9][0-9.\-]*)?(?:\[1m\]| \(1m context\))?", value.strip().lower())
    return matched.group(1) if matched else None


def _modelo_de_largada(agent: dict[str, Any]) -> str | None:
    """O modelo do card para o `--model` do Ligar — só na família Anthropic.

    Motor trocado recebe o modelo pelo settings que o `subir-frota.sh` escreve;
    um `--model` por cima brigaria com ele.
    """
    if (_effective_model_family(agent) or "anthropic") != "anthropic":
        return None
    modelo = agent.get("state_model") or agent.get("model_default")
    return modelo if _claude_model_slug(modelo) else None


def _sessao_compativel(agent: dict[str, Any], model: str | None) -> bool:
    familia = _effective_model_family(agent) or "anthropic"
    if not model:
        return False
    lowered = model.lower()
    if familia == "anthropic":
        return _claude_model_slug(model) is not None
    if familia == "codex-proxy":
        return lowered.startswith("gpt-")
    if familia == "opencode":
        return lowered.startswith("deepseek")
    return False


def _build_painel_model(
    agent: dict[str, Any], contexto: AgentPainelContexto,
) -> AgentPainelModel | None:
    familia = _effective_model_family(agent) or "anthropic"
    if familia == "opencode":
        # A família tem um modelo só — o boot fixa `deepseek-v4-flash[1m]` pela
        # tabela `MOTORES` —, então não há o que escolher. Devolver `None` por
        # isso, porém, calava também o NOME do motor que está rodando: o Rica
        # trocou o card para OpenCode em 09/09 e a tela não disse nada ("não
        # entrou nome nenhum"). Com `allowed` vazio o composer mostra o rótulo
        # como texto e não abre gaveta (`seletor-motor.tsx`, `temControle`).
        # Sessão que ainda não assumiu a família continua sem bloco: inventar um
        # nome antes do boot seria dizer que já trocou.
        da_sessao = contexto.model if contexto.available and not contexto.stale else None
        if not _sessao_compativel(agent, da_sessao):
            return None
        return AgentPainelModel(
            value=da_sessao, allowed=[], source=contexto.source,
            session_may_diverge=False, runtime_switch=False,
        )
    if familia == "codex-proxy":
        oferecidos = list(proxy_catalog.listar_modelos())
        da_sessao = contexto.model if contexto.available and not contexto.stale else None
        if da_sessao in oferecidos:
            return AgentPainelModel(
                value=da_sessao, allowed=oferecidos,
                source=contexto.source, session_may_diverge=False, runtime_switch=False,
            )
        escolhido = agent.get("state_model")
        source = "agent.state_model"
        if escolhido not in oferecidos:
            escolhido = agent.get("model_default")
            source = "agent.model_default"
        return AgentPainelModel(
            value=escolhido if escolhido in oferecidos else None,
            allowed=oferecidos, source=source, runtime_switch=False,
        )
    if familia != "anthropic":
        return None
    status_model = _claude_model_slug(contexto.model)
    # Leitura velha da PRÓPRIA sessão vale: aqui a troca é em runtime, o agente
    # ocioso não reescreve a statusline, e o que está nela é o último turno que
    # ele rodou. Usar `stale` acendia o "Vale no próximo boot" em todo agente
    # parado há mais de cinco minutos (Rica, 17/09). Só leitura de OUTRA sessão
    # deixa o painel sem saber o que a viva roda.
    if status_model is not None and contexto.available and not contexto.de_outra_sessao:
        return AgentPainelModel(
            value=status_model, source=contexto.source, session_may_diverge=False,
        )
    state_model = _claude_model_slug(agent.get("state_model"))
    return AgentPainelModel(
        value=state_model or _claude_model_slug(agent.get("model_default")),
        source="agent.state_model" if state_model else "agent.model_default",
    )


def _build_claude_painel_effort(
    agent: dict[str, Any], cc_status: _CCStatus
) -> AgentPainelEffort:
    value = _cc_effort_level(cc_status.payload)
    model = (cc_status.payload or {}).get("model") or {}
    model = (model.get("id") or model.get("display_name")) if isinstance(model, dict) else None
    compativel = _sessao_compativel(agent, model)
    if value is not None and cc_status.path is not None and compativel:
        # Mesma régua do modelo acima: idade do arquivo não é divergência —
        # `/effort` só muda dentro de um turno, e turno reescreve a statusline.
        return AgentPainelEffort(
            value=value,
            allowed=list(_CLAUDE_PAINEL_ALLOWED_EFFORTS),
            source=str(cc_status.path),
            session_may_diverge=cc_status.fell_back,
        )

    # Compatibilidade para sessões que ainda não produziram statusline: isto
    # só lê o default global, nunca o escreve no caminho runtime acima.
    settings = _read_agent_effort()
    return AgentPainelEffort(
        value=settings.value if (model is None or compativel) and settings.value in _CLAUDE_PAINEL_ALLOWED_EFFORTS else None,
        allowed=list(_CLAUDE_PAINEL_ALLOWED_EFFORTS),
        source=settings.source,
        session_may_diverge=True,
    )


def _read_agent_effort() -> AgentPainelEffort:
    settings_path = _agent_painel_settings_path()
    settings = _read_json_file(settings_path, {})
    value = settings.get("effortLevel") if isinstance(settings, dict) else None
    if value is not None:
        value = str(value)
    return AgentPainelEffort(
        value=value,
        allowed=list(_CLAUDE_PAINEL_ALLOWED_EFFORTS),
        source=str(settings_path),
    )


def _agent_painel_settings_path() -> Path:
    return _CLAUDE_HOME / _AGENT_PAINEL_SETTINGS_PATH


def _write_agent_effort(slug: str, effort: AgentPainelEffortValue) -> AgentPainelEffortPatchResponse:
    settings_path = _agent_painel_settings_path()
    settings = _read_json_file(settings_path, {})
    if not isinstance(settings, dict):
        raise HTTPException(status_code=500, detail=f"JSON inválido em {settings_path}: raiz deve ser objeto")

    settings["effortLevel"] = effort
    _atomic_write_json(settings_path, settings)
    return AgentPainelEffortPatchResponse(
        slug=slug,
        effort=effort,
        source=str(settings_path),
        session_may_diverge=True,
        written=True,
    )


def _read_agent_permission() -> AgentPainelPermission:
    settings_path = _agent_painel_settings_path()
    settings = _read_json_file(settings_path, {})
    permissions = settings.get("permissions") if isinstance(settings, dict) else None
    mode = permissions.get("defaultMode") if isinstance(permissions, dict) else None
    if mode not in ("ask", "bypassPermissions", "plan", "acceptEdits"):
        mode = "ask"
    return AgentPainelPermission(mode=mode, source=str(settings_path))


def _write_agent_permission_mode(
    slug: str,
    mode: AgentPainelPermissionMode,
) -> AgentPainelPermissionPatchResponse:
    settings_path = _agent_painel_settings_path()
    settings = _read_json_file(settings_path, {})
    if not isinstance(settings, dict):
        raise HTTPException(status_code=500, detail=f"JSON inválido em {settings_path}: raiz deve ser objeto")

    permissions = settings.get("permissions")
    if not isinstance(permissions, dict):
        permissions = {}
    permissions["defaultMode"] = mode
    settings["permissions"] = permissions
    _atomic_write_json(settings_path, settings)
    return AgentPainelPermissionPatchResponse(
        slug=slug,
        mode=mode,
        source=str(settings_path),
        session_may_diverge=True,
        written=True,
    )


_opencode_usage_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}


def _fetch_opencode_usage_sync(api_key: str) -> dict[str, Any] | None:
    """GET /zen/go/v1/usage da assinatura OpenCode Go.

    Devolve `{"usage": {"rolling"|"weekly"|"monthly": {"percent", "resetsAt"}}}`
    — percentual já calculado, reset em ISO 8601. Qualquer falha -> None, e o
    painel mostra "indisponível" em vez de número inventado.
    """
    request = urllib.request.Request(
        _OPENCODE_USAGE_URL,
        headers={
            "authorization": f"Bearer {api_key}",
            "accept": "application/json",
            # Sem `user-agent` próprio o Cloudflare do opencode.ai devolve 403
            # (erro 1010, "browser signature") pro `Python-urllib/3.x` padrão —
            # e a falha só apareceria como cota vazia, sem dizer o motivo.
            "user-agent": "grupo-borges-cockpit/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


async def _get_opencode_usage(api_key: str) -> dict[str, Any] | None:
    now = time.time()
    cached = _opencode_usage_cache.get("opencode")
    if cached is not None:
        fetched_at, payload = cached
        ttl = (
            _OPENCODE_USAGE_CACHE_TTL_SECONDS
            if payload is not None
            else _OPENCODE_USAGE_FAILURE_TTL_SECONDS
        )
        if now - fetched_at < ttl:
            return payload
    payload = await asyncio.to_thread(_fetch_opencode_usage_sync, api_key)
    _opencode_usage_cache["opencode"] = (now, payload)
    return payload


def _opencode_quota_window(raw: Any, now: int) -> AgentPainelQuotaWindow | None:
    if not isinstance(raw, dict):
        return None
    used_percentage = _num_or_none(raw.get("percent"))
    if used_percentage is None:
        return None
    resets_at = _parse_iso_epoch(raw.get("resetsAt"))
    return AgentPainelQuotaWindow(
        used_percentage=used_percentage,
        resets_at=resets_at,
        remaining_seconds=max(0, resets_at - now) if resets_at is not None else None,
    )


def _build_opencode_painel_quotas(usage_payload: dict[str, Any] | None) -> AgentPainelQuotas:
    """Mapeia as 3 janelas do plano Go pro shape do painel.

    `rolling` é a janela de 5h e `weekly` a de 7 dias — os mesmos dois campos
    que o Claude preenche, pra barra ficar comparável entre agentes. `monthly`
    não tem par no plano Anthropic e por isso só existe aqui.

    Sem `conta`: quem paga esta cota é a assinatura OpenCode, não a conta
    Claude da máquina. Mostrar a pílula do `.claude.json` aqui atribuiria o
    consumo a quem não pagou por ele.
    """
    usage = usage_payload.get("usage") if isinstance(usage_payload, dict) else None
    if not isinstance(usage, dict):
        return AgentPainelQuotas(status="missing", source=_OPENCODE_USAGE_URL)

    now = int(time.time())
    five_hour = _opencode_quota_window(usage.get("rolling"), now)
    seven_day = _opencode_quota_window(usage.get("weekly"), now)
    monthly = _opencode_quota_window(usage.get("monthly"), now)
    if five_hour is None and seven_day is None and monthly is None:
        return AgentPainelQuotas(status="missing", source=_OPENCODE_USAGE_URL)

    # `available` sem ressalva: o percentual foi medido pelo servidor no
    # instante da chamada, e a chamada é desta requisição (cache de 60s). Não
    # existe aqui o congelamento que obriga o Claude a marcar `stale`.
    return AgentPainelQuotas(
        status="available",
        source=_OPENCODE_USAGE_URL,
        updated_at=now,
        five_hour=five_hour,
        seven_day=seven_day,
        monthly=monthly,
    )


def _quota_window(raw: Any, now: int) -> AgentPainelQuotaWindow | None:
    if not isinstance(raw, dict):
        return None
    used_percentage = _num_or_none(raw.get("used_percentage"))
    resets_at = _int_or_none(raw.get("resets_at"))
    remaining_seconds = max(0, resets_at - now) if resets_at is not None else None
    return AgentPainelQuotaWindow(
        used_percentage=used_percentage,
        resets_at=resets_at,
        remaining_seconds=remaining_seconds,
    )


def _quota_window_expired(window: AgentPainelQuotaWindow | None, now: int) -> bool:
    """`resets_at` no passado prova que o `used_percentage` veio de uma consulta
    velha: o CC não reconsulta rate_limits sozinho durante a sessão, só quando
    ela nasce de novo (ver shared_rate_limits_congela_ate_clear.md). Sinal
    lógico, não heurístico — vale mesmo com o arquivo sendo reescrito agora."""
    return (
        window is not None
        and window.resets_at is not None
        and window.resets_at <= now
        and window.used_percentage is not None
    )


#: `~/.claude.json` tem ~100KB e parsear custa 4ms no caso bom, 36ms no ruim —
#: caro demais pra repetir a cada `/painel`. O arquivo só muda no `/login`, que
#: é raro, então a chave do cache é `(mtime_ns, size)`: um `stat` custa
#: microssegundos e pega qualquer reescrita.
_CLAUDE_CONFIG_PATH = Path.home() / ".claude.json"
_conta_cache: tuple[tuple[int, int], AgentPainelConta | None] | None = None


def _ler_conta_claude() -> AgentPainelConta | None:
    """A conta Claude ativa da máquina — uma só, global.

    Não é por sessão: o CC segue o `.credentials.json` do disco em tempo real,
    e um `/login` troca a conta de todos os agentes vivos sem reiniciar
    ninguém (medido em 14/08 — duas sessões de horas antes migraram sozinhas).
    """
    global _conta_cache
    try:
        stat = _CLAUDE_CONFIG_PATH.stat()
    except OSError:
        return None

    chave = (stat.st_mtime_ns, stat.st_size)
    if _conta_cache is not None and _conta_cache[0] == chave:
        return _conta_cache[1]

    conta: AgentPainelConta | None = None
    try:
        with _CLAUDE_CONFIG_PATH.open(encoding="utf-8") as handle:
            oauth = json.load(handle).get("oauthAccount")
    except (OSError, ValueError):
        oauth = None
    if isinstance(oauth, dict):
        email = oauth.get("emailAddress")
        display = oauth.get("displayName")
        if isinstance(email, str) or isinstance(display, str):
            conta = AgentPainelConta(
                email=email if isinstance(email, str) else None,
                display_name=display if isinstance(display, str) else None,
            )

    _conta_cache = (chave, conta)
    return conta


def _build_painel_quotas(cc_status: _CCStatus) -> AgentPainelQuotas:
    # A conta entra mesmo sem leitura de cota: quem paga não depende de o agente
    # ter reportado a linha de status.
    conta = _ler_conta_claude()
    if cc_status.session_id is None:
        return AgentPainelQuotas(status="missing", conta=conta)
    source = str(cc_status.path) if cc_status.path else None
    if cc_status.payload is None:
        return AgentPainelQuotas(
            status="missing", source=source, session_id=cc_status.session_id, conta=conta
        )

    payload = cc_status.payload
    now = int(time.time())
    updated_at = _int_or_none(payload.get("updated_at"))
    status: Literal["available", "missing", "stale", "unknown"] = "available"
    if updated_at is None:
        status = "unknown"
    elif now - updated_at > _AGENT_PAINEL_QUOTA_STALE_AFTER_SECONDS:
        status = "stale"

    rate_limits = payload.get("rate_limits") if isinstance(payload.get("rate_limits"), dict) else {}
    five_hour = _quota_window(rate_limits.get("five_hour"), now)
    seven_day = _quota_window(rate_limits.get("seven_day"), now)
    if status == "available" and (
        _quota_window_expired(five_hour, now) or _quota_window_expired(seven_day, now)
    ):
        status = "stale"

    return AgentPainelQuotas(
        status=status,
        source=source,
        session_id=cc_status.session_id,
        updated_at=updated_at,
        five_hour=five_hour,
        seven_day=seven_day,
        conta=conta,
    )


def _codex_quota_window(raw: Any, now: int) -> AgentPainelQuotaWindow | None:
    if not isinstance(raw, dict):
        return None
    used_percentage = _num_or_none(raw.get("used_percent"))
    if used_percentage is None:
        used_percentage = _num_or_none(raw.get("used_percentage"))
    resets_at = _int_or_none(raw.get("resets_at"))
    return AgentPainelQuotaWindow(
        used_percentage=used_percentage,
        resets_at=resets_at,
        remaining_seconds=max(0, resets_at - now) if resets_at is not None else None,
    )


def _build_codex_painel_quotas(agent: dict[str, Any]) -> AgentPainelQuotas:
    """A cota da assinatura ChatGPT, do jeito que o `/quota-snapshot` a gravou.

    Fonte única desde que a Tara saiu do Codex CLI: o rollout do CLI e o evento
    `codex.turn.completed` sumiram junto com ele, e o que sobra é o que o cron
    do `scripts/codex-cota` publica. O `source` continua sendo o campo do
    payload porque é ele que distingue um snapshot do `wham/usage` de qualquer
    outro resíduo que ainda esteja no `token_usage_json`.
    """
    source = "agent_state.token_usage_json"
    raw = agent.get("token_usage_json")
    usage_payload = None
    if isinstance(raw, str) and raw.strip():
        try:
            candidato = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            candidato = None
        if isinstance(candidato, dict) and candidato.get("source") == "codex.event_msg.token_count":
            usage_payload = candidato
    if usage_payload is None:
        return AgentPainelQuotas(
            status="missing",
            source=source,
            stale_after_seconds=_CODEX_PAINEL_QUOTA_STALE_AFTER_SECONDS,
        )
    rate_limits = usage_payload.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return AgentPainelQuotas(
            status="missing",
            source=source,
            stale_after_seconds=_CODEX_PAINEL_QUOTA_STALE_AFTER_SECONDS,
        )

    now = int(time.time())
    five_hour = None
    seven_day = None
    for key in ("primary", "secondary"):
        window_raw = rate_limits.get(key)
        if not isinstance(window_raw, dict):
            continue
        window_minutes = _int_or_none(window_raw.get("window_minutes"))
        if window_minutes == 300:
            five_hour = _codex_quota_window(window_raw, now)
        elif window_minutes == 10080:
            seven_day = _codex_quota_window(window_raw, now)

    # `observed_at` é o instante em que a origem mediu a cota. Carimbar `now`
    # aqui fazia a cota nunca envelhecer: Tara parada há horas mostrava dado
    # "de agora". Payload gravado antes deste campo existir vira `unknown` —
    # é honesto, a idade dele é desconhecida.
    observed_at = _int_or_none(usage_payload.get("observed_at"))
    if five_hour is None and seven_day is None:
        status: Literal["available", "missing", "stale", "unknown"] = "missing"
    elif observed_at is None:
        status = "unknown"
    elif now - observed_at > _CODEX_PAINEL_QUOTA_STALE_AFTER_SECONDS:
        status = "stale"
    else:
        status = "available"
    return AgentPainelQuotas(
        status=status,
        source=source,
        updated_at=observed_at,
        stale_after_seconds=_CODEX_PAINEL_QUOTA_STALE_AFTER_SECONDS,
        five_hour=five_hour,
        seven_day=seven_day,
    )


_AGENT_VIEW_ACTIVE_STATES = frozenset({"working", "needs_input", "blocked"})
_AGENT_VIEW_ITEMS_CAP = 10
_AGENT_VIEW_RECENT_WINDOW_SECONDS = 15 * 60


def _parse_iso_epoch(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(dt.timestamp())


def _parse_iso_epoch_ms(value: Any) -> int | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _is_recent(updated_at_iso: Any, window_seconds: int) -> bool:
    if not isinstance(updated_at_iso, str):
        return False
    try:
        dt = datetime.fromisoformat(updated_at_iso.replace("Z", "+00:00"))
    except ValueError:
        return False
    age = (datetime.now(timezone.utc) - dt).total_seconds()
    return age <= window_seconds


_SUBAGENT_SENDER_BY_CWD: tuple[tuple[str, str], ...] = (
    ("/home/clawd/repos/ze_claude/daniel", "Daniel"),
    ("/home/clawd/repos/ze_claude/pavan", "Pavan"),
    ("/home/clawd/repos/ze_claude/lucas", "Lucas"),
    ("/home/clawd/repos/ze_claude/vinicius", "Vinicius"),
    ("/home/clawd/repos/ze_claude/felipe", "Felipe"),
    ("/home/clawd/repos/ze_claude/barsi", "Barsi"),
    ("/home/clawd/repos/ze_claude/miga_dani", "Miga"),
    ("/home/clawd/repos/grupo_borges", "Pavan"),
)


def _infer_sender_from_cwd(cwd: str | None) -> str | None:
    """Mapeia o `cwd` de um job pro slug do agente que disparou o subagent.

    Match por prefixo de path (separador `/`) — subdirs do workspace contam
    como mesmo sender. Retorna `None` quando o cwd não bate com nenhum
    workspace conhecido.
    """
    if not isinstance(cwd, str) or not cwd:
        return None
    for prefix, sender in _SUBAGENT_SENDER_BY_CWD:
        if cwd == prefix or cwd.startswith(prefix + "/"):
            return sender
    return None


def _read_cc_status_for_subagent(session_id: str | None) -> dict[str, Any] | None:
    if not session_id:
        return None
    path = Path("/tmp") / f"{_CC_STATUS_PREFIX}{session_id}.json"
    if not path.exists():
        return None
    payload = _read_json_file(path, None)
    return payload if isinstance(payload, dict) else None


def _list_agent_view_jobs(agent_workspace_path: str | None) -> list[dict[str, Any]]:
    """Percorre `~/.claude/jobs/*/state.json` e lista jobs ativos do sistema.

    Cada entry retornada inclui um campo extra `_job_id` (basename do diretório).
    """
    base = _CLAUDE_HOME / "jobs"
    if not base.exists():
        return []
    jobs: list[dict[str, Any]] = []
    for state_path in base.glob("*/state.json"):
        try:
            with state_path.open("r", encoding="utf-8") as f:
                payload = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        state = payload.get("state")
        if not isinstance(state, str) or state.lower() not in _AGENT_VIEW_ACTIVE_STATES:
            continue
        if not _is_recent(payload.get("updatedAt"), _AGENT_VIEW_RECENT_WINDOW_SECONDS):
            continue
        payload["_job_id"] = state_path.parent.name
        jobs.append(payload)
    jobs.sort(key=lambda j: j.get("updatedAt") or j.get("createdAt") or "", reverse=True)
    return jobs


def _agent_view_entry(job: dict[str, Any], cc_status: dict[str, Any] | None) -> AgentPainelSubagentEntry:
    session_id = job.get("sessionId") if isinstance(job.get("sessionId"), str) else None
    model: str | None = None
    context_pct: float | None = None
    context_tokens: int | None = None
    context_window_size: int | None = None
    if cc_status:
        model_block = cc_status.get("model") if isinstance(cc_status.get("model"), dict) else None
        if model_block:
            raw_display = (
                model_block.get("display_name")
                if isinstance(model_block.get("display_name"), str)
                else model_block.get("id") if isinstance(model_block.get("id"), str) else None
            )
            model = re.sub(r"\s*\([^)]*context\)\s*$", "", raw_display).strip() if raw_display else None
        ctx = cc_status.get("context_window") if isinstance(cc_status.get("context_window"), dict) else None
        if ctx:
            context_pct = pct_do_contexto(ctx)
            context_window_size = _int_or_none(ctx.get("context_window_size"))
            usage = ctx.get("current_usage") if isinstance(ctx.get("current_usage"), dict) else {}
            if usage:
                input_t = _int_or_none(usage.get("input_tokens")) or 0
                output_t = _int_or_none(usage.get("output_tokens")) or 0
                cache_c = _int_or_none(usage.get("cache_creation_input_tokens")) or 0
                cache_r = _int_or_none(usage.get("cache_read_input_tokens")) or 0
                context_tokens = input_t + output_t + cache_c + cache_r
    cwd_value = job.get("cwd") if isinstance(job.get("cwd"), str) else None
    return AgentPainelSubagentEntry(
        id=job.get("_job_id") if isinstance(job.get("_job_id"), str) else None,
        name=job.get("name") if isinstance(job.get("name"), str) else None,
        state=job.get("state") if isinstance(job.get("state"), str) else None,
        sessionId=session_id,
        cwd=cwd_value,
        model=model,
        context_pct=context_pct,
        context_tokens=context_tokens,
        context_window_size=context_window_size,
        started_at=_parse_iso_epoch(job.get("createdAt")),
        sender=_infer_sender_from_cwd(cwd_value),
    )


def _build_agent_subagents(agent_workspace_path: str | None) -> AgentPainelSubagents:
    jobs = _list_agent_view_jobs(agent_workspace_path)
    items = [
        _agent_view_entry(job, _read_cc_status_for_subagent(job.get("sessionId")))
        for job in jobs[:_AGENT_VIEW_ITEMS_CAP]
    ]
    return AgentPainelSubagents(count=len(jobs), active_count=len(jobs), items=items)


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if isinstance(item, str)]
    return []


def _mcp_server_defs(payload: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(payload, dict):
        return {}
    wrapped = payload.get("mcpServers")
    if isinstance(wrapped, dict):
        source = wrapped
    else:
        source = payload
    return {
        str(name): definition
        for name, definition in source.items()
        if isinstance(name, str) and isinstance(definition, dict)
    }


def _redact_args(args: Any) -> list[str]:
    if not isinstance(args, list):
        return []
    redacted: list[str] = []
    redact_next = False
    for raw in args:
        arg = str(raw)
        if redact_next:
            redacted.append("<redacted>")
            redact_next = False
            continue
        key = arg.split("=", 1)[0]
        if _SECRET_KEY_RE.search(key):
            if "=" in arg:
                redacted.append(f"{key}=<redacted>")
            else:
                redacted.append(arg)
                redact_next = True
            continue
        if _SECRET_KEY_RE.search(arg):
            redacted.append("<redacted>")
        else:
            redacted.append(arg)
    return redacted


def _redacted_command(definition: dict[str, Any]) -> str | None:
    command = definition.get("command")
    if not isinstance(command, str) or not command:
        return None
    parts = [command, *_redact_args(definition.get("args"))]
    return " ".join(parts)


def _transport(definition: dict[str, Any]) -> str:
    transport = definition.get("transport") or definition.get("type")
    if isinstance(transport, str) and transport:
        return transport
    if definition.get("command"):
        return "stdio"
    if definition.get("url"):
        return "http"
    return "unknown"


_PROVIDES_ORDER = ("skill", "mcp", "subagent", "hook", "lsp")


def _scan_plugin_provides(install_path: Path) -> list[str]:
    """Detecta o que um plugin expõe ao escanear seu install_path.

    Procura por: agents/*.md → subagent; commands/*.md → skill (slash);
    .mcp.json (mcpServers) → mcp; hooks/* → hook; skills/*/SKILL.md → skill.
    Retorna lista ordenada e deduplicada.
    """
    found: set[str] = set()
    try:
        if not install_path.is_dir():
            return []
    except OSError:
        return []

    agents_dir = install_path / "agents"
    if agents_dir.is_dir():
        try:
            if any(p.suffix == ".md" for p in agents_dir.rglob("*.md")):
                found.add("subagent")
        except OSError:
            pass

    commands_dir = install_path / "commands"
    if commands_dir.is_dir():
        try:
            if any(p.suffix == ".md" for p in commands_dir.glob("*.md")):
                found.add("skill")
        except OSError:
            pass

    skills_dir = install_path / "skills"
    if skills_dir.is_dir():
        try:
            if any((sub / "SKILL.md").is_file() for sub in skills_dir.iterdir() if sub.is_dir()):
                found.add("skill")
        except OSError:
            pass

    mcp_path = install_path / ".mcp.json"
    if mcp_path.is_file():
        defs = _mcp_server_defs(_read_json_file(mcp_path, {}))
        if defs:
            found.add("mcp")

    hooks_dir = install_path / "hooks"
    if hooks_dir.is_dir():
        try:
            if any(True for _ in hooks_dir.iterdir()):
                found.add("hook")
        except OSError:
            pass

    return [item for item in _PROVIDES_ORDER if item in found]


def _mcp_entry(
    kind: str,
    id_: str,
    name: str,
    enabled: bool,
    definition: dict[str, Any],
    provides: list[str] | None = None,
    origin: str | None = None,
    toggleable: bool | Literal["enable_only"] = True,
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "kind": kind,
        "id": id_,
        "name": name,
        "enabled": enabled,
        "transport": _transport(definition),
    }
    if origin is not None:
        entry["origin"] = origin
    if toggleable is not True:
        entry["toggleable"] = toggleable
    description = definition.get("description")
    if isinstance(description, str) and description:
        entry["description"] = description
    command_redacted = _redacted_command(definition)
    if command_redacted:
        entry["command_redacted"] = command_redacted
    if provides:
        entry["provides"] = list(provides)
    return entry


def _project_state(claude_json: Any, workspace: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if not isinstance(claude_json, dict):
        claude_json = {}
    projects = claude_json.get("projects")
    if not isinstance(projects, dict):
        projects = {}
    project = projects.get(workspace)
    if not isinstance(project, dict):
        project = {}
    return projects, project


def _plugin_id(key: str | None, entry: Any) -> str | None:
    if isinstance(entry, dict):
        for field in _PLUGIN_ID_KEYS:
            value = entry.get(field)
            if isinstance(value, str) and value:
                return value
        name = entry.get("name")
        source = entry.get("source") or entry.get("registry")
        if isinstance(name, str) and isinstance(source, str) and name and source:
            return f"{name}@{source}"
    if key and "@" in key:
        return key
    return key


def _plugin_install_path(entry: Any) -> Path | None:
    if not isinstance(entry, dict):
        return None
    for field in _PLUGIN_INSTALL_PATH_KEYS:
        value = entry.get(field)
        if isinstance(value, str) and value:
            return Path(value).expanduser()
    return None


def _iter_installed_plugins(raw: Any, workspace: str | None = None) -> list[tuple[str, Path | None, dict[str, Any]]]:
    if isinstance(raw, dict) and "plugins" in raw:
        raw = raw["plugins"]

    items: list[tuple[str | None, Any]]
    if isinstance(raw, list):
        items = [(None, item) for item in raw]
    elif isinstance(raw, dict):
        items = list(raw.items())
    else:
        return []

    plugins: list[tuple[str, Path | None, dict[str, Any]]] = []
    for key, entry in items:
        # installed_plugins.json (v2) usa {name: [{installPath, scope, ...}, ...]}
        # — uma lista de instalações por plugin. No painel MCP, usa somente
        # instalações globais ou do workspace alvo, priorizando local/project.
        if isinstance(entry, list) and entry and isinstance(entry[0], dict):
            candidates = [item for item in entry if isinstance(item, dict)]
            if workspace is not None:
                candidates = [item for item in candidates if item.get("scope") not in {"local", "project"} or item.get("projectPath") == workspace]
                candidates.sort(key=lambda item: {"local": 0, "project": 1}.get(item.get("scope"), 2))
            if not candidates:
                continue
            metadata = candidates[0]
        elif isinstance(entry, dict):
            metadata = entry
        else:
            metadata = {}
        if workspace is not None and metadata.get("scope") in {"local", "project"} and metadata.get("projectPath") != workspace:
            continue
        plugin_id = _plugin_id(str(key) if key else None, metadata)
        if not plugin_id:
            continue
        plugins.append((plugin_id, _plugin_install_path(metadata), metadata))
    return plugins


def _plugin_mcp_entry(plugin_id: str, install_path: Path | None, enabled: bool, metadata: dict[str, Any]) -> dict[str, Any] | None:
    fallback_name = metadata.get("name") or plugin_id.split("@", 1)[0]
    if install_path is None:
        return _mcp_entry("plugin", plugin_id, fallback_name, enabled, {})

    provides = _scan_plugin_provides(install_path)
    definitions = _mcp_server_defs(_read_json_file(install_path / ".mcp.json", {}))
    if definitions:
        name, definition = next(iter(definitions.items()))
        return _mcp_entry("plugin", plugin_id, name, enabled, definition, provides=provides)
    # Plugin sem .mcp.json: ainda aparece no painel pra Rica enxergar o que
    # tem instalado (skill-only, subagent-only, hook-only). transport/command
    # ficam None (não tem MCP rodando), só `provides` informa o que expõe.
    return _mcp_entry("plugin", plugin_id, fallback_name, enabled, {}, provides=provides)


@router.get("/{slug}/mcp")
async def list_agent_mcp(slug: str, request: Request) -> dict[str, Any]:
    agent = await _get_agent_or_404(request, slug)
    config = await asyncio.to_thread(_load_mcp_config, agent, _CLAUDE_HOME, _read_json_file)
    workspace = config.cwd

    installed = _read_json_file(_CLAUDE_HOME / "plugins" / "installed_plugins.json", {})
    servers: list[dict[str, Any]] = []
    known_ids: set[str] = set()
    for plugin_id, install_path, metadata in _iter_installed_plugins(installed, str(workspace)):
        enabled, origin, toggleable = config.plugin_state(plugin_id)
        entry = _plugin_mcp_entry(plugin_id, install_path, enabled, metadata)
        if entry is not None:
            entry["origin"] = origin or str(_CLAUDE_HOME / "plugins" / "installed_plugins.json")
            if not toggleable or config.strict:
                entry["toggleable"] = False
            elif plugin_id in config.channel_plugins:
                entry["toggleable"] = "enable_only"
            if config.strict and "mcp" in entry.get("provides", []):
                entry["enabled"] = False
            servers.append(entry)
            known_ids.add(plugin_id)
            known_ids.add(entry["name"])

    claude_json = _read_json_file(_CLAUDE_JSON, {})
    _, project = _project_state(claude_json, str(workspace))
    enabled_mcp = set(_as_list(project.get("enabledMcpjsonServers")))
    disabled_mcp = set(_as_list(project.get("disabledMcpjsonServers")))
    disabled_workspace_mcp = set(_as_list(project.get("disabledMcpServers")))

    enabled_mcp.update(config.names("enabledMcpjsonServers"))
    settings_disabled = config.names("disabledMcpjsonServers")
    disabled_mcp.update(settings_disabled)
    enable_all = next((
        settings["enableAllProjectMcpServers"] is True
        for _, settings, _ in reversed(config.layers) if "enableAllProjectMcpServers" in settings
    ), False)

    # Por nome, sem mesclar campos: user < project < local < --mcp-config.
    scoped: dict[str, tuple[str, dict[str, Any], str]] = {}
    if not config.strict:
        for kind, definitions, origin in (
            ("user_scope", claude_json.get("mcpServers", {}) if isinstance(claude_json, dict) else {}, str(_CLAUDE_JSON)),
            ("mcp_json", _read_json_file(workspace / ".mcp.json", {}), str(workspace / ".mcp.json")),
            ("local_scope", project.get("mcpServers", {}), f"{_CLAUDE_JSON} projects[{workspace}]"),
        ):
            for server_id, definition in _mcp_server_defs(definitions).items():
                scoped[server_id] = kind, definition, origin
    for server_id, (definition, origin) in config.servers.items():
        scoped[server_id] = "mcp_config", definition, origin
    for server_id, (kind, definition, origin) in scoped.items():
        enabled = server_id not in disabled_workspace_mcp
        if kind == "mcp_json":
            enabled = enabled and (enable_all or server_id in enabled_mcp) and server_id not in disabled_mcp
        servers.append(_mcp_entry(
            kind, server_id, server_id, enabled, definition, provides=["mcp"], origin=origin,
            toggleable="enable_only" if kind == "mcp_config" else not (kind == "mcp_json" and server_id in settings_disabled),
        ))
        known_ids.add(server_id)

    remote_ids = set(_as_list(claude_json.get("claudeAiMcpEverConnected") if isinstance(claude_json, dict) else None))
    remote_ids.update(item for item in disabled_workspace_mcp if item.startswith(_CLAUDE_AI_PREFIX))
    for server_id in sorted(remote_ids if not config.strict else []):
        enabled = server_id not in disabled_workspace_mcp
        servers.append(_mcp_entry("remote", server_id, server_id, enabled, {"transport": "remote"}))
        known_ids.add(server_id)

    for server_id in sorted(disabled_workspace_mcp if not config.strict else []):
        if server_id.startswith(_CLAUDE_AI_PREFIX) or server_id.startswith(_PLUGIN_DISABLED_PREFIX):
            continue
        if server_id in known_ids:
            continue
        servers.append(_mcp_entry("user_scope", server_id, server_id, False, {}))
        known_ids.add(server_id)

    # Subagentes user-level (~/.claude/agents/*.md). Não recursivo — só .md
    # direto na pasta. Toggle não suportado (Rica move arquivo manualmente).
    user_agents_dir = _CLAUDE_HOME / "agents"
    if user_agents_dir.is_dir():
        try:
            agent_files = sorted(p for p in user_agents_dir.glob("*.md") if p.is_file())
        except OSError:
            agent_files = []
        for agent_file in agent_files:
            stem = agent_file.stem
            name = _parse_agent_name_from_md(agent_file) or stem
            servers.append(
                _mcp_entry(
                    "agent_user",
                    stem,
                    name,
                    True,
                    {},
                    provides=["subagent"],
                    toggleable=False,
                )
            )

    return {"servers": servers}


def _parse_agent_name_from_md(path: Path) -> str | None:
    """Extrai `name:` do frontmatter YAML de um .md (primeira ocorrência).

    Lê só até o segundo `---` ou EOF (cap 4KB). Sem dependência de yaml lib —
    split simples por linha. Retorna None se não achar `name:` ou se o
    frontmatter não existir.
    """
    try:
        with path.open("r", encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
    except OSError:
        return None
    lines = head.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        stripped = line.strip()
        if stripped == "---":
            return None
        if stripped.startswith("name:"):
            value = stripped.split(":", 1)[1].strip().strip("'\"")
            return value or None
    return None


def _patch_mcp_project(workspace: str, kind: str, id: str, enabled: bool) -> McpToggleResponse:
    # Lock em arquivo estável: os.replace troca o inode do JSON. Releitura e
    # mutação ficam sob o mesmo lock entre workers/requisições do cockpit.
    _CLAUDE_JSON.parent.mkdir(parents=True, exist_ok=True)
    with _CLAUDE_JSON.with_name(_CLAUDE_JSON.name + ".lock").open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        return _patch_mcp_project_locked(workspace, kind, id, enabled)


def _patch_mcp_project_locked(workspace: str, kind: str, id: str, enabled: bool) -> McpToggleResponse:
    claude_json = _read_json_file(_CLAUDE_JSON, {})
    if not isinstance(claude_json, dict):
        claude_json = {}
    projects, project = _project_state(claude_json, workspace)

    if kind != "mcp_json":
        disabled_servers = _as_list(project.get("disabledMcpServers"))
        if enabled:
            disabled_servers = [item for item in disabled_servers if item != id]
        elif id not in disabled_servers:
            disabled_servers.append(id)
        project["disabledMcpServers"] = disabled_servers
        projects[workspace] = project
        claude_json["projects"] = projects
        _atomic_write_json(_CLAUDE_JSON, claude_json)
        return McpToggleResponse(applied=True, requires_reload=True)

    # O toggle de /mcp e a aprovação de .mcp.json são controles distintos.
    disabled_servers = _as_list(project.get("disabledMcpServers"))
    if enabled:
        project["disabledMcpServers"] = [item for item in disabled_servers if item != id]
    else:
        project["disabledMcpServers"] = list(dict.fromkeys([*disabled_servers, id]))
    approved = _as_list(project.get("enabledMcpjsonServers"))
    denied = _as_list(project.get("disabledMcpjsonServers"))
    if enabled:
        if id not in approved:
            approved.append(id)
        denied = [item for item in denied if item != id]
    else:
        if id not in denied:
            denied.append(id)
        approved = [item for item in approved if item != id]

    project["enabledMcpjsonServers"] = approved
    project["disabledMcpjsonServers"] = denied
    projects[workspace] = project
    claude_json["projects"] = projects
    _atomic_write_json(_CLAUDE_JSON, claude_json)
    return McpToggleResponse(applied=True, requires_reload=True)


@router.patch("/{slug}/mcp/{kind}/{id}", response_model=McpToggleResponse)
async def patch_agent_mcp(
    slug: str,
    kind: Literal["plugin", "mcp_json", "remote", "user_scope", "agent_user", "mcp_config", "local_scope"],
    id: str,
    payload: McpToggleRequest,
    request: Request,
) -> McpToggleResponse:
    agent = await _get_agent_or_404(request, slug)

    if kind == "agent_user":
        raise HTTPException(
            status_code=422,
            detail="subagentes user-level não suportam toggle (mova arquivo .md manualmente)",
        )

    config = await asyncio.to_thread(_load_mcp_config, agent, _CLAUDE_HOME, _read_json_file)
    cli_mcp = kind == "mcp_config" or (id in config.servers and kind != "plugin")
    if (cli_mcp and (id not in config.servers or not payload.enabled)) or (config.strict and kind != "plugin" and not cli_mcp):
        raise HTTPException(status_code=422, detail="MCP definido por --mcp-config não suporta toggle seguro")

    if kind == "plugin":
        if not payload.enabled and id in config.channel_plugins:
            raise HTTPException(
                status_code=409,
                detail=f"{slug} usa {id} como canal. Não é possível desligar esse plugin pelo painel.",
            )
        target = config.plugin_target()
        if target is None or config.strict:
            raise HTTPException(status_code=422, detail="override de sessão não suporta toggle seguro")
        settings = _read_json_file(target, {})
        if not isinstance(settings, dict):
            settings = {}
        plugins = settings.get("enabledPlugins")
        settings["enabledPlugins"] = {**(plugins if isinstance(plugins, dict) else {}), id: payload.enabled}
        _atomic_write_json(target, settings)
        return McpToggleResponse(applied=True, requires_reload=True)

    if not cli_mcp and id in config.names("disabledMcpjsonServers") and kind == "mcp_json":
        raise HTTPException(status_code=422, detail="aprovação MCP bloqueada em settings; toggle não suportado")
    return await asyncio.to_thread(
        _patch_mcp_project, str(config.cwd), "mcp_config" if cli_mcp else kind, id, payload.enabled,
    )


_MCP_RESULTADO_LEITURAS = 60  # x 0,25 s: teto de reserva pelo resultado na tela
_MCP_LOG_ASSENTA_S = 1.0
_recargas_mcp: set[asyncio.Task] = set()


def _recarga_out(recarga: mcp_recarga.Recarga, *, ja_em_curso: bool = False) -> McpReloadResponse:
    return McpReloadResponse(
        tmux_delivered=recarga.fase != "falhou",
        detail=recarga.detalhe,
        ja_em_curso=ja_em_curso,
        **{k: v for k, v in recarga.como_dict().items() if k != "detalhe"},
    )


@router.post("/{slug}/mcp/reload", response_model=McpReloadResponse, status_code=202)
async def reload_agent_mcp(slug: str, request: Request) -> McpReloadResponse:
    agent = await _get_agent_or_404(request, slug)
    if (andando := mcp_recarga.em_curso(slug)) is not None:
        return _recarga_out(andando, ja_em_curso=True)
    _, aberta = await _le_pergunta_motor(agent["tmux_session"])
    if aberta is not None:
        raise _recusa_pergunta_de_outro_destino(aberta)
    # Daqui até registrar não há `await`: duas chamadas juntas não passam.
    if (andando := mcp_recarga.em_curso(slug)) is not None:
        return _recarga_out(andando, ja_em_curso=True)
    if _operacao_em_curso(slug) or slug in operacao_conversa.relancando:
        raise HTTPException(status_code=409, detail="operacao_em_curso")
    recarga = mcp_recarga.comecar(slug)
    # Registra antes de ler o banco: a troca de motor confere este conjunto.
    operacao_conversa.recarregando_mcp.add(slug)
    try:
        # A reserva vale já: o pedido de troca pode estar esperando o banco.
        if slug in operacao_conversa.trocando_motor or await _troca_de_motor_andando(request, slug):
            raise HTTPException(status_code=409, detail="troca_de_motor_em_curso")
    except BaseException:
        operacao_conversa.recarregando_mcp.discard(slug)
        recarga.avancar("falhou", "Recarga não iniciada.")
        raise
    tarefa = asyncio.create_task(_conduz_recarga_mcp(request, agent, recarga))
    _recargas_mcp.add(tarefa)
    tarefa.add_done_callback(_recargas_mcp.discard)
    return _recarga_out(recarga)


@router.get("/{slug}/mcp/reload/atual", response_model=McpReloadResponse | None)
async def get_agent_mcp_reload(slug: str, request: Request) -> McpReloadResponse | None:
    await _get_agent_or_404(request, slug)
    recarga = mcp_recarga.atual(slug)
    return None if recarga is None else _recarga_out(recarga)


async def _troca_de_motor_andando(request: Request, slug: str) -> bool:
    troca = await request.app.state.db.troca_motor_atual(slug)
    return troca is not None and troca["estado"] == "andando"


async def _conduz_recarga_mcp(
    request: Request, agent: dict[str, Any], recarga: mcp_recarga.Recarga,
) -> None:
    slug = agent["slug"]
    try:
        try:
            reconectado_em, cwd, resultado = await _envia_recarga_mcp(request, agent, recarga)
        finally:
            operacao_conversa.recarregando_mcp.discard(slug)
        runtime = await claude_runtime.runtime_for_agent(agent)
        if runtime is not None and runtime.session_id:
            await asyncio.to_thread(
                mcp_recarga.confere, recarga, cwd, runtime.session_id,
                reconectado_em, runtime.iniciado_em_ms,
            )
        recarga.avancar("concluida", mcp_recarga.resumo(recarga, resultado))
    except HTTPException as exc:
        detalhe = exc.detail
        if isinstance(detalhe, dict):
            recarga.pergunta = detalhe.get("pergunta")
            detalhe = "Tem uma pergunta aberta na tela do agente. Responda pela barra do chat e recarregue de novo."
        elif detalhe == "agent_tmux_busy":
            detalhe = "A sessão do agente está ocupada com outro envio. Recarregue de novo."
        recarga.avancar("falhou", str(detalhe))
    except asyncio.CancelledError:
        recarga.avancar("falhou", "A recarga foi interrompida.")
        raise
    except Exception:
        log.exception("recarga de MCP de %s falhou", slug)
        recarga.avancar("falhou", "A recarga falhou no servidor. Confira /mcp.")


def _servidores_do_plugin(plugin_id: str, workspace: str) -> list[str]:
    for instalado, caminho, _ in _iter_installed_plugins(
        _read_json_file(_CLAUDE_HOME / "plugins" / "installed_plugins.json", {}), workspace,
    ):
        if instalado == plugin_id and caminho is not None:
            return list(_mcp_server_defs(_read_json_file(caminho / ".mcp.json", {})))
    return []


async def _mcps_para_confirmar(slug: str, request: Request) -> list[dict[str, Any]]:
    try:
        listados = (await list_agent_mcp(slug, request))["servers"]
        agent = await _get_agent_or_404(request, slug)
        nomes = {
            s["id"]: _servidores_do_plugin(s["id"], agent["workspace_path"])
            for s in listados if s["kind"] == "plugin" and s["enabled"]
        }
    except Exception:  # Sem a lista a recarga segue, só não há o que confirmar.
        log.warning("recarga de MCP de %s: lista de servidores indisponível", slug, exc_info=True)
        return []
    return [
        {"kind": s["kind"], "id": s["id"], "nome": s["name"], "estado": "aguardando",
         "nomes": nomes.get(s["id"]) or [s["name"]]}
        for s in listados
        if s["enabled"] and s["kind"] != "agent_user"
        and (s["kind"] != "plugin" or "mcp" in s.get("provides", []))
    ]


async def _envia_recarga_mcp(
    request: Request, agent: dict[str, Any], recarga: mcp_recarga.Recarga,
) -> tuple[float, Path, str | None]:
    """Manda os dois comandos e espera o resultado do segundo na tela.

    Devolve o instante do reconnect, a pasta do processo e o que ele escreveu.
    """
    slug, session = agent["slug"], agent["tmux_session"]
    recarga.servidores = await _mcps_para_confirmar(slug, request)
    try:
        config = await asyncio.to_thread(_load_mcp_config, agent, _CLAUDE_HOME, _read_json_file)
        cwd = config.cwd
    except Exception:  # Só serve para achar o log: não impede a recarga.
        cwd = Path(agent["workspace_path"])
    # --force aplica mudanças de ferramentas. Só /mcp tenta de novo os
    # servidores em falha. send_message já submete cada comando com Enter.
    comando_recarga = "/reload-plugins --force"
    # Janela funda, com histórico: o eco anterior precisa continuar contável.
    janela = {"line_limit": 400, "max_chars": 40_000}
    antes_da_recarga = await tmux_driver.capture_pane_excerpt(session, **janela)
    if not await _send_tmux_or_409(session, comando_recarga):
        raise HTTPException(status_code=409, detail="Envio da recarga não confirmado. Reconexão não solicitada.")
    recarga.avancar("recarregando")
    # O segundo comando enviado com a recarga ainda em curso some sem rastro
    # (medido no Arsenal, 17/12): esperar o "Reloaded:" dela antes do /mcp.
    # Só vale o "Reloaded:" abaixo de um eco NOVO: o de uma recarga anterior pode
    # estar na tela antes de este aparecer. Sem a captura de antes, espera o teto.
    for _ in range(40):
        await asyncio.sleep(0.25)
        tela = await tmux_driver.capture_pane_excerpt(session, **janela) or ""
        if (
            antes_da_recarga is not None
            and tela.count(comando_recarga) > antes_da_recarga.count(comando_recarga)
            and "Reloaded:" in tela.rpartition(comando_recarga)[2]
        ):
            break
    antes, aberta = await _le_pergunta_motor(session)
    if aberta is not None:
        raise _recusa_pergunta_de_outro_destino(aberta)
    if await _troca_de_motor_andando(request, slug):
        raise HTTPException(status_code=409, detail="Começou uma troca de motor. Reconexão não solicitada.")
    comando = "/mcp reconnect all"
    antes_do_reconnect = await tmux_driver.capture_pane_excerpt(session, **janela)
    reconectado_em = time.time()
    if not await _send_tmux_or_409(session, comando):
        raise HTTPException(
            status_code=409,
            detail="Recarga enviada, mas o envio da reconexão falhou. Abra /mcp e escolha Reconnect no servidor em falha.",
        )
    recarga.avancar("reconectando")
    # Acaba quando aparece linha de resultado (⎿) abaixo do eco NOVO. A frase
    # muda com o número de servidores e a versão: não se depende dela.
    resultado = None
    for _ in range(_MCP_RESULTADO_LEITURAS):
        await asyncio.sleep(0.25)
        tela = await tmux_driver.capture_pane_excerpt(session, **janela) or ""
        if antes_do_reconnect is not None and tela.count(comando) > antes_do_reconnect.count(comando):
            saida = tela.rpartition(comando)[2]
            if "⎿" in saida:
                resultado = saida
                break
    # Antes da 2.1.284, "all" é interpretado como nome de servidor.
    if resultado and ('MCP server "all" not found' in resultado or "recent failure cached" in resultado):
        raise HTTPException(
            status_code=409,
            detail="A reconexão automática falhou. Abra /mcp e escolha Reconnect no servidor em falha.",
        )
    await asyncio.sleep(_MCP_LOG_ASSENTA_S)
    return reconectado_em, cwd, resultado


# ----- Chat / Pane endpoints (DS-2) ---------------------------------------
# Stubs. Tipos + roteamento + gates determinísticos prontos; lógica real entra
# em passo 2 (send_message, capture_pane loop, upsert_agent_state, task_event).

ChatModel = Literal["fable", "opus", "sonnet", "haiku"]
_CHAT_MODEL_SLUGS = frozenset(get_args(ChatModel))

class PaneStreamEvent(BaseModel):
    excerpt: str
    captured_at: int
    executor_kind: str


class InputRequest(BaseModel):
    # 65536 é medido, não escolhido. Os 8192 anteriores nasceram no stub das
    # rotas (ffae5d7, 15/05) sem motivo técnico, e recusavam colar um log
    # inteiro. O teto DURO do caminho é o `MAX_ARG_STRLEN` do kernel
    # (`PAGE_SIZE * 32` = 128 KiB), porque o caminho da Tara passa o texto como
    # UM elemento de argv. O caminho do tmux não limita: 65.012 caracteres
    # colados num leitor em modo raw (o modo que a TUI do agente usa) voltaram
    # byte a byte idênticos. 64 KiB de caracteres deixa ~2x de folga em bytes.
    #
    # Espelhado em `apps/cockpit/components/shell/porta-de-envio.ts`, que barra
    # ANTES de limpar o campo — os dois números têm que andar juntos.
    text: str = Field(min_length=1, max_length=65536)
    idempotency_key: str = Field(min_length=1, max_length=128)
    fresh: bool = False
    limpar_campo: bool = False
    # `voz` = tela de voz: o prefixo próprio faz o hook do agente carregar a skill de conversa falada.
    origin: Literal["text", "stt", "voz"] = "text"


class InputResponse(BaseModel):
    tmux_delivered: bool
    sent_at: int
    event_boundary_id: int
    delivery_id: str


class RelaunchRequest(BaseModel):
    confirm: StrictBool
    # O campo `resume` saiu em 10/08 junto com o Restart (ordem do Rica:
    # *"Restart sai, destravar fica"*). Relançar preserva a conversa, ponto —
    # e um cliente velho mandando `resume:false` cai no mesmo caminho, que
    # preserva em vez de apagar. Falha para o lado seguro.


class AplicarMotorRequest(BaseModel):
    confirm: StrictBool
    # A guarda que o `/desligar` cru não tem. Ver o endpoint.
    force: bool = False


class ModelChangeRequest(BaseModel):
    # `str` e não a união de Literals: a validação real mora no endpoint, por
    # família — nenhum slug passa sem estar na allowlist da sua.
    model: str = Field(min_length=1, max_length=128)
    force: bool = False


class ModelChangeResponse(BaseModel):
    tmux_delivered: bool
    state_persisted: bool
    confirmed: bool
    model: str
    # DS-69 — True quando a troca vale na sessão viva (Claude Code via `/model`).
    runtime_switch: bool = True
    # Mesmos três campos do `PATCH /effort` — ver `AgentPainelEffortPatchResponse`.
    # Só no caminho que fala com o tmux; o persist-only da Tara não os carrega.
    ja_estava: bool | None = None
    pergunta_respondida: bool | None = None
    pergunta_aberta: PerguntaMotorOut | None = None


_PANE_STREAM_POLL_S = 1.0
_PANE_STREAM_DISCONNECT_CHECK_S = 0.1
_MESSAGES_STREAM_LIMIT_DEFAULT = 200
_MESSAGES_STREAM_LIMIT_MAX = 500
# Teto do REPLAY, separado do teto do lote de polling acima. Os dois eram o mesmo
# número e isso não era escolha, era coincidência: o polling quer lote pequeno
# (latência por ciclo), o replay quer profundidade (quanto histórico o cliente
# consegue pedir). Só morde junto com `recentes=1` — sem ele o `limit` continua
# capado em `_MESSAGES_STREAM_LIMIT_MAX` e nada muda para quem já está no ar.
_MESSAGES_STREAM_REPLAY_LIMIT_MAX = 5_000
# Teto por RESULTADO DE FERRAMENTA, em caracteres. Medido em 09/08 no replay do
# `daniel`: 1005 mensagens somam 4,67 MB, mas a mediana é 1,4 KB e SEIS
# `tool_result` (0,8% do total) carregam metade do peso — o maior tem 360 mil
# caracteres. No cliente isso vira 3,6s de JS bloqueado em 49 long tasks contra
# 50ms de um agente leve, e o Rica abre o feed pelo túnel, no celular.
#
# Cortar é invisível: TODOS os renderers do feed já param em
# `LINHAS_DE_PRIMEIRA = 120` (shell-output, file-content, fetch-result,
# agent-result, linha-execucao). 32 mil caracteres continuam sendo várias
# vezes o que o "ver tudo" chega a mostrar.
#
# Default 0 = NÃO corta. O v1 (`apps/web`) consome este mesmo endpoint e é a
# tela que o Rica usa todo dia — quem pede o corte é quem passa o parâmetro.
_MESSAGES_STREAM_MAX_RESULT_CHARS_DEFAULT = 0
_MESSAGES_STREAM_POLL_S = 0.25
_MESSAGES_STREAM_HEARTBEAT_S = 15.0
_MESSAGES_STREAM_SUBAGENT_STALL_SCAN_S = 10.0
# De quanto em quanto tempo perguntar se o CC trocou de sessão debaixo do
# stream. Relógio próprio, e não o poll de 0,25 s: a pergunta só importa quando
# a sessão que este gerador segue parou de dar sinal.
_MESSAGES_STREAM_SESSION_SCAN_S = 2.0
_MESSAGES_STREAM_REPLAY_HEARTBEAT_EVERY = 50
# 200 linhas (era 80) cobre respostas longas sem cortar o topo. Configurável
# via env pro ops afinar sob carga sem deploy. `_PANE_STREAM_MAX_CHARS` foi a
# 20k acomodando linhas mais longas + escape sequences ANSI preservadas no
# stream (bandwidth real precisa ser medido em prod — backlog Fase 2).
_PANE_STREAM_LINE_LIMIT = int(os.getenv("COCKPIT_PANE_LINE_LIMIT", "200"))
_PANE_STREAM_MAX_CHARS = int(os.getenv("COCKPIT_PANE_MAX_CHARS", "20000"))

def _relanca_com_resume(agent: dict[str, Any]) -> bool:
    """Se o `POST /{slug}/relaunch` atende este agente — a regra da recusa.

    Serve à guarda E ao painel de propósito: o botão precisa sumir pela MESMA
    régua que a API usa para recusar, senão o Rica descobre o limite clicando.
    O porquê de a família ficar de fora está no comentário da recusa em
    `post_agent_relaunch`.
    """
    return tmux_driver.local_launcher_enabled() or agent.get("model_family") in {None, "anthropic", "opencode"}


@router.get("/{slug}/pane/stream")
async def stream_agent_pane(slug: str, request: Request) -> EventSourceResponse:
    """SSE com excerpt do pane em tempo real (poll 1 Hz, dedupe por hash).

    - 404 quando agente não existe (antes de abrir o stream)
    - Loop: `capture_pane_excerpt(line_limit=_PANE_STREAM_LINE_LIMIT,
      max_chars=_PANE_STREAM_MAX_CHARS, preserve_ansi=True)` a cada 1s;
      defaults 200/20000, overrideable via env `COCKPIT_PANE_LINE_LIMIT` /
      `COCKPIT_PANE_MAX_CHARS`. Emite `event: pane` com `{excerpt,
      captured_at, executor_kind}` só quando hash sha1 do excerpt muda.
    - `preserve_ansi=True` mantém escape sequences pro front renderizar
      cores via `lib/pane-chrome.ts:parseAnsi`.
    - Encerra ao detectar `request.is_disconnected()` no início de cada tick.
    """
    agent = await _get_agent_or_404(request, slug)
    session = agent["tmux_session"]
    executor_kind = agent.get("executor_kind") or "claude_code"

    async def _pane_stream() -> AsyncGenerator[dict, None]:
        last_hash: str | None = None
        elapsed = _PANE_STREAM_POLL_S  # força captura no primeiro tick
        while True:
            if await request.is_disconnected():
                return
            if elapsed >= _PANE_STREAM_POLL_S:
                excerpt = (
                    await tmux_driver.capture_pane_excerpt(
                        session,
                        line_limit=_PANE_STREAM_LINE_LIMIT,
                        max_chars=_PANE_STREAM_MAX_CHARS,
                        preserve_ansi=True,
                    )
                    or ""
                )
                current_hash = hashlib.sha1(excerpt.encode("utf-8")).hexdigest()
                if current_hash != last_hash:
                    yield {
                        "event": "pane",
                        "data": json.dumps(
                            {
                                "excerpt": excerpt,
                                "captured_at": int(time.time()),
                                "executor_kind": executor_kind,
                            }
                        ),
                    }
                    last_hash = current_hash
                elapsed = 0.0
            # Sleep cooperativo: checa disconnect a cada 100ms pra teardown
            # rápido em TestClient e cliente real. asyncio.sleep(1s) cego
            # pendura a stream porque sse-starlette não cancela em close.
            await asyncio.sleep(_PANE_STREAM_DISCONNECT_CHECK_S)
            elapsed += _PANE_STREAM_DISCONNECT_CHECK_S

    return EventSourceResponse(_pane_stream())


def _corta_texto(texto: str, max_chars: int) -> str:
    """Corta preservando o COMEÇO após deixar o marcador de omissão no topo."""
    omitidos = len(texto) - max_chars
    return f"[… {omitidos} caracteres omitidos pelo cockpit]\n\n{texto[:max_chars]}"


def _corta_resultados_grandes(canonical: dict[str, Any], max_chars: int) -> None:
    """Encolhe resultado de ferramenta NO LUGAR, antes de virar bytes na rede.

    Duas coisas engordam o replay, e a maior delas eu tinha chutado errado:

    1. **Imagem em base64.** Medido em 09/08 no `daniel`: cinco imagens somam
       1,15 MB — 27% de um replay de 4,28 MB. E o feed **não desenha nenhuma**:
       `renderers/file-content.ts` marca o resultado como `binario` e devolve
       `conteudo: ''`, mostrando só o aviso de arquivo binário; o `.tsx` não tem
       `<img>` nem `src`. Ou seja, esse megabyte atravessa o túnel para o
       navegador jogar fora. Some o `data` e a tela fica idêntica.

    2. **Texto muito longo.** Todos os renderers param em
       `LINHAS_DE_PRIMEIRA = 120`, então o que passa de `max_chars` (32 mil, com
       folga de sobra sobre o "ver tudo") nunca chega à tela.

    Fala do Rica, resposta do assistente e `thinking` passam inteiros por mais
    longos que sejam: o peso do feed nunca esteve na conversa.

    A varredura é recursiva porque a mesma imagem aparece em dois lugares com
    formatos diferentes — `message.content[].content[]` e o espelho
    `tool_use_result` (que é dict, não string, ao contrário do que o nome
    sugere).
    """
    if max_chars <= 0:
        return

    def varre(no: Any) -> None:
        if isinstance(no, dict):
            fonte = no.get("source")
            if (
                no.get("type") == "image"
                and isinstance(fonte, dict)
                and isinstance(fonte.get("data"), str)
            ):
                # Mantém `type`/`media_type`: quem classifica olha a forma, não
                # os bytes. O que sai é só a carga que ninguém desenha.
                fonte["data"] = ""
                return
            for chave, valor in list(no.items()):
                # Texto passando de `max_chars` aqui dentro só pode ser conteúdo:
                # campo estrutural (`type`, `filePath`, `media_type`) é curto por
                # natureza. Sem isto, o espelho em forma de DICT escapava do
                # corte — a auditoria do Canário apontou e o replay confirmou:
                # quatro espelhos com texto acima do teto, o maior com 199 mil
                # caracteres atravessando inteiro (09/08).
                if isinstance(valor, str) and len(valor) > max_chars:
                    no[chave] = _corta_texto(valor, max_chars)
                else:
                    varre(valor)
        elif isinstance(no, list):
            for item in no:
                varre(item)

    # `varre` sozinho cobre as três formas em que o conteúdo chega (string crua,
    # lista de blocos, dict aninhado): tratar cada uma à parte, como estava
    # antes, cortava o mesmo texto duas vezes.
    message = canonical.get("message")
    if isinstance(message, dict):
        partes = message.get("content")
        if isinstance(partes, list):
            for parte in partes:
                if isinstance(parte, dict) and parte.get("type") == "tool_result":
                    varre(parte)

    resultado = canonical.get("tool_use_result")
    if isinstance(resultado, str) and len(resultado) > max_chars:
        canonical["tool_use_result"] = _corta_texto(resultado, max_chars)
    else:
        varre(resultado)


# Contrato do fim de turno no SSE `message` (replay e ao vivo):
# `kind: "system"` + `subtype: "turn_duration"` identifica só esse sinal.
# `duration_ms` é o `durationMs` numérico do JSONL, em milissegundos.
# Chega quando o Claude Code grava o fim do turno; `id` mantém o cursor.
# `session_id` vincula o fim à conversa; só entra o turno principal.
# O front deve encerrar a linha em voo dessa conversa ao recebê-lo.
# `message: null` faz o classificador atual suprimi-lo, sem linha visível.
# Outros subtipos `system` continuam fora do stream.
def _canonical_jsonl_message_event(event: dict[str, Any]) -> dict[str, Any] | None:
    payload = event.get("payload")
    if not isinstance(payload, dict):
        return None
    if payload.get("type") == "queue-operation":
        if payload.get("operation") != "enqueue":
            return None
        return {
            "id": event["id"],
            "kind": "queued",
            "uuid": None,
            "parent_uuid": None,
            "session_id": payload.get("sessionId"),
            "is_sidechain": False,
            "user_type": None,
            "timestamp": payload.get("timestamp"),
            "created_at": event["created_at"],
            "message": None,
            "agent_id": None,
            "tool_use_result": None,
            "content": payload.get("content"),
        }
    uuid_value = payload.get("uuid")
    if not uuid_value or _eh_residuo_de_troca(payload):
        return None
    kind = payload.get("type")
    if not isinstance(kind, str) or not kind:
        raw_kind = event.get("kind")
        kind = raw_kind.removeprefix("jsonl:") if isinstance(raw_kind, str) else "unknown"
    canonical = {
        "id": event["id"],
        "kind": kind,
        "uuid": uuid_value,
        "parent_uuid": payload.get("parentUuid"),
        "session_id": payload.get("sessionId"),
        "is_sidechain": bool(payload.get("isSidechain", False)),
        "user_type": payload.get("userType"),
        "timestamp": payload.get("timestamp"),
        "created_at": event["created_at"],
        "message": payload.get("message"),
        "agent_id": payload.get("agentId"),
        "tool_use_result": payload.get("toolUseResult"),
    }
    if kind == "system" and payload.get("subtype") == "turn_duration":
        canonical["subtype"] = "turn_duration"
        canonical["duration_ms"] = payload["durationMs"]
    # Voz chega marcada pelo POST e pelo watcher; nunca pela forma do texto.
    # Wakeups continuam sendo sentinelas do próprio runtime e podem ser
    # reconhecidos pelo conteúdo, porque não são fala humana.
    meta = explicit_synthetic_meta(payload.get("meta")) or detect_synthetic_kind(
        canonical["message"]
    )
    if meta is not None:
        canonical["meta"] = meta
    # O CC marca com isMeta a mensagem injetada pela máquina — em particular o
    # corpo expandido de um slash custom (`/encerrar` → o ritual inteiro do
    # .md) gravado como `user` logo depois do envelope do comando. Sem a marca
    # o feed desenhava o textão como fala digitada; com ela o classificador
    # dobra o corpo dentro do chip do comando (ordem do Rica, 17/08). Condicional
    # como o `meta` acima: presente só quando verdadeira.
    if payload.get("isMeta") is True:
        canonical["is_meta"] = True
    return canonical


_INTERROMPIDO_RE = re.compile(r"^\s*\[Request interrupted by user")


def _textos_do_user(message: Any) -> tuple[str, bool]:
    """O texto de uma mensagem `user` e se ela é só resultado de ferramenta."""
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content, False
    if not isinstance(content, list):
        return "", False
    textos = [
        bloco.get("text")
        for bloco in content
        if isinstance(bloco, dict) and bloco.get("type") == "text"
    ]
    so_ferramenta = not textos and any(
        isinstance(bloco, dict) and bloco.get("type") == "tool_result" for bloco in content
    )
    return "".join(t for t in textos if isinstance(t, str)), so_ferramenta


class _MarcaDoCockpit:
    """Marca `origem: "cockpit"` no turno do pedido de estacionar (F13).

    O turno começa na mensagem `user` que abre com o prefixo do pedido
    (`operacao_conversa.PREFIXO_DO_PEDIDO`) e vai até a próxima fala de
    verdade: tudo no meio — a chamada do `curl`, o resultado dela, o "ok" — é
    o agente atendendo o cockpit. O "[Request interrupted…]" do Escape que o
    cockpit dá quando o turno não fecha é do cockpit também.

    Um por stream: o estado atravessa o replay e o ao vivo, e zera na troca.
    Replay de cauda que começa no meio do turno não vê o pedido — ali o "ok"
    sai sem marca.
    """

    def __init__(self) -> None:
        self.no_turno = False

    def preparar(self, canonical: dict[str, Any], max_result_chars: int, enxuto: bool) -> None:
        self.marcar(canonical)
        _corta_resultados_grandes(canonical, max_result_chars)
        if enxuto:
            enxuga_para_feed(canonical)

    def marcar(self, canonical: dict[str, Any]) -> None:
        kind = canonical.get("kind")
        if kind == "user" and not canonical.get("is_sidechain"):
            texto, so_ferramenta = _textos_do_user(canonical.get("message"))
            if texto.lstrip().startswith(operacao_conversa.PREFIXO_DO_PEDIDO):
                self.no_turno = True
            elif not so_ferramenta and not canonical.get("is_meta"):
                if not (self.no_turno and _INTERROMPIDO_RE.match(texto)):
                    self.no_turno = False
        elif kind == "queued":
            # Fala que entrou na fila do CLI fecha o turno: o eco dela chega
            # depois como `user` com `is_meta`, que não fecharia (02/10).
            conteudo = canonical.get("content")
            if not (isinstance(conteudo, str) and conteudo.lstrip().startswith(operacao_conversa.PREFIXO_DO_PEDIDO)):
                self.no_turno = False
            return
        if self.no_turno:
            canonical["origem"] = "cockpit"


def _sse_json(event: str, data: dict[str, Any]) -> dict[str, str]:
    return {"event": event, "data": json.dumps(data, ensure_ascii=False)}


def _subagent_sse(data: dict[str, Any]) -> ServerSentEvent:
    return ServerSentEvent(
        event="subagent_status",
        data=json.dumps(data, ensure_ascii=False),
    )


def _public_subagent_status(event: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in event.items() if key != "seq"}


async def _partes_de_antes(app, agent: dict[str, Any], session_id: str | None) -> list[str]:
    """As sessões que o Checkpoint deixou para trás nesta mesma conversa."""
    from routers.conversas import _pasta_no_app
    from services import conversas

    pasta = _pasta_no_app(app, agent) if session_id else None
    if pasta is None:
        return []
    return await asyncio.to_thread(conversas.partes_de_antes, pasta, session_id)


async def _cauda_da_conversa(
    app, agent: dict[str, Any], session_id: str | None, limit: int
) -> list[dict[str, Any]]:
    """Os `limit` eventos mais recentes, subindo para antes do Checkpoint se a parte de agora é curta.

    Saem com a sessão de agora: a tela descarta o que é de outra, e é tudo a mesma conversa.
    """
    db: GrupoBorgesDB = app.state.db
    slug = agent["slug"]
    eventos = await db.list_jsonl_message_events(
        slug, session_id=session_id, since_id=0, limit=limit, newest_first=True,
    )
    if len(eventos) >= limit:
        return eventos
    for parte in await _partes_de_antes(app, agent, session_id):
        antes = await db.list_jsonl_message_events(
            slug, session_id=parte, since_id=0, limit=limit - len(eventos), newest_first=True,
        )
        for evento in antes:
            if isinstance(evento.get("payload"), dict):
                evento["payload"]["sessionId"] = session_id
        eventos[:0] = antes
        if len(eventos) >= limit:
            break
    return eventos


@router.get("/{slug}/messages")
async def messages_before(
    slug: str,
    request: Request,
    session_id: Annotated[str, Query(alias="sessionId", min_length=1)],
    before_id: Annotated[int, Query(gt=0)],
    limit: Annotated[int, Query(ge=1, le=_MESSAGES_STREAM_LIMIT_MAX)] = _MESSAGES_STREAM_LIMIT_DEFAULT,
    max_result_chars: Annotated[int, Query(ge=0, alias="maxResultChars")] = 0,
    enxuto: bool = False,
) -> dict[str, Any]:
    """Página anterior à borda do replay, na mesma ordem e sem mover o SSE."""
    agent = await _get_agent_or_404(request, slug)
    db: GrupoBorgesDB = request.app.state.db
    messages: list[dict[str, Any]] = []
    # O Checkpoint troca a sessão no meio da conversa: acabou uma parte, sobe para a de antes.
    partes = [session_id, *await _partes_de_antes(request.app, agent, session_id)]
    borda = await db.sessao_do_evento(slug, before_id)
    if borda in partes:
        partes = partes[partes.index(borda):]
    parte: int | None = before_id
    # Contar uma mensagem canônica a mais distingue uma última página cheia.
    # Resíduos de /clear e /rename podem sumir na canonização.
    while len(messages) <= limit:
        eventos = await db.list_jsonl_message_events(
            slug, session_id=partes[0], since_id=0, newest_first=True,
            before_id=parte, limit=limit + 1,
        )
        messages[:0] = [m for e in eventos if (m := _canonical_jsonl_message_event(e)) is not None]
        if len(eventos) > limit:
            parte = eventos[0]["id"]
        elif len(partes) > 1:
            partes, parte = partes[1:], None
        else:
            break

    pagina = messages[-limit:]
    marca = _MarcaDoCockpit()
    for mensagem in pagina:
        marca.preparar(mensagem, max_result_chars, enxuto)
        # A tela descarta o que não é da sessão que pediu, e aqui é tudo a mesma conversa.
        mensagem["session_id"] = session_id
    return {"messages": pagina, "has_more": len(messages) > limit}


@router.get("/{slug}/messages/stream")
async def stream_agent_messages(
    slug: str,
    request: Request,
    session_id: str | None = Query(default=None, alias="sessionId"),
    limit: int = Query(default=_MESSAGES_STREAM_LIMIT_DEFAULT, ge=1),
    since_id: int = Query(default=0, ge=0),
    recentes: bool = Query(default=False),
    # `Annotated` e não `Query(default=…)`: o default fica sendo um int de
    # verdade, então a suíte — que chama esta função direto, sem o FastAPI
    # resolver os parâmetros — recebe 0 em vez de um objeto `Query`.
    max_result_chars: Annotated[
        int, Query(ge=0, alias="maxResultChars")
    ] = _MESSAGES_STREAM_MAX_RESULT_CHARS_DEFAULT,
    # Tira `signature` do thinking e `message.usage`, que nenhuma tela do feed
    # lê — ~21% do replay (ver `services/feed_enxuto.py`). Opt-in como o
    # `maxResultChars`: sem ele o v1 recebe o evento inteiro. `Annotated` pelo
    # mesmo motivo do parâmetro acima — `Query(...)` como default é truthy.
    enxuto: Annotated[bool, Query()] = False,
) -> EventSourceResponse:
    """SSE canônico dos eventos JSONL de conversa de um agente.

    Protocolo: `replay-start` → N `message` → `replay-end` → live polling
    com `heartbeat` a cada 15s. O cursor público é `task_events.id`.

    `recentes=1` troca QUAL ponta do histórico o replay entrega: sem ele, o
    replay manda os `limit` eventos MAIS ANTIGOS e o loop live puxa todo o resto
    do banco em ciclos de `_MESSAGES_STREAM_LIMIT_MAX` — então `limit` dimensiona
    o primeiro lote, não o histórico que o cliente acumula. Com ele, o replay
    manda os `limit` mais RECENTES e o cursor já sai no topo, então `limit` vira
    teto de verdade.

    Fica opcional e desligado por padrão de propósito: o painel em produção
    depende do comportamento atual, e esta rodada é de medição — não é hora de
    mudar o que o Rica vê. Só vale na primeira conexão: em reconexão o cliente
    manda `since_id` e aí ele quer tudo o que perdeu, em ordem, não a cauda.
    """
    db: GrupoBorgesDB = request.app.state.db
    agent = await _get_agent_or_404(request, slug)

    replay_newest_first = recentes and since_id == 0
    capped_limit = min(
        limit,
        _MESSAGES_STREAM_REPLAY_LIMIT_MAX
        if replay_newest_first
        else _MESSAGES_STREAM_LIMIT_MAX,
    )
    # O cursor da troca sai ANTES de resolver a sessão: troca publicada no meio
    # chega como evento, e a resolução já a enxerga — no máximo repete o replay.
    last_troca_seq = operacao_conversa.seq_da_troca()
    runtime_inicial = await claude_runtime.runtime_for_agent(agent) if session_id is None else None
    sessao_do_banco = await db.latest_jsonl_session_id(slug) if session_id is None else None
    confirmada = runtime_inicial.session_id if runtime_inicial is not None else None
    resolved_session_id = session_id or confirmada or operacao_conversa.corrigir_atual(slug, sessao_do_banco)
    marca = _MarcaDoCockpit()

    def _para_o_feed(event: dict[str, Any]) -> dict[str, Any] | None:
        canonical = _canonical_jsonl_message_event(event)
        if canonical is not None:
            marca.preparar(canonical, max_result_chars, enxuto)
        return canonical

    def _inicio_replay(total: int, rewind_id: int | None) -> dict[str, str]:
        inicio = {"session_id": resolved_session_id, "total": total}
        if rewind_id is not None:
            inicio["rewind_id"] = rewind_id
        return _sse_json("replay-start", inicio)

    async def _message_stream() -> AsyncGenerator[dict[str, str] | ServerSentEvent, None]:
        nonlocal resolved_session_id, sessao_do_banco, last_troca_seq, marca
        started_at = time.perf_counter()
        last_id = since_id
        last_heartbeat = time.monotonic()
        last_subagent_seq = 0
        _, last_session_reset_seq = session_reset_events_since(slug, 0)
        last_stall_scan = time.monotonic()
        last_session_scan = time.monotonic()

        try:
            rewind_id = None
            try:
                # Depois de assinar os resets e antes de ler a cauda, para não
                # atribuir a um replay antigo a revisão de um rewind concorrente.
                rewind_id = await db.latest_rewind_id(slug, resolved_session_id)
                if replay_newest_first:
                    replay_events = await _cauda_da_conversa(
                        request.app, agent, resolved_session_id, capped_limit
                    )
                else:
                    replay_events = await db.list_jsonl_message_events(
                        slug,
                        session_id=resolved_session_id,
                        since_id=since_id,
                        limit=capped_limit,
                    )
            except sqlite3.OperationalError as e:
                log.warning("Erro SQLite recuperável no replay de %s: %s", slug, e)
                replay_events = []
                yield _sse_json(
                    "error",
                    {"code": "sqlite_operational_error", "detail": str(e)},
                )

            yield _inicio_replay(len(replay_events), rewind_id)
            for index, event in enumerate(replay_events, start=1):
                if await request.is_disconnected():
                    return
                last_id = max(last_id, int(event.get("replay_cursor", event["id"])))
                canonical = _para_o_feed(event)
                if canonical is not None:
                    yield _sse_json("message", canonical)
                if index % _MESSAGES_STREAM_REPLAY_HEARTBEAT_EVERY == 0:
                    now = time.monotonic()
                    if now - last_heartbeat >= _MESSAGES_STREAM_HEARTBEAT_S:
                        yield _sse_json("heartbeat", {"ts": int(time.time())})
                        last_heartbeat = now
            yield _sse_json(
                "replay-end",
                {
                    "last_id": last_id,
                    "elapsed_ms": int((time.perf_counter() - started_at) * 1000),
                },
            )
            initial_status_events, last_subagent_seq = subagent_status_events_since(
                slug,
                last_subagent_seq,
            )
            active_status_seen = set()
            for status_event in initial_status_events:
                public_event = _public_subagent_status(status_event)
                if public_event.get("status") == "active":
                    active_status_seen.add(public_event.get("parent_uuid"))
                yield _subagent_sse(public_event)
            for status_event in subagent_active_snapshot(slug):
                if status_event["parent_uuid"] not in active_status_seen:
                    yield _subagent_sse(status_event)

            while True:
                if await request.is_disconnected():
                    return

                try:
                    live_events = await db.list_jsonl_message_events(
                        slug,
                        session_id=resolved_session_id,
                        since_id=last_id,
                        limit=_MESSAGES_STREAM_LIMIT_MAX,
                    )
                except sqlite3.OperationalError as e:
                    log.warning("Erro SQLite recuperável no live stream de %s: %s", slug, e)
                    yield _sse_json(
                        "error",
                        {"code": "sqlite_operational_error", "detail": str(e)},
                    )
                    await asyncio.sleep(_MESSAGES_STREAM_POLL_S)
                    continue

                for event in live_events:
                    if await request.is_disconnected():
                        return
                    last_id = max(last_id, int(event["id"]))
                    canonical = _para_o_feed(event)
                    if canonical is not None:
                        yield _sse_json("message", canonical)

                now = time.monotonic()

                # A Nova e o Retomar do cockpit (F13) avisam aqui quando a linha
                # trocou de conversa. O banco só vê a conversa nova quando ela
                # ganha mensagem — o scan abaixo, sozinho, deixava o chat na que
                # saiu (01/10, canarinho). O replay é o da abertura: a cauda.
                trocas, last_troca_seq = operacao_conversa.trocas_desde(slug, last_troca_seq)
                if session_id is not None:
                    trocas = []  # quem pediu uma sessão na mão fica nela
                for troca in trocas:
                    troca_em = time.perf_counter()
                    resolved_session_id = troca["session_id"]
                    marca = _MarcaDoCockpit()
                    yield _sse_json("conversa-trocada", troca)
                    rewind_id = await db.latest_rewind_id(slug, resolved_session_id)
                    replay_da_nova = await _cauda_da_conversa(
                        request.app, agent, resolved_session_id,
                        min(limit, _MESSAGES_STREAM_REPLAY_LIMIT_MAX),
                    )
                    yield _inicio_replay(len(replay_da_nova), rewind_id)
                    # Os ids da conversa retomada são mais velhos que o cursor
                    # da que saiu: o cursor recomeça nela.
                    last_id = 0
                    for event in replay_da_nova:
                        last_id = max(last_id, int(event.get("replay_cursor", event["id"])))
                        canonical = _para_o_feed(event)
                        if canonical is not None:
                            yield _sse_json("message", canonical)
                    yield _sse_json(
                        "replay-end",
                        {
                            "last_id": last_id,
                            "elapsed_ms": int((time.perf_counter() - troca_em) * 1000),
                        },
                    )

                # /clear e /resume no terminal mudam o registro do Claude.
                # Sem confirmação, só segue escrita nova no banco para não
                # voltar à conversa anterior quando o registro falha.
                if (
                    session_id is None
                    and (not live_events or resolved_session_id is None)
                    and now - last_session_scan >= _MESSAGES_STREAM_SESSION_SCAN_S
                    and not _operacao_em_curso(slug)
                ):
                    last_session_scan = now
                    runtime = await claude_runtime.runtime_for_agent(agent)
                    nova = runtime.session_id if runtime is not None else None
                    if nova is None:
                        do_banco = await db.latest_jsonl_session_id(slug)
                        if do_banco != sessao_do_banco:
                            nova = operacao_conversa.corrigir_atual(slug, do_banco)
                        sessao_do_banco = do_banco
                    elif nova != resolved_session_id:
                        sessao_do_banco = await db.latest_jsonl_session_id(slug)
                    if nova is not None and nova != resolved_session_id:
                        resolved_session_id = nova
                        marca = _MarcaDoCockpit()
                        last_id = 0
                        yield _sse_json(
                            "session-reset",
                            {
                                "slug": slug,
                                "session_id": nova,
                                "reason": "sessao-nova",
                                "at": int(time.time()),
                            },
                        )

                status_events, last_subagent_seq = subagent_status_events_since(
                    slug,
                    last_subagent_seq,
                )
                for status_event in status_events:
                    yield _subagent_sse(_public_subagent_status(status_event))

                session_reset_events, last_session_reset_seq = session_reset_events_since(
                    slug,
                    last_session_reset_seq,
                )
                for event_payload in session_reset_events:
                    yield _sse_json(
                        "session-reset",
                        {key: value for key, value in event_payload.items() if key != "seq"},
                    )

                if now - last_stall_scan >= _MESSAGES_STREAM_SUBAGENT_STALL_SCAN_S:
                    for status_event in mark_stalled_subagents(slug):
                        yield _subagent_sse(status_event)
                    _, last_subagent_seq = subagent_status_events_since(
                        slug,
                        last_subagent_seq,
                    )
                    last_stall_scan = now

                if now - last_heartbeat >= _MESSAGES_STREAM_HEARTBEAT_S:
                    yield _sse_json("heartbeat", {"ts": int(time.time())})
                    last_heartbeat = now

                await asyncio.sleep(_MESSAGES_STREAM_POLL_S)
        except asyncio.CancelledError:
            raise
        finally:
            log.debug("messages stream encerrado para agent=%s session_id=%s", slug, resolved_session_id)

    return EventSourceResponse(
        _message_stream(),
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def _operacao_em_curso(slug: str) -> bool:
    op = operacao_conversa.estado(slug)
    return op is not None and op.fase in operacao_conversa.EM_CURSO


_CLEAR_RENAME_POLL_S = 0.5
_CLEAR_RENAME_TIMEOUT_S = 20.0
_CLEAR_COMMAND_RE = re.compile(r"^\s*/clear(?:[ \t]+(?P<nome>[^\r\n]*?))?\s*$")


def _nome_apos_clear(texto: str, nome_do_agente: str) -> str | None:
    """O nome que a conversa nova recebe depois de um `/clear [título]`.

    Sempre o do agente. O `<título>` do `/clear` o CC nativo já grava na
    conversa que SAI (medido na F1 das conversas, 01/10) — repetir o título na
    nova, como fazia o `1cdb553`, deixava as duas com o mesmo nome e a nova sem
    o do agente, que é o que o rodapé do card (`session_name`) mostra.
    """
    if _CLEAR_COMMAND_RE.match(texto) is None:
        return None
    return nome_do_agente


async def _rename_apos_clear(
    db: GrupoBorgesDB, agent: dict, agent_name: str,
    session_antes: str | None, banco_antes: str | None,
) -> None:
    """Reaplica `/rename` quando aparece um novo ID após o `/clear`."""
    deadline = time.monotonic() + _CLEAR_RENAME_TIMEOUT_S
    while time.monotonic() < deadline:
        await asyncio.sleep(_CLEAR_RENAME_POLL_S)
        runtime = await claude_runtime.runtime_for_agent(agent)
        atual = runtime.session_id if runtime is not None else None
        if atual is None:
            do_banco = await db.latest_jsonl_session_id(agent["slug"])
            if do_banco != banco_antes:
                atual = operacao_conversa.corrigir_atual(agent["slug"], do_banco)
        if atual is not None and atual != session_antes:
            await tmux_driver.send_message(agent["tmux_session"], f"/rename {agent_name}")
            return
    log.warning(
        "clear-rename: sessão nova não apareceu para %s em %.0fs",
        agent["slug"], _CLEAR_RENAME_TIMEOUT_S,
    )


_INPUT_TTL_S = 3600
_INPUT_LIMITE = 4096


class _TentativaInput(NamedTuple):
    inicio: float
    tarefa: asyncio.Task[InputResponse | HTTPException]


@router.post("/{slug}/input", response_model=InputResponse)
async def send_agent_input(
    slug: str, payload: InputRequest, request: Request
) -> InputResponse:
    """Envia `payload.text` ao executor ativo do agente.

    - 404 quando agente não existe
    - 422 (Pydantic) em text vazio/>8KB ou idempotency_key vazio/>128
    - 409 `agent_pane_unavailable` quando send_message=False (pane fora do
      CLI esperado — guard do tmux_driver, ex: user trocou window)
    - 200 + `tmux_delivered=True` no caminho feliz, mantido por compatibilidade
      do painel.
    - `event_boundary_id` é o maior task_events.id observado imediatamente antes
      da primeira operação que pode entregar o texto. Essa ordem causal impede
      que um evento gerado pelo próprio envio fique abaixo da fronteira.
    - `/clear [nome]` arma `_rename_apos_clear` em background: a resposta não
      espera a sessão nova nascer, e a nova recebe sempre o nome do agente.
    """
    state = request.app.state
    if not hasattr(state, "tentativas_input"):
        state.tentativas_input = {}
    tentativas: dict[tuple[str, str], _TentativaInput] = state.tentativas_input
    chave = (slug, payload.idempotency_key)

    async def executar() -> InputResponse | HTTPException:
        try:
            return await _entregar_input(slug, payload, request)
        except HTTPException as exc:
            # Só a recusa comprovada libera a retentativa automática do composer.
            if isinstance(exc.detail, dict) and exc.detail.get("safe_to_resend") is True:
                del tentativas[chave]
            return HTTPException(exc.status_code, exc.detail, exc.headers)
        except Exception:
            log.exception("Erro durante a entrega de /input para %s", slug)
            return HTTPException(500, "entrega_incerta")

    # No loop da API, reservar antes do primeiro await inclui POSTs simultâneos.
    agora = time.monotonic()
    for k, (inicio, tarefa) in list(tentativas.items()):
        if agora - inicio >= _INPUT_TTL_S and tarefa.done():
            del tentativas[k]
    if chave not in tentativas:
        if len(tentativas) >= _INPUT_LIMITE:
            antiga = next((k for k, t in tentativas.items() if t.tarefa.done()), None)
            if antiga is None:
                raise HTTPException(503, "limite_de_envios_em_curso")
            del tentativas[antiga]
        tentativas[chave] = _TentativaInput(agora, asyncio.create_task(executar()))

    # Perder a conexão não cancela a entrega compartilhada. Não guardar traceback.
    resultado = await asyncio.shield(tentativas[chave].tarefa)
    if isinstance(resultado, HTTPException):
        raise HTTPException(resultado.status_code, resultado.detail, resultado.headers)
    return resultado


async def _entregar_input(slug: str, payload: InputRequest, request: Request) -> InputResponse:
    agent = await _get_agent_or_404(request, slug)
    db: GrupoBorgesDB = request.app.state.db
    event_boundary_id = await db.max_event_id()
    reason = (
        "troca_de_conversa_em_curso" if _operacao_em_curso(slug)
        else "recarga_mcp_em_curso" if slug in operacao_conversa.recarregando_mcp
        else None
    )
    if reason is not None:
        await asyncio.to_thread(
            tmux_driver._anota_tentativa, agent["tmux_session"], "recusado", reason,
        )
        raise HTTPException(
            status_code=409,
            detail={
                "code": "agent_pane_unavailable",
                "delivery_outcome": "refused",
                "reason": reason,
                "safe_to_resend": True,
                "event_boundary_id": event_boundary_id,
            },
        )
    prefixo = {"stt": "🎙 ", "voz": "🗣 "}.get(payload.origin, "")
    delivered_text = f"{prefixo}{payload.text}"
    if payload.origin == "text":
        cadastro = next((entry for entry in request.app.state.agents_config.get("agents", [])
                         if entry.get("slug") == slug), {})
        try:
            delivered_text = await asyncio.to_thread(
                expandir_encerrar, delivered_text, agent["workspace_path"],
                cadastro.get("encerrar_adendo_path"),
            )
        except (OSError, UnicodeError) as exc:
            raise HTTPException(status_code=409, detail="encerrar_ritual_indisponivel") from exc
    delivery_id = str(uuid.uuid4())
    input_origin = _InputOrigin(meta={
        "delivery_id": delivery_id,
        **({"kind": "stt", "raw_text": delivered_text} if prefixo else {}),
    })
    texto_claude = payload.origin == "text" and (agent.get("cli_default") or "claude_code") == "claude_code"
    nome_apos_clear = (
        _nome_apos_clear(payload.text, agent["name"]) if texto_claude else None
    )
    runtime = await claude_runtime.runtime_for_agent(agent) if nome_apos_clear else None
    banco_antes = await db.latest_jsonl_session_id(slug) if nome_apos_clear else None
    confirmada = runtime.session_id if runtime is not None else None
    session_antes = confirmada or operacao_conversa.corrigir_atual(slug, banco_antes)
    result = await _send_tmux_result_or_409(
        agent["tmux_session"],
        delivered_text,
        limpar_campo=payload.limpar_campo,
        input_origin=input_origin,
        db=db,
        agent_slug=slug,
    )
    if not result.delivered:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "agent_pane_unavailable",
                "delivery_outcome": result.outcome,
                "reason": result.reason,
                "safe_to_resend": result.safe_to_resend,
                "delivery_id": delivery_id,
                "event_boundary_id": event_boundary_id,
            },
        )
    if nome_apos_clear:
        asyncio.create_task(
            _rename_apos_clear(db, agent, nome_apos_clear, session_antes, banco_antes)
        )

    return InputResponse(
        tmux_delivered=True,
        sent_at=int(time.time()),
        event_boundary_id=event_boundary_id,
        delivery_id=delivery_id,
    )


_VOICE_ALLOWED_MIMES = {"audio/ogg", "audio/webm", "audio/mp4", "audio/mpeg", "audio/wav"}
_VOICE_MAX_BYTES = 10 * 1024 * 1024  # 10MB
# Piso de duração. Um toque que abre e fecha o microfone produz ~43ms de
# nada (medido em 20/08): a OpenAI recusa com 400, o fallback local queima
# 22s e volta vazio. E áudio curto que passa não volta vazio — volta
# INVENTADO: 500ms de ruído fraco devolveram "Arkadaşlar," em bancada,
# com `language=pt` no pedido. Barrar aqui é mais barato que explicar
# depois por que a fala do Rica virou turco.
_VOICE_MIN_DURATION_MS = 400
def _resolve_stt_script() -> str:
    """Resolve o script de STT nos dois ambientes sem depender de .env.

    Override explícito via GB_STT_SCRIPT (convenção GB_* do projeto); senão
    tenta os caminhos conhecidos por host (Oracle usa ~/.claude/scripts;
    tropa usa o skill em ze-shared). Um hardcode único quebraria o outro host.
    """
    override = os.environ.get("GB_STT_SCRIPT")
    if override:
        return override
    candidates = [
        Path.home() / ".claude" / "scripts" / "stt-openai.sh",  # Oracle (casa nova)
        Path("/home/clawd/repos/ze_claude/ze-shared/.claude/skills/voz/scripts/stt-openai.sh"),  # Hostinger (tropa)
    ]
    return next(
        (str(candidate) for candidate in candidates if candidate.exists()),
        str(candidates[0]),
    )


_VOICE_STT_SCRIPT = _resolve_stt_script()
_VOICE_STT_TIMEOUT_S = 30
# Fala AO VIVO (F3) — outro caminho, não outro modelo do mesmo caminho. O de
# cima recebe arquivo fechado e devolve texto no fim; este cunha um bilhete
# curto e sai de cena, porque o áudio vai do NAVEGADOR direto pro fornecedor.
# Por isso este back continua sem WebSocket nenhum.
#
# `gpt-live-transcribe` medido em 20/08 contra `gpt-realtime-whisper`: mesmo
# preço, mesma latência, e este acerta a pontuação em pt-BR que o outro come.
# A taxa é 24000 cravada — a API recusa 16k e 48k com "expected <= 24000".
_LIVE_STT_MODEL = "gpt-live-transcribe"
_LIVE_STT_RATE = 24_000
_LIVE_STT_MINT_URL = "https://api.openai.com/v1/realtime/client_secrets"
_LIVE_STT_MINT_TIMEOUT_S = 10.0
_LIVE_STT_KEY_FILE = Path.home() / ".claude" / "secrets" / "openai-api-key.txt"
_VOICE_MIME_SUFFIX = {
    "audio/ogg": ".oga",
    "audio/webm": ".webm",
    "audio/mp4": ".m4a",
    "audio/mpeg": ".mp3",
}
_VOICE_AUDIO_PROBE_TIMEOUT_S = 5
_VOICE_LOG_TAIL_CHARS = 8 * 1024
_IMAGE_ALLOWED_MIMES = {"image/jpeg", "image/png", "image/webp"}
# HEIC/HEIF entram SÓ pela `/file`, que converte na gravação. Fora de
# `_IMAGE_ALLOWED_MIMES` de propósito: a `/image` do v1 não converte e gravaria
# um arquivo que o leitor de imagem do agente não abre.
_IMAGE_HEIF_MIMES = {
    "image/heic",
    "image/heif",
    "image/heic-sequence",
    "image/heif-sequence",
}
# Tag 274 do EXIF. Número cru e não `ExifTags.Base.Orientation` para não pagar o
# import do Pillow no boot — ele só entra quando uma imagem realmente chega.
_EXIF_ORIENTATION = 274
_IMAGE_MAX_BYTES = 10 * 1024 * 1024  # 10MB
_IMAGEM_LATERAL_LADO_MAXIMO = 1568
_IMAGEM_LATERAL_LIMITE_BYTES = 5 * 1024 * 1024 // 2  # 2,5 MiB
_IMAGE_MIME_SUFFIX = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
_GIF_ASSINATURAS = (b"GIF87a", b"GIF89a")
# 50MB e nao 100. O teto nao e sobre o que o disco aguenta: o Next BUFFERIZA o
# corpo inteiro em memoria para fazer o proxy do `/api/*`, com limite POR
# REQUISICAO. Esta VPS tem 7GB, ja travou por consumo, e dois uploads
# simultaneos de 100MB seriam 200MB so de buffer do proxy. O par deste numero
# mora em `apps/cockpit/next.config.ts` (`proxyClientMaxBodySize: '60mb'`), e a
# folga de 10MB cobre as bordas e a legenda do multipart.
#
# Os tres numeros — backend, proxy e validacao do cliente em `lib/anexo.ts` —
# andam juntos. Desalinhar e o bug de 04/08 com outra roupa: a tela prometendo
# um tamanho que o transporte nao entrega.
_VIDEO_MAX_BYTES = 50 * 1024 * 1024  # 50MB
_VIDEO_MIME_SUFFIX = {
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}
_DOCUMENT_MAX_BYTES = 25 * 1024 * 1024  # 25MB
_DOCUMENT_MIME_SUFFIX = {
    "application/pdf": ".pdf",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "application/json": ".json",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
}
# Espelho de leitura das três tabelas de escrita: o que a `POST /file` sabe
# GRAVAR é exatamente o que a `GET /file/{nome}` sabe SERVIR, sem lista paralela
# para desandar. Fechada de propósito — o `guess_type` que o Starlette usa
# quando `media_type` é None ADIVINHA, e adivinhar `text/html` num arquivo
# servido sob o domínio do cockpit é script rodando com a origem dele.
_UPLOAD_MIME_BY_SUFFIX = {
    ext: mime
    for tabela in (_IMAGE_MIME_SUFFIX, _VIDEO_MIME_SUFFIX, _DOCUMENT_MIME_SUFFIX)
    for mime, ext in tabela.items()
}
_UPLOAD_MIME_BY_SUFFIX[".gif"] = "image/gif"
# Teto de leitura por chunk: corta upload gigante antes de materializar na RAM.
_UPLOAD_READ_CHUNK_BYTES = 1024 * 1024
# Quantas normalizações de imagem podem ocupar o pool de threads ao mesmo tempo.
# Dois porque a VPS tem 2 vCPU; o raciocínio completo está no uso, em `post_agent_file`.
_SEMAFORO_IMAGEM = asyncio.Semaphore(2)
_AGENT_UPLOADS_BASE = Path(__file__).resolve().parents[1] / "uploads" / "agents"


def _voice_log_tail(value: str | bytes | None) -> str:
    """Bound subprocess diagnostics while retaining the most recent cause."""
    if isinstance(value, bytes):
        text = value.decode(errors="replace")
    else:
        text = value or ""
    text = text.strip()
    if len(text) <= _VOICE_LOG_TAIL_CHARS:
        return text
    return f"<truncated>...{text[-_VOICE_LOG_TAIL_CHARS:]}"


def _probe_audio_duration_ms(path: str) -> int | None:
    """Return media duration from ffprobe without making STT depend on it.

    MediaRecorder WebM may not finalize ``format.duration``. Keep that cheap
    header lookup as the fast path, then decode frames only when it is absent.
    Both probes share one deadline so instrumentation cannot extend its budget.
    """
    deadline = time.monotonic() + _VOICE_AUDIO_PROBE_TIMEOUT_S

    def run_ffprobe(*args: str) -> subprocess.CompletedProcess[str]:
        remaining_s = deadline - time.monotonic()
        if remaining_s <= 0:
            raise subprocess.TimeoutExpired(cmd=["ffprobe", *args, path], timeout=0)
        return subprocess.run(
            ["ffprobe", "-v", "error", *args, path],
            capture_output=True,
            timeout=remaining_s,
            text=True,
            errors="replace",
        )

    try:
        result = run_ffprobe(
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        voice_log.warning("voice_audio_probe_failed error=%r", exc)
        return None

    if result.returncode != 0:
        voice_log.warning(
            "voice_audio_probe_failed exit_code=%d stderr=%r",
            result.returncode,
            _voice_log_tail(result.stderr),
        )
        return None

    raw_duration = (result.stdout or "").strip()
    try:
        duration_seconds = float(raw_duration)
        if not 0 <= duration_seconds < float("inf"):
            raise ValueError("duration must be finite and non-negative")
        return round(duration_seconds * 1000)
    except (OverflowError, ValueError):
        if raw_duration not in {"", "N/A"}:
            voice_log.warning(
                "voice_audio_probe_failed invalid_duration=%r",
                raw_duration,
            )
            return None

    try:
        result = run_ffprobe(
            "-select_streams",
            "a:0",
            "-show_frames",
            "-show_entries",
            "frame=pts_time,duration_time",
            "-of",
            "csv=p=0",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        voice_log.warning("voice_audio_probe_failed error=%r", exc)
        return None

    if result.returncode != 0:
        voice_log.warning(
            "voice_audio_probe_failed exit_code=%d stderr=%r",
            result.returncode,
            _voice_log_tail(result.stderr),
        )
        return None

    first_pts: float | None = None
    last_end: float | None = None
    for line in (result.stdout or "").splitlines():
        values = line.split(",")
        try:
            pts = float(values[0])
            frame_duration = float(values[1]) if len(values) > 1 else 0.0
            if (
                not 0 <= frame_duration < float("inf")
                or not abs(pts) < float("inf")
            ):
                continue
        except (IndexError, OverflowError, ValueError):
            continue
        first_pts = pts if first_pts is None else min(first_pts, pts)
        frame_end = pts + frame_duration
        last_end = frame_end if last_end is None else max(last_end, frame_end)

    if first_pts is not None and last_end is not None and last_end >= first_pts:
        return round((last_end - first_pts) * 1000)

    voice_log.warning(
        "voice_audio_probe_failed invalid_duration=%r",
        raw_duration,
    )
    return None


# Brands ISO-BMFF de imagem HEIF, lidas de `pillow_heif.misc.get_file_mimetype`
# (que é quem o `is_supported` da lib consulta) — não de tabela de blog.
#
# A brand é o que separa HEIC de MP4: os dois abrem com `ftyp` no offset 4, e
# sniffar só o `ftyp` mandaria todo vídeo pela porta da imagem. `avif` fica de
# fora de propósito: o Pillow já o lê sozinho, mas ele não está nos formatos
# aceitos e entrar aqui seria feature que ninguém pediu.
_IMAGE_HEIF_BRANDS = {
    b"heic", b"heix", b"heim", b"heis",  # imagem parada
    b"hevc", b"hevx", b"hevm", b"hevs",  # sequência (Live Photo) — vale o 1º quadro
    b"mif1", b"msf1",  # HEIF genérico
}


def _sniff_agent_image_type(data: bytes) -> str | None:
    """Extensão canônica do que os BYTES são — nunca do que o cliente declarou."""
    if len(data) < 12:
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[4:8] == b"ftyp" and data[8:12] in _IMAGE_HEIF_BRANDS:
        return ".heic"
    return None


# Boxes ISO-BMFF que abrem um mp4/mov legítimo. `ftyp` cobre o caso moderno;
# os demais aparecem em .mov antigo gravado por câmera/QuickTime.
_MOVIE_LEADING_BOXES = {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}


def _agent_file_content_matches(kind: str, base_mime: str, data: bytes) -> bool:
    """Confere magic bytes onde o formato dá essa garantia de graça.

    Texto puro (txt/csv/md/json) não tem assinatura — aí mime + extensão bastam;
    inventar heurística de conteúdo ali só rejeitaria arquivo legítimo.
    """
    if kind == "image":
        # O CONTEÚDO manda, não o `content_type`. HEIC de verdade chega batizado
        # de `.jpg` pelo caminho iCloud/Arquivos com frequência, e recusá-lo por
        # divergir do mime declarado é recusar foto legítima com um motivo que
        # não diz nada a quem está do outro lado. A extensão gravada sai do
        # sniff, então o arquivo salvo nunca mente sobre os próprios bytes.
        return _sniff_agent_image_type(data) is not None
    if kind == "video":
        if base_mime == "video/webm":
            return data.startswith(b"\x1a\x45\xdf\xa3")
        return len(data) >= 8 and data[4:8] in _MOVIE_LEADING_BOXES
    if base_mime == "application/pdf":
        return data.startswith(b"%PDF")
    if base_mime in {
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }:
        return data.startswith(b"PK\x03\x04")
    return True


def _normaliza_imagem(content: bytes, *, para_lateral: bool = False) -> tuple[bytes, str]:
    """`(bytes a gravar, extensão)`. Aplica o EXIF Orientation nos PIXELS e
    converte HEIC em JPEG. Só imagem, só `/file`.

    A lateral aplica a orientação e reduz a foto antes da única gravação JPEG.
    As regras de custo e fallback abaixo descrevem o upload do agente principal.

    HEIC SEMPRE é convertido. O leitor de imagem do agente não abre `.heic`, e
    depender do Safari para converter no upload deixou de ser opção: as notas do
    Safari 27 beta registram a REMOÇÃO dessa conversão como correção, e o
    caminho "Arquivos"/iCloud nunca passou por ela. Convertendo aqui, o resto do
    sistema nunca fica sabendo que HEIC existiu.

    Por que na gravação e não na tela: o leitor de imagem do agente redimensiona
    o que passa de 2000px no lado maior, e a orientação se perde nesse caminho.
    Medido em 04/08 com par de controle — 1900px de lado maior chega orientado,
    2100px chega cru, mesma imagem e mesma tag. Foto de celular tem 3000px e
    mais, então cai sempre do lado errado. Corrigir no preview não resolveria: o
    agente lê o arquivo do disco, não a tela.

    Quem não tem tag, ou tem `1`, sai por aqui sem decodificar nada — `Image.open`
    é preguiçoso e só o cabeçalho é lido. É o caminho da esmagadora maioria
    (screenshot não carrega Orientation), e é o que mantém o custo de RAM honesto
    numa VPS de 7GB: só foto torta paga a decodificação.

    `in_place=True` para não pagar a cópia do bitmap. `quality=95` porque a doc
    do Pillow documenta `keep` como preset de `qtables`, NÃO como valor de
    `quality`, e não diz nada sobre imagem transposta — na dúvida, o número alto
    e explícito. O ICC vai junto: foto de iPhone é Display P3 e sem o perfil a
    cor desbota, que é defeito visível.

    Falha aqui não derruba o upload de JPEG/PNG/WebP: devolve os bytes originais
    e registra o porquê. Anexo torto que chega vale mais que anexo que não chega
    — mas em silêncio isso viraria bug descoberto por acidente daqui a um mês.

    **HEIC é a exceção, e virou 422.** Ali o original não serve de nada: gravado
    como `.heic`, o agente recebe um caminho que o leitor de imagem dele não
    abre, e a `GET /file/{nome}` devolve 404 porque `.heic` não está na tabela —
    tudo isso depois de um 200 que diz ao composer que deu certo. Anexo que não
    converte não é "anexo torto que chega": é anexo que ninguém consegue ler, e
    falhar alto é o único jeito honesto. Isso também mantém verdadeira a
    premissa que `main.py` documenta — a extensão gravada sai sempre da tabela.
    """
    from PIL import Image, ImageOps

    extensao = _sniff_agent_image_type(content) or ".jpg"
    heif = extensao == ".heic"
    if heif:
        import pillow_heif

        pillow_heif.register_heif_opener()

    try:
        with Image.open(io.BytesIO(content)) as imagem:
            if not (heif or para_lateral) and imagem.getexif().get(_EXIF_ORIENTATION) in (None, 1):
                return content, extensao
            formato = "JPEG" if heif or para_lateral else imagem.format
            if heif:
                # pillow_heif zera a tag 274 pra 1 no `_open` (evita dupla
                # rotação quando o container já vem com `irot`) e guarda o
                # valor real em `info["original_orientation"]` — sem repor
                # aqui, o exif_transpose abaixo roda contra uma tag que já
                # vale 1 e não gira pixel nenhum.
                orientacao_heif = imagem.info.get("original_orientation")
                if orientacao_heif:
                    imagem.getexif()[_EXIF_ORIENTATION] = orientacao_heif
            ImageOps.exif_transpose(imagem, in_place=True)
            destino = io.BytesIO()
            opcoes: dict[str, object] = {}
            # `exif_transpose` já removeu a Orientation de `info["exif"]`; o
            # resto (data, câmera, lente) é do Rica e continua no arquivo.
            if imagem.info.get("exif"):
                opcoes["exif"] = imagem.info["exif"]
            if imagem.info.get("icc_profile"):
                opcoes["icc_profile"] = imagem.info["icc_profile"]
            if para_lateral:
                fundo_modo = "L" if imagem.mode in ("L", "LA") else "RGB"
                if imagem.has_transparency_data:
                    imagem = imagem.convert("RGBA")
                elif imagem.mode == "I;16":
                    imagem = imagem.point(lambda pixel: pixel / 257).convert("L")
                elif imagem.mode not in ("RGB", "L", "CMYK"):
                    imagem = imagem.convert("RGB")
                limite = (_IMAGEM_LATERAL_LADO_MAXIMO, _IMAGEM_LATERAL_LADO_MAXIMO)
                imagem.thumbnail(limite, Image.Resampling.LANCZOS)
                if imagem.mode == "RGBA":
                    fundo = Image.new(fundo_modo, imagem.size, "white")
                    fundo.paste(imagem, mask=imagem)
                    imagem = fundo
                opcoes["optimize"] = True
            elif heif and imagem.mode not in ("RGB", "L"):
                # JPEG não tem canal alfa.
                imagem = imagem.convert("RGB")
            if formato == "JPEG":
                opcoes["quality"] = 85 if para_lateral else 95
            imagem.save(destino, format=formato, **opcoes)
            return destino.getvalue(), ".jpg" if heif or para_lateral else extensao
    except Exception as exc:  # noqa: BLE001
        if heif:
            log.warning(
                "HEIC não convertido, recusando o upload: %s: %s",
                type(exc).__name__,
                exc,
            )
            raise HTTPException(
                status_code=422,
                detail="não consegui converter esta foto (HEIC) — mande como JPEG",
            ) from exc
        if para_lateral:
            log.warning("imagem da lateral não convertida: %s: %s", type(exc).__name__, exc)
            raise HTTPException(status_code=422, detail="não consegui preparar esta foto para a lateral") from exc
        log.warning(
            "imagem %s não normalizada, gravando original: %s: %s",
            extensao,
            type(exc).__name__,
            exc,
        )
        return content, extensao


def _resolve_agent_file_kind(base_mime: str) -> tuple[str, str, int] | None:
    """`(kind, extensão do arquivo salvo, teto em bytes)` — None se mime não serve.

    Para imagem a extensão daqui é PROVISÓRIA: quem decide é `_normaliza_imagem`,
    lendo os bytes. O `content_type` de foto de iPhone mente com frequência.
    """
    if base_mime in _IMAGE_ALLOWED_MIMES or base_mime in _IMAGE_HEIF_MIMES:
        return "image", _IMAGE_MIME_SUFFIX.get(base_mime, ".jpg"), _IMAGE_MAX_BYTES
    if base_mime in _VIDEO_MIME_SUFFIX:
        return "video", _VIDEO_MIME_SUFFIX[base_mime], _VIDEO_MAX_BYTES
    if base_mime in _DOCUMENT_MIME_SUFFIX:
        return "document", _DOCUMENT_MIME_SUFFIX[base_mime], _DOCUMENT_MAX_BYTES
    return None


async def _read_upload_within(file: UploadFile, max_bytes: int) -> bytes | None:
    """Lê o upload inteiro, ou None se ele passar do teto.

    Em chunks porque o teto de vídeo é 50MB: `read()` cego materializaria
    qualquer tamanho na RAM antes de a validação ter chance de recusar.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_READ_CHUNK_BYTES)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)


_UNSAFE_FILENAME_CHARS = re.compile(r"[^\w.\- ]", re.UNICODE)


def _sanitize_upload_filename(raw: str | None, *, fallback: str) -> str:
    """Nome original só pra exibir/relatar — nunca vira caminho em disco.

    Descarta diretório do cliente (Windows manda o path inteiro) e tudo que não
    seja letra/dígito/`.`/`-`/espaço, o que de quebra elimina quebra de linha —
    senão um nome forjado injetaria linha própria no prompt do agente.
    """
    base = re.split(r"[\\/]", raw or "")[-1].strip()
    return _UNSAFE_FILENAME_CHARS.sub("_", base).strip("._ ")[:120] or fallback


def _agent_file_message(
    kind: str, absolute_path: Path, original_name: str, caption_text: str
) -> str:
    if kind == "image":
        # Path SEMPRE em nova linha — ver comentário em post_agent_image.
        text = f"Imagem enviada via cockpit:\n{absolute_path}"
    elif kind == "video":
        text = (
            f"Vídeo enviado via cockpit:\n{absolute_path}\n"
            f"Nome original: {original_name}\n"
            "Não há visão de vídeo nativa: pra ver o conteúdo, extraia frames "
            "com ffmpeg (já instalado na VPS)."
        )
    else:
        text = (
            f"Arquivo enviado via cockpit:\n{absolute_path}\n"
            f"Nome original: {original_name}"
        )
    if caption_text:
        text = f"{text}\nCaption: {caption_text}"
    return text


async def _transcribe_agent_audio(slug: str, audio: UploadFile) -> tuple[str, int]:
    base_mime = (audio.content_type or "").split(";")[0].strip()
    if base_mime not in _VOICE_ALLOWED_MIMES:
        raise HTTPException(
            status_code=422, detail=f"mime não suportado: {audio.content_type}"
        )

    content = await audio.read()
    if len(content) > _VOICE_MAX_BYTES:
        raise HTTPException(status_code=422, detail="audio maior que 10MB")

    started_at = time.monotonic()
    # stt-openai.sh só converte via ffmpeg extensões não reconhecidas (.oga, .opus…).
    # .webm vai direto pra OpenAI mas alguns encodings de browser falham. Salvar sempre
    # como .oga força a conversão mp3 e resolve webm/mp4/ogg de uma vez.
    suffix = ".oga"
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    tmp_path = tmp.name
    audio_duration_ms: int | None = None
    try:
        tmp.write(content)
        tmp.close()

        audio_duration_ms = await asyncio.to_thread(_probe_audio_duration_ms, tmp_path)
        # Duração ausente não bloqueia: WebM do MediaRecorder às vezes não
        # finaliza o header, e recusar por falta de medida calaria gravação boa.
        if audio_duration_ms is not None and audio_duration_ms < _VOICE_MIN_DURATION_MS:
            voice_log.info(
                "voice_stt_too_short slug=%s filename=%r mime=%s size_bytes=%d "
                "audio_duration_ms=%d floor_ms=%d",
                slug,
                audio.filename,
                base_mime,
                len(content),
                audio_duration_ms,
                _VOICE_MIN_DURATION_MS,
            )
            raise HTTPException(status_code=422, detail="audio_curto_demais")
        voice_log.info(
            "voice_stt_started slug=%s filename=%r mime=%s size_bytes=%d "
            "audio_duration_ms=%s script=%s",
            slug,
            audio.filename,
            base_mime,
            len(content),
            audio_duration_ms,
            _VOICE_STT_SCRIPT,
        )

        stt_started_at = time.monotonic()
        try:
            result = await asyncio.to_thread(
                subprocess.run,
                [_VOICE_STT_SCRIPT, tmp_path],
                capture_output=True,
                timeout=_VOICE_STT_TIMEOUT_S,
                text=True,
                errors="replace",
            )
        except subprocess.TimeoutExpired as e:
            now = time.monotonic()
            elapsed_ms = int((now - started_at) * 1000)
            stt_duration_ms = int((now - stt_started_at) * 1000)
            voice_log.error(
                "voice_stt_timeout slug=%s filename=%r mime=%s size_bytes=%d "
                "audio_duration_ms=%s elapsed_ms=%d stt_duration_ms=%d "
                "timeout_s=%d stderr=%r",
                slug,
                audio.filename,
                base_mime,
                len(content),
                audio_duration_ms,
                elapsed_ms,
                stt_duration_ms,
                _VOICE_STT_TIMEOUT_S,
                _voice_log_tail(e.stderr),
            )
            raise HTTPException(status_code=504, detail="stt_timeout") from e
        except OSError as e:
            now = time.monotonic()
            elapsed_ms = int((now - started_at) * 1000)
            stt_duration_ms = int((now - stt_started_at) * 1000)
            voice_log.exception(
                "voice_stt_exec_failed slug=%s filename=%r mime=%s size_bytes=%d "
                "audio_duration_ms=%s elapsed_ms=%d stt_duration_ms=%d script=%s",
                slug,
                audio.filename,
                base_mime,
                len(content),
                audio_duration_ms,
                elapsed_ms,
                stt_duration_ms,
                _VOICE_STT_SCRIPT,
            )
            raise HTTPException(
                status_code=502,
                detail=f"stt_script_not_found: {_VOICE_STT_SCRIPT}",
            ) from e

        if result.returncode != 0:
            now = time.monotonic()
            elapsed_ms = int((now - started_at) * 1000)
            stt_duration_ms = int((now - stt_started_at) * 1000)
            voice_log.error(
                "voice_stt_failed slug=%s filename=%r mime=%s size_bytes=%d "
                "audio_duration_ms=%s elapsed_ms=%d stt_duration_ms=%d "
                "exit_code=%d stderr=%r",
                slug,
                audio.filename,
                base_mime,
                len(content),
                audio_duration_ms,
                elapsed_ms,
                stt_duration_ms,
                result.returncode,
                _voice_log_tail(result.stderr),
            )
            stderr_tail = (result.stderr or "").strip().splitlines()
            last = stderr_tail[-1] if stderr_tail else "unknown"
            raise HTTPException(status_code=502, detail=f"stt_failed: {last}")

        transcribed = (result.stdout or "").strip()
        if not transcribed:
            now = time.monotonic()
            elapsed_ms = int((now - started_at) * 1000)
            stt_duration_ms = int((now - stt_started_at) * 1000)
            voice_log.error(
                "voice_stt_empty slug=%s filename=%r mime=%s size_bytes=%d "
                "audio_duration_ms=%s elapsed_ms=%d stt_duration_ms=%d "
                "exit_code=%d stderr=%r",
                slug,
                audio.filename,
                base_mime,
                len(content),
                audio_duration_ms,
                elapsed_ms,
                stt_duration_ms,
                result.returncode,
                _voice_log_tail(result.stderr),
            )
            raise HTTPException(status_code=502, detail="stt_empty")

        voice_log.info(
            "voice_stt_succeeded slug=%s filename=%r mime=%s size_bytes=%d "
            "audio_duration_ms=%s elapsed_ms=%d stt_duration_ms=%d",
            slug,
            audio.filename,
            base_mime,
            len(content),
            audio_duration_ms,
            int((time.monotonic() - started_at) * 1000),
            int((time.monotonic() - stt_started_at) * 1000),
        )
        return transcribed, int((time.monotonic() - started_at) * 1000)
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


@router.post("/{slug}/transcription")
async def post_agent_transcription(
    slug: str, audio: UploadFile, request: Request
) -> dict[str, Any]:
    await _get_agent_or_404(request, slug)
    text, duration_ms = await _transcribe_agent_audio(slug, audio)
    return {"text": text, "duration_ms": duration_ms}


def _live_stt_key(request: Request) -> str:
    """Mesma precedência do `stt-openai.sh` que a rota de cima já executa: env
    primeiro, arquivo do cofre depois. Sem isso a chave existiria em dois
    lugares e girar uma deixaria a outra viva."""
    settings = getattr(request.app.state, "settings", None)
    from_env = (getattr(settings, "openai_api_key", "") or "").strip()
    if from_env:
        return from_env
    try:
        return _LIVE_STT_KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


@router.post("/{slug}/transcription/live-token")
async def post_agent_live_transcription_token(
    slug: str, request: Request
) -> dict[str, Any]:
    """Cunha o bilhete de curta duração que o navegador usa pra abrir o canal
    de fala ao vivo direto na OpenAI.

    A chave permanente não sai daqui: o navegador recebe só o `ek_...`, que
    morre sozinho. Quem falha aqui não quebra a voz — o composer cai no
    caminho de arquivo, que é o de sempre —, então o 503 é informação, não
    incidente.
    """
    await _get_agent_or_404(request, slug)
    settings = getattr(request.app.state, "settings", None)
    if getattr(settings, "local_live_stt", False):
        # Ambos os fronts de voz já tratam bilhete indisponível: o composer
        # sobe a gravação e a conversa sobe o WAV completo captado pelo VAD.
        # Recusar ANTES de resolver a chave impede rede/segredo neste opt-in.
        raise HTTPException(status_code=503, detail="stt_local_por_arquivo")
    key = _live_stt_key(request)
    if not key:
        raise HTTPException(status_code=503, detail="sem chave OpenAI para a fala ao vivo")

    corpo = {
        "session": {
            "type": "transcription",
            "audio": {
                "input": {
                    "format": {"type": "audio/pcm", "rate": _LIVE_STT_RATE},
                    "transcription": {"model": _LIVE_STT_MODEL, "language": "pt"},
                }
            },
        }
    }
    try:
        async with httpx.AsyncClient(timeout=_LIVE_STT_MINT_TIMEOUT_S) as client:
            resposta = await client.post(
                _LIVE_STT_MINT_URL,
                headers={"Authorization": f"Bearer {key}"},
                json=corpo,
            )
    except httpx.HTTPError as erro:
        raise HTTPException(status_code=503, detail=f"fala ao vivo indisponível: {erro}") from erro

    if resposta.status_code != 200:
        # O texto do fornecedor entra no detail porque ele diz a causa real
        # (modelo desconhecido, cota, chave girada) e sem isso o front só
        # saberia "deu errado". A chave não aparece na resposta dele.
        raise HTTPException(
            status_code=503,
            detail=f"a OpenAI recusou o bilhete ({resposta.status_code}): {resposta.text[:300]}",
        )

    dados = resposta.json()
    return {
        "token": dados["value"],
        "expires_at": dados["expires_at"],
        "model": _LIVE_STT_MODEL,
        "rate": _LIVE_STT_RATE,
    }


@router.post("/{slug}/voice", dependencies=_FORA_DA_RECARGA)
async def post_agent_voice(
    slug: str, audio: UploadFile, request: Request
) -> dict[str, Any]:
    """Upload áudio → STT → envia transcrito, preservado para o cockpit v1."""
    agent = await _get_agent_or_404(request, slug)
    db: GrupoBorgesDB = request.app.state.db
    event_boundary_id = await db.max_event_id()
    transcribed, duration_ms = await _transcribe_agent_audio(slug, audio)

    falado = f"🎙 {transcribed}"
    input_origin = _InputOrigin(meta={"kind": "stt", "raw_text": falado})
    delivered = await _send_tmux_or_409(
        agent["tmux_session"],
        falado,
        input_origin=input_origin,
        db=db,
        agent_slug=slug,
    )
    return {
        "transcribed": transcribed,
        "tmux_delivered": delivered,
        "duration_ms": duration_ms,
        "event_boundary_id": event_boundary_id,
    }


@router.post("/{slug}/image", dependencies=_FORA_DA_RECARGA)
async def post_agent_image(
    slug: str,
    file: UploadFile,
    request: Request,
    caption: str | None = Form(default=None),
) -> dict[str, Any]:
    """Upload imagem → salva permanente → envia path absoluto via send-keys.

    - 404 quando agente não existe
    - 422 quando mime não suportado, tamanho > 10MB ou bytes não são imagem real
    - 200 + {path, tmux_delivered, duration_ms} no caminho feliz
    """
    agent = await _get_agent_or_404(request, slug)

    base_mime = (file.content_type or "").split(";")[0].strip()
    if base_mime not in _IMAGE_ALLOWED_MIMES:
        raise HTTPException(
            status_code=422, detail=f"mime não suportado: {file.content_type}"
        )

    content = await file.read()
    if len(content) > _IMAGE_MAX_BYTES:
        raise HTTPException(status_code=422, detail="imagem maior que 10MB")

    ext = _IMAGE_MIME_SUFFIX[base_mime]
    sniffed_ext = _sniff_agent_image_type(content)
    if sniffed_ext is None or sniffed_ext != ext:
        raise HTTPException(status_code=422, detail="arquivo não é imagem válida")

    started_at = time.monotonic()
    filename = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:12]}{ext}"
    dest_dir = _AGENT_UPLOADS_BASE / slug
    absolute_path = dest_dir / filename

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(absolute_path.write_bytes, content)
    except OSError as exc:
        log.error("Erro ao salvar imagem do agente %s em %s: %s", slug, absolute_path, exc)
        raise HTTPException(status_code=500, detail="erro interno ao salvar imagem") from exc

    caption_text = (caption or "").strip()
    # Path SEMPRE em nova linha, por legibilidade. Multi-linha NÃO impede o
    # auto-detect: o CC anexa a imagem e troca o path por `[Image #N]` no input
    # de qualquer jeito (medido 08/08 no pane do Felipe). Quem confirma a
    # colagem tem que contar com o path sumindo — ver `_snapshot_contains_payload`.
    # Nome no cabeçalho NÃO resolve o feed: medido 08/08 22:22, o CC come a
    # linha inteira que cita a imagem, e com o nome ali sobrou só
    # `[Image #4]Caption: …`. Quem acha o arquivo é a linha `[Image: source:]`
    # que ele grava depois — o front lê de lá (anexo-imagem.ts).
    text = f"Imagem enviada via cockpit:\n{absolute_path}"
    if caption_text:
        text = f"{text}\nCaption: {caption_text}"

    delivered = await _send_tmux_or_409(agent["tmux_session"], text)
    duration_ms = int((time.monotonic() - started_at) * 1000)
    log.info("agent %s: imagem salva %s", slug, absolute_path)
    return {
        "path": str(absolute_path),
        "tmux_delivered": delivered,
        "duration_ms": duration_ms,
    }


@router.post("/{slug}/file", dependencies=_FORA_DA_RECARGA)
async def post_agent_file(
    slug: str,
    file: UploadFile,
    request: Request,
    caption: str | None = Form(default=None),
) -> dict[str, Any]:
    """Upload imagem/vídeo/documento → salva permanente → path via send-keys.

    Irmã da `/image`, que segue existindo intacta porque o cockpit v1 depende
    dela. O composer do v2 chama só esta — inclusive para imagem.

    - 404 quando agente não existe
    - 409 quando a sessão tmux está indisponível (`_send_tmux_or_409`)
    - 422 quando mime não suportado, tamanho acima do teto do tipo, ou bytes
      que não correspondem ao mime declarado
    - 200 + {path, kind, filename, size, tmux_delivered, duration_ms}

    Tetos por tipo: imagem 10MB, documento 25MB, vídeo 50MB. O arquivo é salvo
    com nome gerado (`timestamp-uuid.ext`); o nome original vai só na resposta e
    no texto entregue ao agente.
    """
    return await _salvar_anexo(slug, file, request, caption)


@router.post("/{slug}/file/lateral")
async def post_agent_lateral_file(slug: str, file: UploadFile, request: Request) -> dict[str, Any]:
    """Grava a foto da lateral sem entregar ao tmux."""
    return await _salvar_anexo(slug, file, request, so_salvar=True)


async def _salvar_anexo(
    slug: str, file: UploadFile, request: Request, caption: str | None = None, *, so_salvar: bool = False,
) -> dict[str, Any]:
    started_at = time.monotonic()
    agent = await _get_agent_or_404(request, slug)

    base_mime = (file.content_type or "").split(";")[0].strip()
    gif_lateral = so_salvar and base_mime == "image/gif"
    resolved = ("image", ".gif", _IMAGE_MAX_BYTES) if gif_lateral else _resolve_agent_file_kind(base_mime)
    if resolved is None:
        raise HTTPException(
            status_code=422, detail=f"mime não suportado: {file.content_type}"
        )
    kind, ext, max_bytes = resolved
    if so_salvar and kind != "image":
        raise HTTPException(status_code=422, detail="a conversa lateral aceita apenas fotos")

    content = await _read_upload_within(file, max_bytes)
    if content is None:
        raise HTTPException(
            status_code=422,
            detail=f"{kind} maior que {max_bytes // (1024 * 1024)}MB",
        )
    valido = content.startswith(_GIF_ASSINATURAS) if gif_lateral else _agent_file_content_matches(kind, base_mime, content)
    if not valido:
        raise HTTPException(
            status_code=422, detail=f"conteúdo não corresponde ao mime {base_mime}"
        )

    if kind == "image":
        # Em thread: decodificar e reencodar é CPU, e o event loop não pode
        # parar por causa disso. A `/image` continua intacta — é do v1.
        # A extensão sai daqui e não do mime declarado: HEIC entra e sai `.jpg`.
        #
        # O semáforo é o que impede a thread de CPU de estrangular todo o resto.
        # `asyncio.to_thread` usa o executor DEFAULT do loop, que nesta VPS tem
        # `min(32, 2+4) = 6` workers — e `db/store.py` faz TODA query de SQLite
        # pelo mesmo pool. Medido aqui com HEIC de 12MP (foto de iPhone típica):
        # até 5 conversões simultâneas a latência de um `to_thread` trivial fica
        # abaixo de 4ms; na 6ª ela vai a ~4s, ou seja, a API inteira congela,
        # incluindo os streams e o `_get_agent_or_404` desta própria rota. Não é
        # degradação gradual, é precipício — e o pool ainda é dividido com o
        # sweep de worktrees, então o teto real é menor que 6. Dois de cada vez
        # são os 2 vCPU da máquina.
        async with _SEMAFORO_IMAGEM:
            content, ext = await asyncio.to_thread(_normaliza_imagem, content, para_lateral=so_salvar)
        if so_salvar and len(content) >= _IMAGEM_LATERAL_LIMITE_BYTES:
            raise HTTPException(status_code=422, detail="a foto da lateral precisa ficar abaixo de 2,5 MiB")

    stored_name = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:12]}{ext}"
    original_name = _sanitize_upload_filename(file.filename, fallback=stored_name)
    dest_dir = _AGENT_UPLOADS_BASE / slug
    absolute_path = dest_dir / stored_name

    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(absolute_path.write_bytes, content)
    except OSError as exc:
        log.error(
            "Erro ao salvar %s do agente %s em %s: %s", kind, slug, absolute_path, exc
        )
        raise HTTPException(
            status_code=500, detail="erro interno ao salvar arquivo"
        ) from exc

    log.info("agent %s: %s salvo %s", slug, kind, absolute_path)
    resultado: dict[str, Any] = {
        "path": str(absolute_path),
        "kind": kind,
        "filename": original_name,
        "size": len(content),
    }
    if not so_salvar:
        text = _agent_file_message(kind, absolute_path, original_name, (caption or "").strip())
        resultado["tmux_delivered"] = await _send_tmux_or_409(agent["tmux_session"], text)
        resultado["canal_entrega"] = tmux_driver.get_delivery_channel_state(agent["tmux_session"])
    resultado["duration_ms"] = int((time.monotonic() - started_at) * 1000)
    return resultado


@router.get("/{slug}/file/{filename}")
async def get_agent_file(slug: str, filename: str, request: Request) -> FileResponse:
    """Serve de volta um upload já gravado em `uploads/agents/<slug>/`.

    Existe porque o feed precisa MOSTRAR a imagem, e até aqui o upload era via de
    mão única: o arquivo era escrito em disco e o único vestígio na tela era o
    caminho absoluto em texto cru — o "código feio" que o Rica reclamou.

    - 404 quando o agente não existe, o arquivo não existe, ou a extensão não é
      uma das que a `POST /file` sabe gravar
    - 400 quando o nome resolve para fora do diretório do agente

    A guarda de travessia é própria e não confia na sanitização da ESCRITA: são
    duas portas diferentes, e a de leitura tem que se defender sozinha mesmo que
    um dia alguém grave um nome por outro caminho. `resolve()` antes de comparar
    é o que também mata symlink apontando para fora.
    """
    await _get_agent_or_404(request, slug)

    base = (_AGENT_UPLOADS_BASE / slug).resolve(strict=False)
    try:
        # O `resolve()` fica DENTRO do try junto com o `relative_to`: ele levanta
        # antes de qualquer guarda quando o nome tem byte nulo (`%00.png` dava
        # 500 com stack trace onde devia dar 400). `get_channel_attachment`, que
        # esta rota espelha, já cobria os dois — o espelho copiou a comparação e
        # deixou a resolução de fora.
        alvo = (base / filename).resolve(strict=False)
        alvo.relative_to(base)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="nome de arquivo inválido") from exc

    media_type = _UPLOAD_MIME_BY_SUFFIX.get(alvo.suffix.lower())
    if media_type is None or not alvo.is_file():
        raise HTTPException(status_code=404, detail="arquivo não existe")

    return FileResponse(
        path=str(alvo),
        media_type=media_type,
        filename=alvo.name,
        # `inline` porque o destino é um `<img>` no feed, não um download. O
        # default do Starlette é `attachment`.
        content_disposition_type="inline",
        headers={
            # O nome gravado é `timestamp-uuid.ext` e nunca é reescrito, então o
            # conteúdo é imutável de verdade. Sem isto o feed virtualizado
            # revalida a mesma foto a cada vez que o item volta à tela.
            "Cache-Control": "private, max-age=31536000, immutable",
            # Cinto e suspensório do `media_type` fechado: proíbe o navegador de
            # farejar o conteúdo e decidir por conta que aquilo é outra coisa.
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.post("/{slug}/model", dependencies=_FORA_DA_RECARGA, response_model=ModelChangeResponse, response_model_exclude_none=True)
async def change_agent_model(
    slug: str, payload: ModelChangeRequest, request: Request
) -> ModelChangeResponse:
    return await _change_agent_model(slug, payload, request)


async def _change_agent_model(
    slug: str, payload: ModelChangeRequest, request: Request, *, modelo_resolvido: str | None = None,
) -> ModelChangeResponse:
    """Troca modelo do agente.

    Dois caminhos por família (DS-69):

    **Claude Code** — troca em runtime via `/model <slug>`:
    - 422 (Pydantic) quando model fora do whitelist fable/opus/sonnet/haiku
    - 409 `agent_busy_wait` quando lifecycle=trabalhando sem force (27/09: nada
      vai ao tmux com turno em voo; o front espera o ocioso e reenvia)
    - 409 `{code: pergunta_motor_aberta}` quando a tela já tem a pergunta
      "Switch model?" com OUTRO destino
    - modelo pedido = statusline atual → nada é mandado, `ja_estava=True`
    - caminho feliz: envia `/model`, responde `1` só se VIR a pergunta com o
      destino pedido (`_conduz_troca`), confirma pela statusline e só então
      persiste state_model. runtime_switch=True.

    **codex-proxy (Tara)** — desfecho diferido: aqui o
    `/model` até trocaria em sessão viva, mas grava o campo `model` no
    `~/.claude/settings.json` GLOBAL e mudaria o padrão da frota. A escolha é
    persistida e o `subir-frota.sh subir_tara` a exporta em `ANTHROPIC_MODEL`.
    """
    agent = await _get_agent_or_404(request, slug)
    familia = _effective_model_family(agent) or "anthropic"
    if familia == "opencode":
        raise HTTPException(status_code=422, detail="model_not_supported_for_opencode")
    is_codex_proxy = familia == "codex-proxy"
    #: A família que grava e espera o boot, em vez de falar com o tmux.
    diferido = is_codex_proxy
    db: GrupoBorgesDB = request.app.state.db
    target = payload.model
    from_model = agent.get("state_model") or agent.get("model_default")

    # Allowlist por família: nunca aceitar slug de uma família em agente de
    # outra, e nunca aceitar slug que a família nenhuma reconhece.
    #
    # A do codex-proxy é o catálogo vivo do binário do proxy, não constante:
    # allowlist escrita à mão sobre catálogo de terceiro envelhece calada, e a
    # falha só aparece na hora em que o Rica clica.
    if is_codex_proxy and target not in proxy_catalog.listar_modelos():
        raise HTTPException(status_code=422, detail="model_not_allowed_for_codex_proxy")
    if not diferido and target not in _CHAT_MODEL_SLUGS:
        raise HTTPException(status_code=422, detail="model_not_allowed_for_claude_code")

    if diferido:
        # A Tara continua sendo configurada no próximo boot: a troca viva
        # contaminaria o settings global, e ela não tem daemon compartilhado
        # pra reabrir a sessão.
        await db.upsert_agent_state(slug, model=target)
        await db.insert_task_event(
            kind="agent.model_change",
            agent_slug=slug,
            payload={
                "from": from_model,
                "to": target,
                "actor": "cockpit",
                "confirmed": False,
                "runtime_switch": False,
            },
        )
        return ModelChangeResponse(
            tmux_delivered=False,
            state_persisted=True,
            confirmed=False,
            runtime_switch=False,
            model=target,
        )

    session = agent["tmux_session"]

    def confirma_modelo(tela: str | None, *, antes: str | None = None) -> bool:
        if modelo_resolvido is not None:
            return tmux_driver.parse_confirmed_model_from_pane(tela, before=antes) == modelo_resolvido
        return tmux_driver.parse_model_from_pane(tela) == target

    # Pergunta já aberta na tela: se é a deste pedido, responder É a troca; se é
    # de outro destino, quem decide é o Rica pela barra do chat, não este clique.
    excerpt, aberta = await _le_pergunta_motor(session)
    ja_respondida = False
    if aberta is not None:
        if not pergunta_e_do_pedido(aberta, "modelo", target):
            raise _recusa_pergunta_de_outro_destino(aberta)
        if not await tmux_driver.send_named_key(session, TECLA_DA_RESPOSTA["sim"]):
            return ModelChangeResponse(
                tmux_delivered=False,
                state_persisted=False,
                confirmed=False,
                runtime_switch=True,
                model=target,
                ja_estava=False,
                pergunta_respondida=False,
                pergunta_aberta=_pergunta_out(aberta),
            )
        ja_respondida = True
    elif confirma_modelo(excerpt):
        # A statusline já mostra o modelo pedido: nada a mandar. O banco segue
        # a tela — é o valor que a sessão prova estar rodando.
        await db.upsert_agent_state(slug, model=target)
        return ModelChangeResponse(
            tmux_delivered=False,
            state_persisted=True,
            confirmed=True,
            runtime_switch=True,
            model=target,
            ja_estava=True,
            pergunta_respondida=False,
        )
    elif _esta_ocupado(agent) and not payload.force:
        # Nada vai ao tmux com turno em voo: o front espera o ocioso e reenvia.
        raise HTTPException(status_code=409, detail="agent_busy_wait")

    # Sessão e modelo de antes do envio: o JSON só confirma quando VIRA o pedido.
    status_antes = await _load_cc_status(db, slug)
    destino = modelo_resolvido or motor_catalog.resolver_relato(target)
    sessao_viva = (
        status_antes.session_id
        if status_antes.sessao_confirmada and not status_antes.fell_back else None
    )
    ja_no_destino = _modelo_da_statusline(status_antes.payload) == destino

    envio = None if ja_respondida else await _manda_comando_de_motor(session, f"/model {target}")
    desfecho = _DesfechoTroca(False, False, None)
    if ja_respondida or envio is not None:
        async def convergiu(tela: str | None) -> bool:
            if confirma_modelo(tela, antes=excerpt or ""):
                return True
            if sessao_viva is None or ja_no_destino:
                return False
            status = await asyncio.to_thread(claude_runtime.read_status, sessao_viva)
            return _modelo_da_statusline(status) == destino

        desfecho = await _conduz_troca(
            session, "modelo", target, convergiu, ja_respondida=ja_respondida
        )
    delivered = _entregue(envio, ja_respondida, desfecho)

    # Só o que a statusline confirmou vira `agent_state.model`: pergunta aberta
    # ou troca não convergida deixam o banco no modelo que a sessão ainda roda.
    state_persisted = False
    if desfecho.confirmed:
        await db.upsert_agent_state(slug, model=target)
        state_persisted = True
    if delivered:
        await db.insert_task_event(
            kind="agent.model_change",
            agent_slug=slug,
            payload={
                "from": from_model,
                "to": target,
                "actor": "cockpit",
                "confirmed": desfecho.confirmed,
                "pergunta_respondida": desfecho.respondida,
            },
        )

    return ModelChangeResponse(
        tmux_delivered=delivered,
        state_persisted=state_persisted,
        confirmed=desfecho.confirmed,
        runtime_switch=True,
        model=target,
        ja_estava=False,
        pergunta_respondida=desfecho.respondida,
        pergunta_aberta=_pergunta_out(desfecho.pergunta),
    )


@router.post("/{slug}/confirmacao-motor", dependencies=_FORA_DA_RECARGA, response_model=ConfirmacaoMotorResponse)
async def responder_confirmacao_motor(
    slug: str, payload: ConfirmacaoMotorRequest, request: Request
) -> ConfirmacaoMotorResponse:
    """A barra "Trocar para X? Sim / Não" do chat — a rede de segurança.

    Só age se a pergunta estiver DE FATO na tela agora (senão 409
    `sem_pergunta_motor`): tecla solta num agente sem modal vira texto na caixa
    dele. E só se for a MESMA que o Rica viu — `tipo` e `destino` do pedido
    iguais aos da tela (senão 409 `pergunta_mudou`, com a pergunta atual). A
    resposta sai pelo dígito (`1`/`2`), que escolhe sem depender do foco e sem
    Enter. No `sim` de modelo, `agent_state.model` só muda depois de a
    statusline mostrar o destino.
    """
    agent = await _get_agent_or_404(request, slug)
    session = agent["tmux_session"]
    _, pergunta = await _le_pergunta_motor(session)
    if pergunta is None:
        raise HTTPException(status_code=409, detail="sem_pergunta_motor")
    if pergunta.tipo != payload.tipo or pergunta.destino.strip() != payload.destino.strip():
        raise HTTPException(
            status_code=409,
            detail={"code": "pergunta_mudou", "pergunta": pergunta.como_dict()},
        )

    if not await tmux_driver.send_named_key(session, TECLA_DA_RESPOSTA[payload.resposta]):
        raise HTTPException(status_code=409, detail="tecla_nao_entregue")

    respondida = False
    confirmed = False
    modelo = destino_do_modelo(pergunta.destino) if pergunta.tipo == "modelo" else None
    for _ in range(_RESPOSTA_LEITURAS):
        await asyncio.sleep(_TROCA_LEITURA_INTERVALO_S)
        excerpt, ainda = await _le_pergunta_motor(session)
        if ainda == pergunta:
            continue
        respondida = True
        if payload.resposta == "nao" or ainda is not None:
            break
        if pergunta.tipo == "esforco":
            nivel = _nivel_da_sessao_viva(await _load_cc_status(request.app.state.db, slug))
            confirmed = nivel == pergunta.destino.strip().lower()
        else:
            confirmed = modelo is not None and tmux_driver.parse_model_from_pane(excerpt) == modelo
        if confirmed:
            break

    if confirmed and modelo is not None:
        db: GrupoBorgesDB = request.app.state.db
        await db.upsert_agent_state(slug, model=modelo)
        await db.insert_task_event(
            kind="agent.model_change",
            agent_slug=slug,
            payload={
                "from": agent.get("state_model") or agent.get("model_default"),
                "to": modelo,
                "actor": "cockpit",
                "confirmed": True,
                "pergunta_respondida": True,
            },
        )

    return ConfirmacaoMotorResponse(
        pergunta=_pergunta_out(pergunta),
        resposta=payload.resposta,
        respondida=respondida,
        confirmed=confirmed,
    )


# DS-64 F4-1 — serve attachments do channel inbox (WhatsApp/Telegram).
# Path absoluto vem do XML `<channel ... attachment_path="...">` que o hook
# UserPromptSubmit injeta. Whitelist rígida: só caminhos sob a raiz oficial
# de inbox dos canais, resolvidos pra evitar `..` ou symlink escape.
_CHANNEL_ATTACHMENT_ROOT = Path("/home/clawd/.claude/channels").resolve()
_CHANNEL_MIME_BY_SUFFIX = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mov": "video/quicktime",
    ".oga": "audio/ogg",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".wav": "audio/wav",
    ".pdf": "application/pdf",
    ".txt": "text/plain; charset=utf-8",
}


@router.get("/{slug}/channel-attachment")
async def get_channel_attachment(
    slug: str, request: Request, path: str = Query(..., min_length=1)
) -> FileResponse:
    """Serve um arquivo recebido via canal (WhatsApp/Telegram inbox).

    - 404 quando agente não existe
    - 400 quando path está fora da whitelist (`~/.claude/channels/<canal>/inbox/`)
    - 404 quando arquivo não existe no disco
    """
    await _get_agent_or_404(request, slug)

    try:
        resolved = Path(path).resolve(strict=False)
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=400, detail=f"path inválido: {exc}") from exc

    try:
        configured = get_settings().channel_attachment_root
        root = _CHANNEL_ATTACHMENT_ROOT
        if configured:
            candidate = Path(configured).expanduser()
            if not candidate.is_absolute():
                raise ValueError("a raiz configurada precisa ser absoluta")
            root = candidate.resolve()
        resolved.relative_to(root)
    except ValueError as exc:
        raise HTTPException(
            status_code=400,
            detail="path fora da raiz de canais permitida",
        ) from exc

    if not resolved.is_file():
        raise HTTPException(status_code=404, detail="arquivo não existe")

    suffix = resolved.suffix.lower()
    media_type = _CHANNEL_MIME_BY_SUFFIX.get(suffix, "application/octet-stream")
    return FileResponse(
        path=str(resolved),
        media_type=media_type,
        filename=resolved.name,
    )


# ----- LB-9 Bloco 1: subsessões spawned via tool MCP -------------------------


@router.post("/{slug}/subagents/spawn", status_code=status.HTTP_200_OK)
async def spawn_agent_subsession(
    slug: str,
    payload: SpawnSubsessionInput,
    request: Request,
) -> dict[str, Any]:
    """Cria subsessão filho com worktree isolado (LB-9 Bloco 1).

    - 404 quando agente não existe
    - 409 quando workspace pai tem mudanças não-commitadas
    - 409 quando tmux falha ao criar sessão
    - 200 + { subsession_id, session_name, status:"starting" } no caminho feliz
    """
    agent = await _get_agent_or_404(request, slug)
    db: GrupoBorgesDB = request.app.state.db
    workspace_path = agent.get("workspace_path", "")
    if not workspace_path:
        raise HTTPException(status_code=409, detail="workspace_path não configurado para o agente")

    try:
        result = await spawn_subsession(slug, workspace_path, payload, db)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except TooManySubsessionsError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc
    except SkillNotFoundError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except libtmux_exc.LibTmuxException as exc:
        raise HTTPException(status_code=409, detail=f"tmux error: {exc}") from exc

    return result


@router.post("/{slug}/destrava", dependencies=_FORA_DA_RECARGA)
async def post_agent_destrava(slug: str, request: Request) -> dict[str, Any]:
    """Executa escada determinística para recuperar modal ou texto armado.

    - 404 quando agente não existe
    - Escape fecha modal; input vazio confirma que o destravamento funcionou
    - input armado recebe Enter e, se necessário, é recapturado/recolado igual
    - 200 sempre informa ``degrau``, ``acao`` e ``tmux_delivered`` observados
    - um desfecho confirmado também limpa o bloqueio do canal no painel e o
      microestado (``lifecycle_status``) preso; falhas preservam os dois para
      não liberar um input ainda inseguro nem apagar um "trabalhando" real

    O front atual lê apenas ``tmux_delivered``; por isso o degrau 2 retorna
    ``true`` quando Escape cumpriu o papel e não havia texto armado a submeter.

    Achado de 16/08: o pane pode estar limpo (Escape/Enter resolvem) enquanto
    o card do painel segue preso em ``trabalhando`` — ``lifecycle_status`` é
    histórico de evento que não expira, e sem mensagem nova pro agente nenhum
    evento vem desligá-lo. Antes deste fix, ``destrava`` mexia só no pane; o
    banco ficava preso do mesmo jeito. Ver ``clear_agent_lifecycle`` (store).
    """
    agent = await _get_agent_or_404(request, slug)
    result = await tmux_driver.recover_input(agent["tmux_session"])
    if tmux_driver.recovery_confirmado(result):
        db: GrupoBorgesDB = request.app.state.db
        await db.clear_agent_lifecycle(slug)
    return {**result, "sent_at": int(time.time())}


@router.post("/{slug}/interromper")
async def post_agent_interromper(slug: str, request: Request) -> dict[str, Any]:
    """Para a geração em curso — o ``■`` do composer.

    Até hoje a única saída para um turno que desandou era esperá-lo terminar ou
    relançar o pane, que mata a conversa. Este endpoint é o gesto do meio, e é o
    que qualquer chat de 2026 oferece: interromper sem perder nada.

    O freio não é destrutivo: ``Escape`` no pane, que é como se para o turno
    pelo teclado. A sessão continua viva e a conversa inteira permanece.

    Não exige confirmação de propósito: interromper é reversível (basta mandar
    de novo) e a confirmação, no meio de uma geração que já desandou, seria um
    obstáculo entre o Rica e o botão que ele quer apertar. Compare com
    ``/relaunch``, que mata o processo e por isso pede ``confirm``.

    Escape antes da primeira linha do turno faz o Claude Code devolver o pedido à caixa,
    e a caixa armada recusaria o envio seguinte: o driver apaga esse pedido quando prova
    que é o último que o cockpit entregou (``pedido_limpo``), e o card sai de
    ``trabalhando`` — nenhum evento de fim de turno chegaria para desligá-lo.
    """
    agent = await _get_agent_or_404(request, slug)
    resultado = await tmux_driver.interrupt(agent["tmux_session"])
    if resultado["pedido_limpo"]:
        db: GrupoBorgesDB = request.app.state.db
        await db.clear_agent_lifecycle(slug)
        # Nesse caso o CC não grava fim de turno no JSONL, e o stream seguiria "em voo"
        # até outro turno acabar. A marca é a mesma que ele grava numa interrupção comum.
        from routers.conversas import _atual_da_linha

        sessao = await _atual_da_linha(request.app, agent)
        if sessao:
            await db.insert_task_event(
                "jsonl:user",
                agent_slug=slug,
                payload={
                    "type": "user",
                    "uuid": str(uuid.uuid4()),
                    "sessionId": sessao,
                    "isSidechain": False,
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "message": {"role": "user", "content": "[Request interrupted by user]"},
                },
            )
    return {"motor": "claude_code", **resultado}


@router.post("/{slug}/relaunch")
async def post_agent_relaunch(
    slug: str,
    payload: RelaunchRequest,
    request: Request,
) -> dict[str, Any]:
    """Relança o pane do Claude Code retomando a conversa (``--resume``).

    Esta operação mata o processo atual do pane. Por ser destrutiva, o payload
    exige o campo booleano obrigatório ``confirm`` e só aceita ``true``.

    O ID da conversa vem do Claude no pane, com reserva do banco quando não há confirmação;
    sem ID o endpoint falha em vez de iniciar uma conversa nova e perder silenciosamente
    o contexto. O boot limpo saiu com o Restart em 10/08 — quem precisa recomeçar
    do zero usa ``/clear`` dentro do agente.
    """
    agent = await _get_agent_or_404(request, slug)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="confirmacao_explicita_obrigatoria")
    # Sem lançador local, `codex-proxy` fica de fora, pelo mesmo motivo que o
    # docstring do `/ligar` dá para não montar comando aqui: quem conhece o
    # ambiente dos motores não-Anthropic é o `subir-frota.sh`. O relaunch remonta
    # o comando nesta função e repõe só `_PRESERVED_ENV_VARS` na window nova —
    # de fora ficam o `ANTHROPIC_AUTH_TOKEN`, o `CLAUDE_CODE_AUTO_COMPACT_WINDOW`
    # de 272k da assinatura ChatGPT e as credenciais dos MCPs da Tara, que o boot
    # carrega com `set -a; . $envf` no shell do pane. A Tara voltaria muda nos
    # MCPs e sem teto de janela, sem erro nenhum na tela. Desligar + Ligar passa
    # pelo script e é o caminho dela.
    if not _relanca_com_resume(agent):
        raise HTTPException(status_code=409, detail="relaunch_requer_backend_anthropic_nativo")

    if _operacao_em_curso(slug) or slug in operacao_conversa.relancando:
        raise HTTPException(status_code=409, detail="operacao_em_curso")
    if slug in operacao_conversa.recarregando_mcp:
        raise HTTPException(status_code=409, detail=operacao_conversa.AVISO_RECARGA_MCP)
    operacao_conversa.relancando.add(slug)
    try:
        return await _relancar(request, agent)
    finally:
        operacao_conversa.relancando.discard(slug)


async def _relancar(request: Request, agent: dict) -> dict[str, Any]:
    session_id = await claude_runtime.current_session_id(request.app.state.db, agent, relaunch=True)
    if session_id is None:
        raise HTTPException(status_code=409, detail="resume_session_not_found")

    # Preserva o modelo trocado em runtime (`/model`, persistido em state_model);
    # sem isso o relaunch sempre revertia pro model_default fixo do agents.yaml
    # (bug confirmado 03/08: Pavan em Opus 5 voltava pra claude-opus-4-8 a cada restart).
    relaunch_model = agent.get("state_model") or agent["model_default"]

    try:
        result = await tmux_driver.restart_claude_with_resume(
            agent["tmux_session"],
            agent["workspace_path"],
            relaunch_model,
            session_id,
        )
    except (
        ValueError,
        libtmux_exc.LibTmuxException,
        tmux_driver.TmuxSessionBusyError,
    ) as exc:
        raise HTTPException(status_code=409, detail=f"relaunch_failed: {exc}") from exc

    return {
        "tmux_delivered": result["confirmed"],
        "attempted": result["attempted"],
        "session_id": session_id,
        "sent_at": int(time.time()),
    }


@router.post("/{slug}/desligar", dependencies=_FORA_DA_RECARGA)
async def post_agent_desligar(
    slug: str,
    payload: RelaunchRequest,
    request: Request,
) -> dict[str, Any]:
    """Desliga o agente e TUDO que ele consome — ordem literal do Rica.

    ``tmux kill-session`` não basta: em 09/08 dois ``bun server.ts`` do plugin
    telegram, órfãos de sessões já mortas, queimavam 34% de CPU cada há nove
    horas. Quem os segurava era o scope de ``borges-frota.slice``, que sobrevive
    à sessão. O driver para o scope ANTES de encerrar a sessão — na ordem
    inversa o ``pane_pid`` some e leva junto a única trilha até ele.

    Funciona também na casca morta (sessão de pé, CLI já morto): não há processo
    a matar, mas há sessão tmux e pode haver scope de pé.
    """
    agent = await _get_agent_or_404(request, slug)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="confirmacao_explicita_obrigatoria")

    try:
        result = await tmux_driver.shutdown_agent(agent["tmux_session"])
    except (ValueError, libtmux_exc.LibTmuxException) as exc:
        raise HTTPException(status_code=409, detail=f"desligar_failed: {exc}") from exc

    # Carimbo de "foi de propósito", pro vigia não contar isto como morte e
    # devolver o agente com um WhatsApp em cima. Depois do desligar, nunca
    # antes: desligar que falha não é desligamento. Ver `desligamento_deliberado`.
    #
    # Pela SESSÃO tmux, nunca pelo slug: o vigia indexa por sessão, e os dois
    # nomes divergem de verdade na frota — `canarinho` mora na sessão `canario`.
    # Carimbar o slug ali deixaria o carimbo eternamente sem par.
    await asyncio.to_thread(desligamento_deliberado.marcar, agent["tmux_session"])

    resistiram = result.get("scopes_resistiram") or []
    return {
        # Já desligado é sucesso, não falha: o botão é idempotente e o estado
        # final é o pedido. `attempted=False` só diz que não havia o que fazer.
        "tmux_delivered": not resistiram,
        "attempted": result["attempted"],
        "sessao_encerrada": result["sessao_encerrada"],
        "scopes_parados": result["scopes_parados"],
        "scopes_resistiram": resistiram,
        # O boot da frota espera o canal por até 90s. Desligar dentro dessa
        # janela cancela o script junto — sem isso ele trancava o Ligar seguinte.
        "boot_cancelado": result.get("boot_cancelado", False),
        "sent_at": int(time.time()),
    }


@router.post("/{slug}/ligar", dependencies=_FORA_DA_RECARGA)
async def post_agent_ligar(slug: str, request: Request) -> dict[str, Any]:
    """Liga o agente retomando a conversa persistida, pelo boot canônico da frota.

    Sem ``confirm``: ligar não destrói nada, então é toque simples como o
    destrava. Sobe com ``--continue`` — desligar não pode custar conversa; quem
    quer recomeçar limpo usa ``/clear`` dentro do agente.

    Quem monta o comando é ``ze-shared/scripts/subir-frota.sh``, não este
    endpoint: ele é a única fonte que sabe o ``TELEGRAM_STATE_DIR`` de cada
    agente e o env dos motores não-Anthropic. Duplicar a tabela aqui garantiria
    divergência no dia em que o Rica trocasse o canal de alguém.
    """
    agent = await _get_agent_or_404(request, slug)
    # Com o CLI de pé não há o que ligar: o boot derrubaria o processo e, com
    # ele, a fila de mensagens ainda não lidas (Caseiro, 21/12: o segundo toque
    # sumiu com duas mensagens do Rica). Casca morta segue para o boot.
    inventario = await tmux_driver.list_session_inventory()
    if agent["tmux_session"] in inventario.claude_process_sessions:
        return {
            "tmux_delivered": True,
            "attempted": False,
            "ja_ligado": True,
            "sent_at": int(time.time()),
        }
    try:
        result = await tmux_driver.boot_agent(
            agent["tmux_session"], model=_modelo_de_largada(agent)
        )
    except tmux_driver.TmuxSessionBusyError as exc:
        raise HTTPException(status_code=409, detail=f"ligar_em_curso: {exc}") from exc
    except (ValueError, libtmux_exc.LibTmuxException) as exc:
        raise HTTPException(status_code=409, detail=f"ligar_failed: {exc}") from exc

    # O agente voltou por vontade do Rica: o carimbo de "desligado de propósito"
    # morre aqui. O vigia também limpa sozinho ao ver a sessão viva — esta porta
    # é a que fecha a janela de até 5 min entre o boot e o próximo ciclo dele.
    # Pela sessão tmux, pela mesma razão do `/desligar`.
    await asyncio.to_thread(desligamento_deliberado.desmarcar, agent["tmux_session"])

    return {
        "tmux_delivered": result["confirmed"],
        "attempted": result["attempted"],
        "sent_at": int(time.time()),
    }


_TROCA_CONFIRMACAO_S = 60.0
_TROCA_STATUSLINE_INTERVALO_S = 1.0
_TROCA_BOOT_LOG = Path.home() / "logs" / "subir-frota.log"


class TrocaDeMotorRequest(BaseModel):
    familia: str = Field(min_length=1, max_length=32)
    modelo: str = Field(min_length=1, max_length=100)
    esforco: str = Field(min_length=1, max_length=16)
    force: StrictBool = False


class SessaoIniciadaRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    cwd: str = Field(min_length=1, max_length=4096)
    source: str | None = None
    model: str | None = Field(default=None, max_length=128)
    to_model: str | None = Field(default=None, max_length=128)
    hook_event_name: Literal["SessionStart", "PostModelSwitch"] | None = None
    tmux_session: str | None = None
    operacao_id: uuid.UUID | None = None


def sessao_iniciada_local(request: Request) -> bool:
    """A porta de relato é direta, inclusive quando Serve encaminha de loopback."""
    if request.client is None or request.url.hostname not in {"127.0.0.1", "::1", "localhost"}:
        return False
    if any(
        h in request.headers for h in (
            "origin", "forwarded", "x-forwarded-for", "x-forwarded-host",
            "x-forwarded-proto", "tailscale-user-login",
        )
    ):
        return False
    try:
        return ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        return False


def _trocas_em_curso(request: Request) -> dict[str, tuple[asyncio.Task, asyncio.Event]]:
    state = request.app.state
    if not hasattr(state, "trocas_motor"):
        state.trocas_motor = {}
    return state.trocas_motor


async def concluir_trocas_de_motor(app: Any) -> None:
    tarefas = [tarefa for tarefa, _ in getattr(app.state, "trocas_motor", {}).values()]
    if tarefas:
        await asyncio.gather(*tarefas, return_exceptions=True)


def _fallback_da_largada(op_id: str) -> str | None:
    prefixo = f"[motor] FALLBACK troca={op_id} "
    try:
        with _TROCA_BOOT_LOG.open("rb") as arquivo:
            # O log é compartilhado pela frota e cresce ao longo dos meses.
            tamanho = arquivo.seek(0, os.SEEK_END)
            arquivo.seek(max(0, tamanho - 256 * 1024))
            linhas = arquivo.read().decode("utf-8", errors="replace").splitlines()
        for linha in reversed(linhas):
            antes, marca, detalhe = linha.partition(prefixo)
            if marca and re.fullmatch(r"\[\d\d:\d\d:\d\d\] ", antes):
                return detalhe[:220]
    except OSError:
        log.debug("troca de motor: log de boot indisponível", exc_info=True)
    return None


@router.post("/{slug}/troca-de-motor", status_code=202)
async def post_troca_de_motor(
    slug: str, payload: TrocaDeMotorRequest, request: Request,
) -> dict[str, Any]:
    try:
        escolha = await asyncio.to_thread(
            motor_catalog.escolher, payload.familia, payload.modelo, payload.esforco,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    agent = await _get_agent_or_404(request, slug)
    if agent.get("cli_default") not in (None, "claude_code"):
        raise HTTPException(status_code=422, detail="A troca de motor exige um agente Claude Code.")
    if _esta_ocupado(agent) and not payload.force:
        raise HTTPException(status_code=409, detail="agent_busy_confirm_required")
    db: GrupoBorgesDB = request.app.state.db
    if slug in operacao_conversa.recarregando_mcp:
        raise HTTPException(status_code=409, detail="recarga_mcp_em_curso")
    operacao_conversa.trocando_motor.add(slug)
    try:
        operacao = await db.criar_troca_motor(
            slug, payload.familia, escolha.modelo, payload.esforco, payload.force,
        )
    finally:
        operacao_conversa.trocando_motor.discard(slug)
    if operacao is None:
        raise HTTPException(status_code=409, detail="troca_de_motor_em_curso")

    op_id = operacao["id"]
    evento = asyncio.Event()
    em_curso = _trocas_em_curso(request)
    tarefa = asyncio.create_task(_executar_troca_de_motor(request, operacao, escolha, evento))
    em_curso[op_id] = tarefa, evento
    tarefa.add_done_callback(lambda _: em_curso.pop(op_id, None))
    return operacao


@router.get("/{slug}/troca-de-motor/atual")
async def get_troca_de_motor_atual(slug: str, request: Request) -> dict[str, Any] | None:
    await _get_agent_or_404(request, slug)
    return await request.app.state.db.troca_motor_atual(slug)


@router.post("/sessao-iniciada")
async def post_sessao_iniciada(
    relato: SessaoIniciadaRequest, request: Request,
) -> dict[str, bool]:
    if not sessao_iniciada_local(request):
        raise HTTPException(status_code=403, detail="Relato aceito apenas na conexão local.")
    modelo = (relato.to_model or relato.model or "").strip()
    if not modelo:
        return {"aceito": False}

    cwd = Path(relato.cwd)
    if not cwd.is_absolute():
        return {"aceito": False}
    agentes = request.app.state.agents_config["agents"]
    def agentes_do_workspace() -> list[dict[str, Any]]:
        atual = cwd.resolve()
        return [
            agent for agent in agentes if agent.get("workspace_path")
            and Path(agent["workspace_path"]).resolve() == atual
            and (relato.tmux_session is None or relato.tmux_session == agent["tmux_session"])
        ]

    try:
        candidatos = await asyncio.to_thread(agentes_do_workspace)
    except (OSError, ValueError, RuntimeError):
        return {"aceito": False}
    if len(candidatos) != 1:
        return {"aceito": False}

    troca_viva = relato.hook_event_name == "PostModelSwitch" or bool(relato.to_model)
    tipo = (
        "boot" if relato.source == "resume" else
        "quente" if troca_viva else
        "boot" if relato.source in (None, "startup") else None
    )
    if tipo is None:
        return {"aceito": False}
    agent = candidatos[0]
    db: GrupoBorgesDB = request.app.state.db
    op_id = await db.registrar_relato_motor(
        agent["slug"], relato.session_id, modelo, tipo,
        operacao_id=str(relato.operacao_id) if relato.operacao_id else None,
        boot_identificado=tipo == "boot" and (
            relato.tmux_session is not None or relato.operacao_id is not None
        ),
        guardar=relato.tmux_session is not None,
    )
    executor = _trocas_em_curso(request).get(op_id) if op_id else None
    if executor is not None:
        executor[1].set()
    return {"aceito": op_id is not None}


async def _relato_statusline_do_boot(
    agent: dict[str, Any], op_id: str, inicio_ms: int, sessao_anterior: str | None,
    modelo_esperado: str,
) -> tuple[str, str, str | None] | None:
    runtime = await claude_runtime.runtime_for_agent(agent)
    if runtime is None or not runtime.session_id:
        return None
    session_id = runtime.session_id
    inicio_boot_ms = runtime.iniciado_em_ms if runtime.troca_motor_id == op_id else None
    # O boot usa --continue e pode manter o UUID. Nesse caso, só o processo
    # marcado por esta troca e um arquivo escrito depois dele confirmam.
    if session_id == sessao_anterior and inicio_boot_ms is None:
        return None
    if inicio_boot_ms is None:
        status = await asyncio.to_thread(claude_runtime.read_status, session_id)
    else:
        status = await asyncio.to_thread(claude_runtime.read_status, session_id, desde_ms=inicio_boot_ms)
    if not status:
        return None
    atualizado = _int_or_none(status.get("updated_at"))
    if atualizado is None or atualizado < max(inicio_ms, inicio_boot_ms or 0) // 1000:
        return None
    bloco_modelo = status.get("model")
    modelo = bloco_modelo.get("id") if isinstance(bloco_modelo, dict) else None
    if not isinstance(modelo, str) or motor_catalog.resolver_relato(modelo) != modelo_esperado:
        return None
    bloco_esforco = status.get("effort")
    nivel = _string_or_none(bloco_esforco.get("level")) if isinstance(bloco_esforco, dict) else None
    return session_id, modelo, nivel


async def _executar_troca_de_motor(
    request: Request, operacao: dict[str, Any], escolha: proxy_catalog.Modelo, evento: asyncio.Event,
) -> None:
    db: GrupoBorgesDB = request.app.state.db
    slug, op_id = operacao["slug"], operacao["id"]
    familia, esforco = operacao["escolha"]["familia"], operacao["escolha"]["esforco"]
    force = operacao["escolha"]["force"]
    passo = "turno_livre"
    quente = False
    modelo_vivo = None
    origem = "gancho do Claude Code"
    detalhe_dialogo = ""

    async def registrar(estado: str, detalhe: str, **kwargs: Any) -> None:
        await db.passo_troca_motor(op_id, passo, estado, detalhe + detalhe_dialogo, **kwargs)

    try:
        await registrar("andando", "Verificando se há turno em andamento.")
        agent = await _get_agent_or_404(request, slug)
        familia_atual = _effective_model_family(agent) or "anthropic"
        sai_da_familia = familia != familia_atual
        runtime = await claude_runtime.runtime_for_agent(agent)
        sessao_anterior = runtime.session_id if runtime is not None else None
        quente = familia == familia_atual == "anthropic" and runtime is not None
        if sessao_anterior and (quente or sai_da_familia):
            cc = await asyncio.to_thread(claude_runtime.read_status, sessao_anterior)
            bloco = cc.get("model") if cc else None
            modelo = bloco.get("id") if isinstance(bloco, dict) else None
            if isinstance(modelo, str) and modelo:
                modelo_vivo = modelo
                quente = quente and _sessao_compativel(agent, modelo)
        # O turno pode ter começado entre o POST e o executor.
        agent = await _get_agent_or_404(request, slug)
        ocupado = _esta_ocupado(agent) or bool(runtime and runtime.status == "busy")
        if ocupado and not force:
            await registrar("falhou", "O agente iniciou um turno. A troca exige confirmação.")
            return
        await registrar("ok", "Turno em andamento autorizado." if ocupado else "Agente livre.")

        passo = "gravada"
        await registrar("andando", "Gravando a escolha do card.")
        modelo_anterior = modelo_vivo or agent.get("state_model")
        await registrar(
            "ok", "Família, modelo e esforço gravados.",
            modelo_de_saida=(familia_atual, modelo_anterior) if sai_da_familia and modelo_anterior else None,
        )

        passo = "desligado"
        session = agent["tmux_session"]
        if quente:
            await registrar("ok", "Sessão Anthropic mantida.")
        else:
            await registrar("andando", "Desligando o agente.")
            desligado = await tmux_driver.shutdown_agent(session)
            if desligado.get("scopes_resistiram") or (
                desligado["attempted"] and not desligado["sessao_encerrada"]
            ):
                await registrar("falhou", "O desligamento do agente não terminou.")
                return
            await asyncio.to_thread(desligamento_deliberado.marcar, session)
            await registrar("ok", "Agente desligado." if desligado["attempted"] else "Já estava desligado.")

        passo = "subindo"
        prazo = time.time() + _TROCA_CONFIRMACAO_S
        session_id = sessao_anterior if quente else None
        await registrar(
            "andando", "Aplicando na sessão aberta." if quente else "Disparando o boot da frota.",
            aguardar=("quente" if quente else "boot", prazo, session_id),
        )
        if quente:
            conhecido = (
                await db.ultimo_relato_motor(slug, session_id) if session_id and not modelo_vivo else None
            )
            modelo_tela = None
            if modelo_vivo and motor_catalog.resolver_relato(modelo_vivo) == escolha.modelo_resolvido:
                modelo_tela = modelo_vivo
            elif conhecido and motor_catalog.resolver_relato(conhecido) == escolha.modelo_resolvido:
                if await db.registrar_relato_motor(slug, session_id, conhecido, "quente"):
                    evento.set()
            else:
                aplicado = await _change_agent_model(
                    slug, ModelChangeRequest(model=escolha.modelo, force=force), request,
                    modelo_resolvido=escolha.modelo_resolvido,
                )
                if aplicado.pergunta_aberta:
                    await registrar("falhou", "O Claude deixou uma confirmação de modelo aberta.")
                    return
                if aplicado.confirmed:
                    modelo_tela = escolha.modelo_resolvido
            if modelo_tela and await db.registrar_relato_motor(
                slug, session_id, modelo_tela, "tela", operacao_id=op_id,
            ):
                origem = "tela do Claude Code"
                evento.set()
            await registrar("ok", "Sessão mantida durante a aplicação do modelo.")
        else:
            ligado = await tmux_driver.boot_agent(
                session, model=escolha.modelo if familia == "anthropic" else None,
                troca_motor_id=op_id,
            )
            if not ligado["attempted"]:
                await registrar("falhou", "O boot da frota não foi disparado.")
                return
            await asyncio.to_thread(desligamento_deliberado.desmarcar, session)
            await registrar("ok", "Boot disparado.")
            prazo = time.time() + _TROCA_CONFIRMACAO_S

        passo = "confirmada"
        aguardando_modelo = "Aguardando o modelo reportado pelo Claude Code."
        await registrar(
            "andando", aguardando_modelo,
            aguardar=None if quente else ("boot", prazo, session_id),
        )
        esforco_boot = None
        while not evento.is_set() and time.time() < prazo:
            if quente:
                status = await asyncio.to_thread(claude_runtime.read_status, session_id)
                bloco = status.get("model") if status else None
                relatado = bloco.get("id") if isinstance(bloco, dict) else None
                if isinstance(relatado, str) and motor_catalog.resolver_relato(relatado) == escolha.modelo_resolvido:
                    if await db.registrar_relato_motor(slug, session_id, relatado, "tela", operacao_id=op_id):
                        origem = "statusline do Claude Code"
                    break
            else:
                if await tmux_driver.responder_dialogo_de_conta(session):
                    detalhe_dialogo = " Diálogo de troca de conta respondido no Claude Code."
                    await registrar("andando", aguardando_modelo)
                relato = await _relato_statusline_do_boot(
                    agent, op_id, operacao["criada_em"], sessao_anterior, escolha.modelo_resolvido,
                )
                if relato is not None:
                    sid, modelo_statusline, nivel = relato
                    if await db.registrar_relato_motor(
                        slug, sid, modelo_statusline, "boot", operacao_id=op_id, boot_identificado=True,
                    ):
                        origem = "statusline do Claude Code"
                        esforco_boot = nivel
                        break
            restante = max(0, prazo - time.time())
            intervalo = min(restante, _TROCA_LEITURA_INTERVALO_S if quente else _TROCA_STATUSLINE_INTERVALO_S)
            try:
                await asyncio.wait_for(evento.wait(), intervalo)
            except TimeoutError:
                pass
        atual = await db.troca_motor_atual(slug)
        modelo = atual["modelo_confirmado"]
        fallback = None if quente else await asyncio.to_thread(_fallback_da_largada, op_id)
        if fallback:
            await db.passo_troca_motor(op_id, "subindo", "ok", f"Fallback no boot: {fallback}")
        if not modelo:
            await registrar("falhou", "Claude Code não confirmou o modelo em 60 s.")
            return
        if motor_catalog.resolver_relato(modelo) != escolha.modelo_resolvido:
            verbo = "A sessão reportou" if quente else "Subiu"
            await registrar("falhou", f"{verbo} {modelo}. Esperado: {escolha.modelo_resolvido}.")
            return
        confirmacao = f"Modelo {modelo} confirmado via {origem}."
        if esforco_boot is not None and esforco_boot != esforco:
            await registrar("falhou", f"{confirmacao} A statusline reportou esforço {esforco_boot}, mas o pedido foi {esforco}.")
            return
        if quente:
            await registrar("andando", f"{confirmacao} Confirmando o esforço {esforco}.")
            aplicado = await patch_agent_effort(
                slug, AgentPainelEffortPatchRequest(effort=esforco, force=force), request,
            )
            if not aplicado.confirmed:
                await registrar("falhou", f"{confirmacao} A statusline não confirmou o esforço {esforco}.")
                return
            confirmacao += f" Nível de esforço confirmado na statusline: {esforco}."
        await registrar("ok", confirmacao)
    except Exception:
        log.exception("troca de motor %s falhou na etapa %s", op_id, passo)
        falhas = {
            "turno_livre": "Não consegui verificar o turno do agente.",
            "gravada": "Não consegui gravar a escolha do motor.",
            "desligado": "Falha ao desligar o agente.",
            "subindo": "Falha ao aplicar o motor na sessão." if quente else "Falha ao disparar o boot.",
            "confirmada": "Falha ao concluir a confirmação da troca.",
        }
        await registrar("falhou", falhas[passo])


@router.post("/{slug}/aplicar-motor", dependencies=_FORA_DA_RECARGA)
async def post_agent_aplicar_motor(
    slug: str,
    payload: AplicarMotorRequest,
    request: Request,
) -> dict[str, Any]:
    """Desliga e religa numa operação só — é isto que APLICA a escolha de motor.

    Família, modelo e esforço das famílias persist-only não valem na sessão
    viva: o histórico carrega thinking block assinado por modelo, e reenviá-lo
    sob outro motor faz a API recusar a conversa inteira. Por isso a escolha
    espera o próximo boot — e até aqui esse boot era Desligar + Ligar na mão,
    com a tela mostrando o estado velho no meio do caminho.

    Os dois passos ficam no servidor de propósito. Entre eles o agente está no
    chão; se a orquestração morasse no navegador, uma aba fechada no intervalo
    deixaria o agente desligado sem ninguém para religá-lo.

    A guarda que o `/desligar` cru não tem: agente `trabalhando` exige `force`.
    Desligar mata o turno em voo — o `--continue` devolve a conversa, mas o
    raciocínio em andamento e a ferramenta rodando não voltam. É o mesmo
    contrato do `POST /model` (409 `agent_busy_confirm_required`), e não foi
    para o `/desligar` porque lá o toque duplo do painel já é a confirmação
    consciente; aqui o desligar é efeito colateral de escolher um modelo.
    """
    agent = await _get_agent_or_404(request, slug)
    if not payload.confirm:
        raise HTTPException(status_code=400, detail="confirmacao_explicita_obrigatoria")
    if _esta_ocupado(agent) and not payload.force:
        raise HTTPException(status_code=409, detail="agent_busy_confirm_required")

    session = agent["tmux_session"]
    try:
        desligado = await tmux_driver.shutdown_agent(session)
    except (ValueError, libtmux_exc.LibTmuxException) as exc:
        raise HTTPException(status_code=409, detail=f"desligar_failed: {exc}") from exc

    try:
        ligado = await tmux_driver.boot_agent(session, model=_modelo_de_largada(agent))
    except tmux_driver.TmuxSessionBusyError as exc:
        # Prefixo próprio, e não o `ligar_em_curso` do endpoint solto: aqui o
        # agente JÁ FOI DESLIGADO. Quem lê a falha precisa saber que o estado
        # atual é "no chão", não "nada aconteceu" — senão o Rica fecha a gaveta
        # achando que a troca não pegou e o agente fica fora do ar.
        raise HTTPException(
            status_code=409, detail=f"religar_falhou_agente_desligado: {exc}"
        ) from exc
    except (ValueError, libtmux_exc.LibTmuxException) as exc:
        raise HTTPException(
            status_code=409, detail=f"religar_falhou_agente_desligado: {exc}"
        ) from exc

    return {
        "desligado": desligado["sessao_encerrada"],
        "scopes_resistiram": desligado.get("scopes_resistiram") or [],
        # `tmux_delivered` do boot: o CLI apareceu dentro da janela do driver.
        # False não quer dizer que o boot falhou — o script segue subindo canal
        # e `/rename` depois disso; quem confirma é a releitura do painel.
        "religado": ligado["confirmed"],
        "attempted": ligado["attempted"],
        "sent_at": int(time.time()),
    }


@router.post("/{slug}/clear", dependencies=_FORA_DA_RECARGA)
async def post_agent_clear(slug: str, request: Request) -> dict[str, Any]:
    """Dispara `/clear` no CC do agente — limpa o contexto da sessão. Destrutivo:
    histórico da sessão vai embora (auto-memory persiste). Gate de UX é long-press
    no botão do painel — backend só entrega.
    """
    agent = await _get_agent_or_404(request, slug)
    delivered = await _send_tmux_or_409(agent["tmux_session"], "/clear")
    return {"tmux_delivered": delivered, "sent_at": int(time.time())}


class LateralPedido(BaseModel):
    id: uuid.UUID
    pergunta: str = Field(min_length=1, max_length=2000)
    imagem: str | None = None


class LateralTroca(BaseModel):
    pergunta: str
    resposta: str
    foto: bool
    origem: Literal["cockpit", "telegram", "terminal"]
    quando: str


class LateralHistorico(BaseModel):
    sid: str | None
    historico: list[LateralTroca]


def _validar_imagem_lateral(slug: str, imagem: str) -> str:
    try:
        caminho = Path(imagem)
        if not caminho.is_absolute():
            raise ValueError("esperado caminho absoluto")
        alvo = caminho.resolve(strict=True)
        alvo.relative_to(_AGENT_UPLOADS_BASE.resolve() / slug)
        if not alvo.is_file():
            raise ValueError("esperado arquivo regular")
        with alvo.open("rb") as arquivo:
            cabecalho = arquivo.read(12)
    except (OSError, ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail="A foto deve ser um arquivo enviado a este agente.") from exc

    extensao = alvo.suffix.lower()
    tipo = ".gif" if cabecalho.startswith(_GIF_ASSINATURAS) else _sniff_agent_image_type(cabecalho)
    canonica = ".jpg" if extensao == ".jpeg" else extensao
    if canonica not in {".jpg", ".png", ".webp", ".gif"} or tipo != canonica:
        raise HTTPException(status_code=422, detail="A foto deve ser JPEG, PNG, WebP ou GIF.")
    return str(alvo)


async def _caixa_lateral(request: Request, slug: str) -> tuple[Path, str]:
    agent = await _get_agent_or_404(request, slug)
    runtime = await claude_runtime.runtime_for_agent(agent)
    if runtime is None or runtime.session_id is None:
        raise HTTPException(status_code=409, detail="mod_ausente")
    return Path(request.app.state.settings.lateral_dir), runtime.session_id


async def _consultar_lateral(caixa: Path, sid: str, id: uuid.UUID, espera: float) -> JSONResponse:
    limite = time.monotonic() + espera
    while True:
        resultado = await asyncio.to_thread(lateral.consultar, caixa, sid, id)
        if resultado is None:
            raise HTTPException(status_code=404, detail="lateral_nao_encontrada")
        if resultado["estado"] != "pensando":
            return JSONResponse(resultado)
        restante = limite - time.monotonic()
        if restante <= 0:
            return JSONResponse(resultado, status_code=202)
        await asyncio.sleep(min(0.2, restante))


@router.post("/{slug}/lateral", responses={202: {"description": "Pensando"}})
async def post_agent_lateral(slug: str, body: LateralPedido, request: Request) -> JSONResponse:
    caixa, sid = await _caixa_lateral(request, slug)
    imagem = await asyncio.to_thread(_validar_imagem_lateral, slug, body.imagem) if body.imagem is not None else None
    erro = await asyncio.to_thread(lateral.iniciar, caixa, sid, body.id, body.pergunta, imagem)
    if erro is not None:
        raise HTTPException(status_code=409, detail=erro)
    return await _consultar_lateral(caixa, sid, body.id, lateral.ESPERA_POST_S)


@router.get("/{slug}/lateral/{id}", responses={202: {"description": "Pensando"}})
async def get_agent_lateral(slug: str, id: uuid.UUID, request: Request) -> JSONResponse:
    caixa, sid = await _caixa_lateral(request, slug)
    return await _consultar_lateral(caixa, sid, id, 0)


@router.get("/{slug}/lateral", response_model=LateralHistorico)
async def get_agent_lateral_historico(slug: str, request: Request, response: Response) -> dict[str, Any]:
    agent = await _get_agent_or_404(request, slug)
    runtime = await claude_runtime.runtime_for_agent(agent)
    sid = runtime.session_id if runtime else None
    caixa = Path(request.app.state.settings.lateral_dir)
    response.headers["Cache-Control"] = "no-store"
    return {"sid": sid, "historico": await asyncio.to_thread(lateral.ler_historico, caixa, sid) if sid else []}


class RewindPedido(BaseModel):
    ponto_id: str = Field(min_length=1, max_length=128)
    acao: rewind.Acao


async def _rewind_conversa(request: Request, slug: str):
    # Import local: o router de conversas usa as guardas deste módulo.
    from routers.conversas import _atual_da_linha, _pasta_no_app
    from services import conversas

    agent = await _get_agent_or_404(request, slug)
    pasta = _pasta_no_app(request.app, agent)
    session_id = await _atual_da_linha(request.app, agent)
    achada = conversas.localizar(pasta, session_id) if pasta and session_id else None
    if achada is None:
        raise HTTPException(status_code=409, detail="sem_conversa_atual")
    return agent, achada[0]


@router.get("/{slug}/rewind/pontos")
async def get_agent_rewind_pontos(slug: str, request: Request) -> dict[str, Any]:
    _, caminho = await _rewind_conversa(request, slug)
    ocultos = await request.app.state.db.rewind_hidden_uuids(slug, caminho.stem)
    registros = await asyncio.to_thread(rewind.ler_registros, caminho)
    return {"session_id": caminho.stem, "pontos": [
        {k: v for k, v in ponto.items() if k != "texto_completo"}
        for ponto in rewind.pontos(registros, ocultos)
    ]}


@router.post("/{slug}/rewind")
async def post_agent_rewind(slug: str, body: RewindPedido, request: Request) -> dict[str, Any]:
    agent, caminho = await _rewind_conversa(request, slug)
    db: GrupoBorgesDB = request.app.state.db

    def validar() -> None:
        # Repete sob a trava: um envio pode ter começado enquanto esperávamos.
        atual = db._get_agent(slug)
        if atual is None or _esta_ocupado(atual):
            raise rewind.RewindError("agente_ocupado")
        operacao = operacao_conversa.estado(slug)
        if operacao is not None and operacao.fase in operacao_conversa.EM_CURSO:
            raise rewind.RewindError("troca_de_conversa_em_curso")
        if slug in operacao_conversa.recarregando_mcp:
            raise rewind.RewindError("recarga_mcp_em_curso")

    registros = await asyncio.to_thread(rewind.ler_registros, caminho)
    ocultos = await db.rewind_hidden_uuids(slug, caminho.stem)
    ponto = next((p for p in rewind.pontos(registros, ocultos) if p["id"] == body.ponto_id), None)
    if ponto is not None and ponto["canal"]:
        return await _rewind_por_copia(request, agent, caminho, registros, ponto, body.acao, validar)
    try:
        resultado = await rewind.executar(agent["tmux_session"], caminho, body.ponto_id, body.acao, db, slug, validar)
    except rewind.RewindError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except tmux_driver.TmuxSessionBusyError as exc:
        raise HTTPException(status_code=409, detail="tmux_busy") from exc
    except libtmux_exc.LibTmuxException as exc:
        raise HTTPException(status_code=409, detail="erro_tmux") from exc
    return {"session_id": caminho.stem, "ponto_id": body.ponto_id, "acao": body.acao, **resultado}


async def _rewind_por_copia(
    request: Request, agent: dict, caminho, registros: list[dict], ponto: dict, acao, validar
) -> dict[str, Any]:
    """Mensagem de canal: só "Só a conversa", feita por cópia + religar.

    Cópia + religar passa dos 30 s do proxy do Next: segura 20 s e, se ainda
    está religando, responde 202 — a tela acompanha pelo `/conversas/operacao`.
    """
    from routers.conversas import _tarefas, voltar_por_copia

    if acao != "conversa":
        raise HTTPException(status_code=422, detail="acao_indisponivel")
    corte = rewind.corte_antes(registros, ponto["id"])
    if corte is None:
        raise HTTPException(status_code=422, detail="ponto_inexistente")
    try:
        validar()
    except rewind.RewindError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    tarefa = asyncio.create_task(
        voltar_por_copia(request.app, agent, caminho, ponto["id"], corte)
    )
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)
    try:
        nova = await asyncio.wait_for(asyncio.shield(tarefa), timeout=20)
    except TimeoutError:
        return JSONResponse(status_code=202, content={"em_curso": True, "ponto_id": ponto["id"]})
    except rewind.RewindError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    return {
        "session_id": nova,
        "ponto_id": ponto["id"],
        "acao": acao,
        "menu_fechado": True,
        "recarregar_feed": True,
        "texto_restaurado": None,
    }


# Marcador tolerante a locale: a tela abre em PT-BR no ambiente da frota
# ("Limites de uso do plano..."), com o texto em inglês da doc oficial como
# fallback caso o locale mude.
_USAGE_SCREEN_MARKER = re.compile(r"Limites de uso|Usage limits", re.IGNORECASE)
_USAGE_SCREEN_OPEN_ATTEMPTS = 8
_USAGE_SCREEN_OPEN_INTERVAL_S = 0.5
_USAGE_REFRESH_SETTLE_S = 1.5


class QuotaRefreshResponse(BaseModel):
    refreshed: bool
    reason: str | None = None


async def _pane_shows_usage_screen(session: str) -> bool:
    excerpt = await tmux_driver.capture_pane_excerpt(session, line_limit=30, max_chars=3000)
    return bool(excerpt and _USAGE_SCREEN_MARKER.search(excerpt))


@router.post("/{slug}/quotas/refresh", dependencies=_FORA_DA_RECARGA, response_model=QuotaRefreshResponse)
async def refresh_agent_quota(slug: str, request: Request) -> QuotaRefreshResponse:
    """Força o CC a reconsultar `rate_limits`: `/usage` + `r` — o retry
    documentado em code.claude.com/docs/en/costs.md — e fecha com `Escape`.

    O CC não reconsulta `rate_limits` sozinho durante a sessão (ver
    shared_rate_limits_congela_ate_clear.md); esta é a única forma conhecida de
    trazer o número real sem esperar a sessão nascer de novo.

    Só roda com o agente ocioso: `/usage` no meio de um turno interrompe o que
    ele está fazendo — mesmo guard do `/model` (linha ~3824). Uma vez que o
    `/usage` foi confirmado entregue, o Escape final SEMPRE dispara, aberto ou
    não: ele é no-op num prompt vazio, e um modal esquecido aberto é a próxima
    falsa "trava" que a frota vai reportar.
    """
    agent = await _get_agent_or_404(request, slug)
    if _esta_ocupado(agent):
        raise HTTPException(status_code=409, detail="agent_busy")

    session = agent["tmux_session"]
    delivered = await _send_tmux_or_409(session, "/usage")
    if not delivered:
        return QuotaRefreshResponse(refreshed=False, reason="tmux_indisponivel")

    try:
        opened = False
        for _ in range(_USAGE_SCREEN_OPEN_ATTEMPTS):
            await asyncio.sleep(_USAGE_SCREEN_OPEN_INTERVAL_S)
            if await _pane_shows_usage_screen(session):
                opened = True
                break
        if not opened:
            return QuotaRefreshResponse(refreshed=False, reason="tela_nao_abriu")

        await tmux_driver.send_named_key(session, "r")
        # Sem sinal textual confiável de "retry terminou" — a barra troca de
        # valor no lugar, não aparece marcador novo. Espera fixa e curta.
        await asyncio.sleep(_USAGE_REFRESH_SETTLE_S)
        return QuotaRefreshResponse(refreshed=True)
    finally:
        # Dois Escape: o primeiro fecha a tela de uso, um possível segundo
        # fecha um estado de erro dela por baixo (retry falhou, "press r").
        await tmux_driver.send_named_key(session, "Escape")
        await asyncio.sleep(0.3)
        await tmux_driver.send_named_key(session, "Escape")


@router.get("/{slug}/subagents")
async def list_agent_subagents(
    slug: str,
    request: Request,
    task_id: str | None = Query(default=None),
) -> list[dict[str, Any]]:
    """Snapshot das subsessões ativas do agente (polling REST 5s — LB-9 Bloco 2).

    Retorna subsessões ativas em _subagent_state, incluindo as spawned_by_tool
    (com task_id, session_name, visibility) e as nativas do CC (parent_uuid, status).

    Com `?task_id=` filtra só as tool-spawned daquela task (popover Bloco 3).
    """
    db: GrupoBorgesDB = request.app.state.db
    if await db.get_agent(slug) is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")

    return subagent_active_snapshot(slug, task_id=task_id)


class QuotaSnapshotRequest(BaseModel):
    """Corpo cru de `GET chatgpt.com/backend-api/wham/usage`.

    O `scripts/codex-cota` só faz o GET e repassa — a normalização mora aqui
    porque é ela que tem teste, e porque o script não deve saber o schema do
    banco. Campos extras do endpoint (`email`, `user_id`, `plan_type`) chegam
    e são descartados por `normalize_wham_usage_payload`.
    """

    model_config = ConfigDict(extra="allow")


@router.post("/{slug}/quota-snapshot")
async def post_agent_quota_snapshot(
    slug: str,
    payload: QuotaSnapshotRequest,
    request: Request,
) -> dict[str, Any]:
    """Grava a cota da assinatura ChatGPT lida de fora do cockpit.

    Existe porque o agente no harness do CC com backend Codex não tem de onde a
    API tirar isso sozinha: o proxy descarta o frame `codex.rate_limits` antes
    do cliente, e o Claude Code não conhece cota que não seja da Anthropic.

    Só para `model_family: codex-proxy` — em qualquer outro agente o número
    seria de outra conta, e cota errada no painel é pior que cota ausente.
    """
    agent = await _get_agent_or_404(request, slug)
    if agent.get("model_family") != "codex-proxy":
        raise HTTPException(status_code=409, detail="quota_snapshot_somente_codex_proxy")

    snapshot = codex_reader.normalize_wham_usage_payload(
        payload.model_dump(),
        observed_at=int(time.time()),
    )
    if snapshot is None:
        raise HTTPException(status_code=422, detail="quota_snapshot_sem_rate_limit")

    db: GrupoBorgesDB = request.app.state.db
    await db.update_agent_runtime_state(
        slug, token_usage_json=json.dumps(snapshot, ensure_ascii=False)
    )
    return {"slug": slug, "observed_at": snapshot["observed_at"]}
