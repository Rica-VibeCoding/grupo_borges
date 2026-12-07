"""
FastAPI app do cockpit grupo_borges.

Backend roda na VPS atrás de Tailscale Serve (HTTPS via cert da tailnet).
Auth: identity headers do Tailscale (sem senha custom — tailnet basta).
Em dev local: GB_DEV_BYPASS_AUTH=1 + host loopback bypassa o middleware.

Rodar dev:
    uv sync
    GB_DEV_BYPASS_AUTH=1 uv run uvicorn main:app --reload --host 127.0.0.1 --port 8000

Rodar prod (VPS, atrás do tailscale serve):
    uv run uvicorn main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import asyncio
import ipaddress
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.responses import JSONResponse

from config import get_settings
from db.store import GrupoBorgesDB
from orchestrator.auto_dispatcher import AutoDispatcher
from orchestrator.jsonl_watcher import JsonlWatcher
from orchestrator.tmux_driver import TmuxDriver
from orchestrator.uploads_sweeper import UploadsSweeper, sweep_uploads_once
from orchestrator.watchdog import Watchdog
from orchestrator.worktree import SubsessionSweeper, sweep_orphan_worktrees_sync
from routers import agents as agents_router
from routers import contas as contas_router
from routers import cotas as cotas_router
from routers import conversas as conversas_router
from routers import ask_user as ask_user_router
from routers import events as events_router
from routers import energia as energia_router
from routers import fleet as fleet_router
from routers import faxina as faxina_router
from routers import aprendizado as aprendizado_router
from routers import hooks as hooks_router
from routers import maquinas as maquinas_router
from routers import tela_agente as tela_agente_router
from routers import stream as stream_router
from routers import task_commits as task_commits_router
from routers import tts as tts_router
from routers import tasks as tasks_router
from routers import vps as vps_router
from services import lateral
from services.compressao import GZipCorpoInteiro


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    app.state.settings = settings

    with Path(settings.agents_yaml).open("r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    app.state.agents_config = config
    # Map Tailscale-User-Login → reviewer slug (humanos com permissão de review).
    raw_humans = config.get("humans") or {}
    app.state.humans = {str(k).strip().lower(): str(v).strip().lower() for k, v in raw_humans.items()}

    db = GrupoBorgesDB(settings.db_path, jsonl_backfill_current=settings.jsonl_backfill_current)
    await db.startup()
    await db.sync_agents_from_yaml(config["agents"])
    await db.encerrar_trocas_motor_interrompidas()
    app.state.db = db

    app.state.tmux = TmuxDriver()

    watcher = JsonlWatcher(
        claude_projects_dir=settings.claude_projects_dir,
        agents=config["agents"],
        db=db,
        backfill_current=settings.jsonl_backfill_current,
    )
    await watcher.start()
    app.state.watcher = watcher

    auto_dispatcher = None
    if settings.auto_dispatch_enabled:
        auto_dispatcher = AutoDispatcher(
            db=db,
            interval_seconds=settings.auto_dispatch_interval_seconds,
            batch_size=settings.auto_dispatch_batch_size,
        )
        await auto_dispatcher.start()
    app.state.auto_dispatcher = auto_dispatcher

    watchdog = None
    if settings.watchdog_enabled:
        watchdog = Watchdog(
            db=db,
            interval_seconds=settings.watchdog_interval_seconds,
        )
        await watchdog.start()
    app.state.watchdog = watchdog

    # Boot sweep: remove worktrees /tmp/subsession-* órfãos (sem estado ativo).
    # _subagent_state está vazio no boot, então qualquer /tmp/subsession-* é órfão.
    workspace_paths = [a["workspace_path"] for a in config["agents"] if a.get("workspace_path")]
    await asyncio.to_thread(sweep_orphan_worktrees_sync, workspace_paths, set())

    sweeper = None
    if settings.subsession_sweeper_enabled:
        sweeper = SubsessionSweeper(interval_seconds=settings.subsession_sweeper_interval_seconds)
        await sweeper.start()
    app.state.sweeper = sweeper

    # Boot sweep + loop periódico: uploads/agents/<slug>/* além da retenção.
    uploads_agents_dir = _uploads_dir / "agents"
    uploads_sweeper = None
    if settings.uploads_sweeper_enabled:
        await asyncio.to_thread(
            sweep_uploads_once,
            uploads_base=uploads_agents_dir,
            retention_days=settings.uploads_retention_days,
            retention_days_canario=settings.uploads_retention_days_canario,
        )
        uploads_sweeper = UploadsSweeper(
            uploads_base=uploads_agents_dir,
            retention_days=settings.uploads_retention_days,
            retention_days_canario=settings.uploads_retention_days_canario,
            interval_seconds=settings.uploads_sweeper_interval_seconds,
        )
        await uploads_sweeper.start()
    app.state.uploads_sweeper = uploads_sweeper

    # Primeira lista de conversas depois do restart custava 9,7 s na VPS (F3):
    # o cache do parser esquenta aqui, em segundo plano, sem segurar a subida.
    aquecimento = asyncio.create_task(conversas_router.aquecer_cache(app))
    faxina_lateral = asyncio.create_task(
        lateral.faxinar_periodicamente(Path(settings.lateral_dir))
    )

    yield

    await agents_router.concluir_trocas_de_motor(app)
    await tela_agente_router.tela.servico.shutdown()
    await tela_agente_router.tela.pedidos.shutdown()
    aquecimento.cancel()
    faxina_lateral.cancel()
    await asyncio.gather(faxina_lateral, return_exceptions=True)
    if uploads_sweeper is not None:
        await uploads_sweeper.stop()
    if sweeper is not None:
        await sweeper.stop()
    if watchdog is not None:
        await watchdog.stop()
    if auto_dispatcher is not None:
        await auto_dispatcher.stop()
    await watcher.stop()
    await db.shutdown()


app = FastAPI(
    title="grupo_borges API",
    description="Backend do cockpit multi-agente — escritório central da frota Claude Code",
    version="0.1.0",
    lifespan=lifespan,
)


# gzip PRIMEIRO de propósito: o primeiro `add_middleware` fica por dentro de
# todos os `@app.middleware("http")` abaixo, onde a `JSONResponse` ainda chega
# numa mensagem só. Régua e porquê em `services/compressao.py` (SSE e arquivo
# passam intocados).
app.add_middleware(GZipCorpoInteiro)


def _is_loopback(host: str | None) -> bool:
    if not host:
        return False
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@app.middleware("http")
async def tailscale_identity(request: Request, call_next):
    """Valida Tailscale-User-Login. Bypassa health, OPTIONS preflight e dev loopback."""
    # Health check sempre livre (probe Tailscale Serve)
    if request.url.path == "/health":
        return await call_next(request)

    if request.method == "POST":
        if request.url.path in {"/api/agents/sessao-iniciada", "/api/agents/plano-pendente"}:
            if agents_router.sessao_iniciada_local(request):
                return await call_next(request)
            return JSONResponse({"detail": "Relato aceito apenas na conexão local."}, status_code=403)
        if request.url.path == "/api/agents/plano/responder-por-sessao" and agents_router.sessao_iniciada_local(request):
            return await call_next(request)

    # CORS preflight: navegadores não enviam headers custom em OPTIONS — deixa
    # passar pra que o CORSMiddleware (mais interno na stack) responda.
    if request.method == "OPTIONS":
        return await call_next(request)

    # Dev: GB_DEV_BYPASS_AUTH=1 + cliente em loopback bypassa identity.
    # Se o header vier mesmo assim (curl/proxy de teste), propaga pro state
    # — permite validar lookup de humans/reviewer sem subir tailscaled local.
    settings = getattr(app.state, "settings", None)
    if settings and settings.dev_bypass_auth:
        host = request.client.host if request.client else None
        if _is_loopback(host):
            dev_user = request.headers.get("Tailscale-User-Login")
            if dev_user:
                request.state.tailscale_user = dev_user
            return await call_next(request)

    user = request.headers.get("Tailscale-User-Login")
    if not user:
        return JSONResponse(
            {"error": "Unauthorized — Tailscale identity header missing"},
            status_code=401,
        )
    request.state.tailscale_user = user
    return await call_next(request)


# CORS: adicionado APÓS o middleware Tailscale pra ficar mais interno na stack
# (Starlette: último adicionado é o mais externo, primeiro a executar). Assim
# o tailscale_identity tem chance de fazer bypass de OPTIONS antes do CORS,
# e o CORS responde os preflights legítimos sem ser barrado por auth.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "https://grupo-borges.vercel.app",  # ajustar quando criar projeto Vercel
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health", tags=["meta"])
async def health() -> dict:
    return {"status": "ok", "service": "grupo_borges-api", "version": "0.1.0"}


app.include_router(agents_router.router, prefix="/api/agents", tags=["agents"])
app.include_router(conversas_router.router, prefix="/api/agents", tags=["conversas"])
app.include_router(ask_user_router.router, prefix="/api/ask_user", tags=["ask_user"])
app.include_router(fleet_router.router, prefix="/api/fleet", tags=["fleet"])
app.include_router(faxina_router.router, prefix="/api/faxina", tags=["faxina"])
app.include_router(aprendizado_router.router, prefix="/api/aprendizado", tags=["aprendizado"])
app.include_router(contas_router.router, prefix="/api/contas", tags=["contas"])
app.include_router(cotas_router.router, prefix="/api/cotas", tags=["contas"])
app.include_router(tasks_router.router, prefix="/api/tasks", tags=["tasks"])
app.include_router(tasks_router.reviews_router, prefix="/api/reviews", tags=["reviews"])
app.include_router(task_commits_router.router, prefix="/api/task-commits", tags=["tasks"])
app.include_router(events_router.router, prefix="/api/events", tags=["events"])
app.include_router(hooks_router.router, prefix="/hooks", tags=["hooks"])
app.include_router(stream_router.router, prefix="/api/stream", tags=["stream"])
app.include_router(tts_router.router, prefix="/api", tags=["tts"])
app.include_router(vps_router.router, prefix="/api/vps", tags=["vps"])
app.include_router(maquinas_router.router, prefix="/api/maquinas", tags=["maquinas"])
app.include_router(tela_agente_router.router, prefix="/api/tela-agente", tags=["tela-agente"])
app.include_router(energia_router.router, prefix="/api/energia", tags=["energia"])

# Static files: imagens de tasks E os anexos de agente. O diretório é criado
# on-demand pelo endpoint de upload, mas garantimos que exista no boot para o
# mount não falhar.
#
# ⚠️ Este mount é a SEGUNDA porta para `uploads/agents/<slug>/`. A primeira é
# `GET /api/agents/{slug}/file/{filename}` (commit `3c5bcef`), que serve com
# tabela de mime FECHADA, `nosniff` e `inline`. Aqui o `StaticFiles` usa
# `guess_type`, que ADIVINHA — um `.html` na pasta sairia como `text/html`
# executável sob a origem do cockpit. Hoje não há via de escrita que produza
# isso (a `POST /file` força extensão da tabela; a de task deriva do
# magic-bytes sniff) e o `tailscale_identity` cobre as duas portas, então é
# defesa em profundidade e não buraco aberto.
#
# O mount NÃO pode ser restringido a `uploads/tasks` enquanto o cockpit v1
# viver: `apps/web/next.config.ts:21` faz rewrite de `/uploads/agents/:path*`
# pra cá, e `apps/web/components/chat-messages.tsx:108` renderiza a imagem do
# agente a partir desse caminho. Fechar aqui apaga a foto na tela que o Rica
# usa. Unificar nas duas portas é assunto da etapa 5 do anexo — ver
# `docs/anexo-imagem-composer-PLANO.md`.
_uploads_dir = Path(__file__).resolve().parent / "uploads"
_uploads_dir.mkdir(exist_ok=True)
app.mount("/uploads", StaticFiles(directory=str(_uploads_dir), html=False), name="uploads")


@app.middleware("http")
async def content_type_options(request: Request, call_next):
    """`nosniff` em tudo que sai da API, inclusive no mount estático acima.

    O `StaticFiles` do Starlette não aceita header extra, e é justamente ele
    que serve arquivo enviado por upload — o lugar onde adivinhação de tipo
    custa caro. Global em vez de por rota porque a regra não tem exceção: toda
    resposta daqui declara seu tipo, e nenhuma quer que o navegador discorde.
    """
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    return response
