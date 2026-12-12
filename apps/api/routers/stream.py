"""
GET /api/stream — SSE com tail do task_events.
Só a frota pede ?projecao=atividade. Recibos de entrega e v1 usam o evento completo.

MVP: polling no DB a cada `settings.stream.poll_interval_ms`. Suficiente pra
poucos clientes simultâneos (cockpit é uso interno). Trocar por push (queue
alimentada pelo escritor) só quando UI travar.

Disconnect detection: poll explícito via `request.is_disconnected()`.
Keepalive: ping do sse-starlette a cada `keepalive_seconds`.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Request
from sse_starlette import EventSourceResponse

from services import claude_runtime

router = APIRouter()


async def _event_generator(request: Request) -> AsyncGenerator[dict, None]:
    db = request.app.state.db
    settings = request.app.state.settings
    poll_seconds = settings.poll_interval_ms / 1000.0
    config = getattr(request.app.state, "agents_config", None) or {}
    agentes_cc = {
        agent["slug"]: agent for agent in config.get("agents", [])
        if (agent.get("cli_default") or "claude_code") == "claude_code"
    }

    # Honra Last-Event-ID do EventSource pra reconnect sem gap.
    last_id_header = request.headers.get("last-event-id")
    # O POST pode terminar depois de o watcher publicar a confirmação. O
    # since_id explícito inclui esse intervalo; reconexão honra Last-Event-ID.
    since_id = request.query_params.get("since_id")
    atividade = request.query_params.get("projecao") == "atividade"
    try:
        last_id = int(last_id_header or since_id or 0)
    except ValueError:
        last_id = 0
    if last_id <= 0 and since_id is None:
        last_id = await db.max_event_id()

    while True:
        if await request.is_disconnected():
            break

        events = await db.list_events_after(last_id, limit=200, atividade=atividade)
        sessoes: dict[str, str | None] = {}
        for ev in events:
            last_id = ev["id"]
            slug = ev["agent_slug"]
            kind = ev["kind"]
            if slug in agentes_cc and kind.startswith(("hook:", "jsonl:")):
                # O card usa estes eventos para realçar a atividade. O cursor
                # avança também sobre os eventos que ficaram só na auditoria.
                if slug not in sessoes:
                    runtime = await claude_runtime.runtime_for_agent(agentes_cc[slug])
                    sessoes[slug] = runtime.session_id if runtime is not None else None
                payload = ev["payload"]
                campo = "session_id" if kind.startswith("hook:") else "sessionId"
                confirmada = sessoes[slug]
                if confirmada and isinstance(payload, dict) and payload.get(campo, confirmada) != confirmada:
                    continue
            if atividade:
                del ev["payload"]  # só restavam os identificadores de sessão
            yield {
                "id": str(ev["id"]),
                "event": kind,
                "data": json.dumps(ev, ensure_ascii=False, default=str),
            }

        await asyncio.sleep(poll_seconds)


@router.get("")
async def stream(request: Request):
    settings = request.app.state.settings
    return EventSourceResponse(
        _event_generator(request),
        ping=settings.keepalive_seconds,
    )
