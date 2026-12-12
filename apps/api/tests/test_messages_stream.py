"""JP-11 Fase 2 — SSE `GET /api/agents/{slug}/messages/stream`."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI

from db.store import GrupoBorgesDB
from orchestrator import jsonl_watcher
from routers import agents as agents_router
from services import claude_runtime
from services.session_reset import publish_session_reset


DANIEL = {
    "slug": "daniel",
    "name": "Daniel Singh",
    "role": "reviewer",
    "emoji": "DS",
    "tmux_session": "daniel",
    "workspace_path": "/tmp/daniel",
    "cli_default": "claude_code",
    "model_default": "opus",
    "capabilities": [],
    "can_review": [],
}


def _build_app(tmp_path: Path) -> tuple[FastAPI, GrupoBorgesDB]:
    jsonl_watcher.reset_subagent_state_for_tests()
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([DANIEL])

    async def get_agent(slug: str) -> dict[str, Any] | None:
        return db._get_agent(slug)

    async def latest_jsonl_session_id(agent_slug: str) -> str | None:
        return db._latest_jsonl_session_id(agent_slug)

    async def list_jsonl_message_events(
        agent_slug: str,
        *,
        session_id: str | None,
        since_id: int,
        limit: int,
        newest_first: bool = False,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        return db._list_jsonl_message_events(
            agent_slug, session_id, since_id, limit, newest_first, before_id
        )

    db.get_agent = get_agent  # type: ignore[method-assign]
    db.latest_jsonl_session_id = latest_jsonl_session_id  # type: ignore[method-assign]
    db.list_jsonl_message_events = list_jsonl_message_events  # type: ignore[method-assign]

    app = FastAPI()
    app.state.db = db
    app.state.agents_config = {"agents": [DANIEL]}
    app.include_router(agents_router.router, prefix="/api/agents")
    return app, db


def _payload(
    *,
    kind: str = "user",
    session_id: str = "sess-a",
    uuid: str = "uuid-a",
    parent_uuid: str | None = None,
    text: str = "olá",
    is_sidechain: bool = False,
    content: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    role = "assistant" if kind == "assistant" else "user"
    message: dict[str, Any] = {
        "role": role,
        "content": content if content is not None else [{"type": "text", "text": text}],
    }
    if kind == "assistant":
        message.update(
            {
                "id": f"msg-{uuid}",
                "model": "claude-opus-4-8",
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 1, "output_tokens": 2},
            }
        )
    return {
        "type": kind,
        "uuid": uuid,
        "parentUuid": parent_uuid,
        "sessionId": session_id,
        "isSidechain": is_sidechain,
        "userType": "external",
        "timestamp": "2026-05-16T03:56:24.353Z",
        "message": message,
    }


def _insert_jsonl(
    db: GrupoBorgesDB,
    *,
    kind: str = "user",
    session_id: str = "sess-a",
    uuid: str = "uuid-a",
    parent_uuid: str | None = None,
    text: str = "olá",
    is_sidechain: bool = False,
    content: list[dict[str, Any]] | None = None,
) -> int:
    payload = _payload(
        kind=kind,
        session_id=session_id,
        uuid=uuid,
        parent_uuid=parent_uuid,
        text=text,
        is_sidechain=is_sidechain,
        content=content,
    )
    jsonl_watcher.update_subagent_state_from_jsonl("daniel", payload, kind)
    return db._insert_task_event(
        f"jsonl:{kind}",
        None,
        "daniel",
        None,
        payload,
        None,
    ) or 0


def _insert_queue_operation(
    db: GrupoBorgesDB,
    *,
    operation: str,
    session_id: str = "sess-a",
    content: str | None = None,
) -> int:
    payload: dict[str, Any] = {
        "type": "queue-operation",
        "operation": operation,
        "timestamp": "2026-08-02T12:34:56.789Z",
        "sessionId": session_id,
    }
    if content is not None:
        payload["content"] = content
    return db._insert_task_event(
        "jsonl:queue-operation",
        None,
        "daniel",
        None,
        payload,
        None,
    ) or 0


def _insert_legacy_corrupt_event(
    db: GrupoBorgesDB, *, kind: str, payload: str
) -> int:
    with db._connect() as conn, conn:
        # Bancos atuais rejeitam payload inválido ao manter os índices JSON1.
        # Removê-los simula um banco legado/corrompido e mantém coberto o
        # fallback defensivo do reader sem alterar o schema de produção.
        conn.execute("DROP INDEX idx_events_agent_session_id")
        conn.execute("DROP INDEX idx_events_latest_session")
        cur = conn.execute(
            """
            INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, raw_jsonl, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (None, "daniel", None, kind, payload, None, 1778905912),
        )
        return int(cur.lastrowid)


def _parse_sse(blob: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for block in blob.replace("\r\n", "\n").split("\n\n"):
        event_name: str | None = None
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                data_lines.append(line.removeprefix("data:").strip())
        if event_name and data_lines:
            events.append((event_name, json.loads("\n".join(data_lines))))
    return events


async def _drive_stream(
    app: FastAPI,
    *,
    session_id: str | None = None,
    limit: int = 200,
    since_id: int = 0,
    recentes: bool = False,
    enxuto: bool = False,
    stop_after: str,
    stop_after_status: str | None = None,
    max_wait_s: float = 3.0,
) -> tuple[int, dict[str, str], list[tuple[str, dict[str, Any]]]]:
    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    request = SimpleNamespace(app=app, is_disconnected=is_disconnected)
    response = await agents_router.stream_agent_messages(
        "daniel",
        request,  # type: ignore[arg-type]
        session_id=session_id,
        limit=limit,
        since_id=since_id,
        recentes=recentes,
        enxuto=enxuto,
    )
    body_chunks: list[bytes] = []
    direct_events: list[tuple[str, dict[str, Any]]] = []

    def should_stop(event_name: str, data: dict[str, Any]) -> bool:
        if event_name != stop_after:
            return False
        return stop_after_status is None or data.get("status") == stop_after_status

    try:
        async def collect() -> None:
            async for chunk in response.body_iterator:
                if isinstance(chunk, dict):
                    event_name = str(chunk["event"])
                    data = json.loads(chunk["data"])
                    direct_events.append((event_name, data))
                    if should_stop(event_name, data):
                        break
                else:
                    body = chunk if isinstance(chunk, bytes) else chunk.encode()
                    body_chunks.append(body)
                    parsed = _parse_sse(
                        b"".join(body_chunks).decode("utf-8", errors="replace")
                    )
                    if any(should_stop(name, payload) for name, payload in parsed):
                        break

        await asyncio.wait_for(collect(), timeout=max_wait_s)
    finally:
        disconnected = True
        await response.body_iterator.aclose()

    headers = {k.decode(): v.decode() for k, v in response.raw_headers}
    blob = b"".join(body_chunks).decode("utf-8", errors="replace")
    return response.status_code, headers, direct_events + _parse_sse(blob)


@pytest.mark.asyncio
async def test_messages_stream_replay_and_schema_are_canonical(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(
        db,
        kind="user",
        session_id="sess-a",
        uuid="uuid-1",
        parent_uuid="parent-1",
        text="primeira",
    )
    _insert_jsonl(db, kind="assistant", session_id="sess-a", uuid="uuid-2", text="segunda")

    status, headers, events = await _drive_stream(
        app,
        session_id="sess-a",
        stop_after="replay-end",
    )

    assert status == 200
    assert headers["content-type"].startswith("text/event-stream")
    assert headers["cache-control"] == "no-cache"
    assert headers["connection"] == "keep-alive"
    assert headers["x-accel-buffering"] == "no"
    assert [name for name, _ in events] == [
        "replay-start",
        "message",
        "message",
        "replay-end",
    ]
    assert events[0][1] == {"session_id": "sess-a", "total": 2}

    message = events[1][1]
    assert message["kind"] == "user"
    assert message["parent_uuid"] == "parent-1"
    assert message["session_id"] == "sess-a"
    assert message["is_sidechain"] is False
    assert message["user_type"] == "external"
    assert message["timestamp"] == "2026-05-16T03:56:24.353Z"
    assert "parentUuid" not in message
    assert "sessionId" not in message
    assert message["message"]["content"] == [{"type": "text", "text": "primeira"}]
    assert events[-1][1]["last_id"] == events[2][1]["id"]


@pytest.mark.asyncio
async def test_messages_stream_emits_only_enqueued_queue_operations(
    tmp_path: Path,
) -> None:
    app, db = _build_app(tmp_path)
    first_id = _insert_jsonl(
        db,
        kind="user",
        session_id="sess-a",
        uuid="uuid-before-queue",
        text="antes",
    )
    with patch("db.store.time.time", return_value=1_775_100_000):
        queued_id = _insert_queue_operation(
            db,
            operation="enqueue",
            content="🎙 mensagem durante turno ativo",
        )
    _insert_queue_operation(db, operation="dequeue")
    _insert_queue_operation(db, operation="remove", content="não emitir")
    last_id = _insert_jsonl(
        db,
        kind="assistant",
        session_id="sess-a",
        uuid="uuid-after-queue",
        text="depois",
    )

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert [message["kind"] for message in messages] == [
        "user",
        "queued",
        "assistant",
    ]
    assert [message["id"] for message in messages] == [first_id, queued_id, last_id]
    assert messages[1] == {
        "id": queued_id,
        "kind": "queued",
        "uuid": None,
        "parent_uuid": None,
        "session_id": "sess-a",
        "is_sidechain": False,
        "user_type": None,
        "timestamp": "2026-08-02T12:34:56.789Z",
        "created_at": 1_775_100_000,
        "message": None,
        "agent_id": None,
        "tool_use_result": None,
        "content": "🎙 mensagem durante turno ativo",
    }
    assert events[-1][1]["last_id"] == last_id


@pytest.mark.asyncio
async def test_messages_stream_entrega_apenas_fim_de_turno_do_system(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    primeiro_id = _insert_jsonl(db, kind="user", uuid="uuid-primeiro")

    def inserir_system(uuid: str, subtipo: str, **campos: Any) -> int:
        payload = {
            "type": "system",
            "subtype": subtipo,
            "uuid": uuid,
            "parentUuid": "uuid-primeiro",
            "sessionId": "sess-a",
            "isSidechain": False,
            "timestamp": "2026-05-16T03:56:30.353Z",
            **campos,
        }
        return db._insert_task_event(
            "jsonl:system", None, "daniel", None, payload, None
        ) or 0

    inserir_system("uuid-local", "local_command", durationMs=99)
    inserir_system("uuid-compact", "compact_boundary", durationMs=88)
    inserir_system("uuid-sem-duracao", "turn_duration")
    inserir_system("uuid-duracao-invalida", "turn_duration", durationMs="1527")
    inserir_system("uuid-sidechain", "turn_duration", durationMs=55, isSidechain=True)
    with patch("db.store.time.time", return_value=1_775_000_000):
        fim_id = inserir_system("uuid-fim", "turn_duration", durationMs=1527, messageCount=23)
    ultimo_id = _insert_jsonl(db, kind="assistant", uuid="uuid-ultimo")

    _, _, events = await _drive_stream(app, session_id="sess-a", stop_after="replay-end")

    mensagens = [payload for nome, payload in events if nome == "message"]
    assert [m["id"] for m in mensagens] == [primeiro_id, fim_id, ultimo_id]
    assert mensagens[1] == {
        "id": fim_id,
        "kind": "system",
        "subtype": "turn_duration",
        "duration_ms": 1527,
        "uuid": "uuid-fim",
        "parent_uuid": "uuid-primeiro",
        "session_id": "sess-a",
        "is_sidechain": False,
        "user_type": None,
        "timestamp": "2026-05-16T03:56:30.353Z",
        "created_at": 1_775_000_000,
        "message": None,
        "agent_id": None,
        "tool_use_result": None,
    }
    assert events[0][1] == {"session_id": "sess-a", "total": 3}
    assert events[-1][1]["last_id"] == ultimo_id


@pytest.mark.asyncio
async def test_messages_stream_entrega_fim_de_turno_ao_vivo(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, kind="user", uuid="uuid-primeiro")
    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    request = SimpleNamespace(app=app, is_disconnected=is_disconnected)
    response = await agents_router.stream_agent_messages(
        "daniel", request, session_id="sess-a", limit=200, since_id=0
    )  # type: ignore[arg-type]
    fim_id = 0
    recebido: dict[str, Any] | None = None

    async def collect() -> None:
        nonlocal fim_id, recebido
        async for chunk in response.body_iterator:
            assert isinstance(chunk, dict)
            if chunk["event"] == "replay-end":
                fim_id = db._insert_task_event(
                    "jsonl:system", None, "daniel", None,
                    {
                        "type": "system", "subtype": "turn_duration",
                        "uuid": "uuid-fim", "sessionId": "sess-a",
                        "durationMs": 2048, "timestamp": "2026-05-16T03:56:30.353Z",
                    }, None,
                ) or 0
            elif chunk["event"] == "message":
                payload = json.loads(chunk["data"])
                if payload["kind"] == "system":
                    recebido = payload
                    return

    try:
        await asyncio.wait_for(collect(), timeout=3.0)
    finally:
        disconnected = True
        await response.body_iterator.aclose()

    assert recebido is not None
    assert recebido["id"] == fim_id
    assert recebido["session_id"] == "sess-a"
    assert recebido["subtype"] == "turn_duration"
    assert recebido["duration_ms"] == 2048
    assert recebido["message"] is None


@pytest.mark.parametrize("kind", ["user", "assistant", "attachment"])
@pytest.mark.asyncio
async def test_messages_stream_existing_kinds_are_unchanged(
    tmp_path: Path,
    kind: str,
) -> None:
    app, db = _build_app(tmp_path)
    payload = _payload(
        kind=kind,
        session_id="sess-existing",
        uuid=f"uuid-{kind}",
        parent_uuid="parent-existing",
        text=f"conteúdo {kind}",
        is_sidechain=True,
    )
    with patch("db.store.time.time", return_value=1_775_000_000):
        event_id = db._insert_task_event(
            f"jsonl:{kind}",
            None,
            "daniel",
            None,
            payload,
            None,
        )

    _, _, events = await _drive_stream(
        app,
        session_id="sess-existing",
        stop_after="replay-end",
    )

    messages = [event_payload for name, event_payload in events if name == "message"]
    assert messages == [
        {
            "id": event_id,
            "kind": kind,
            "uuid": f"uuid-{kind}",
            "parent_uuid": "parent-existing",
            "session_id": "sess-existing",
            "is_sidechain": True,
            "user_type": "external",
            "timestamp": "2026-05-16T03:56:24.353Z",
            "created_at": 1_775_000_000,
            "message": payload["message"],
            "agent_id": None,
            "tool_use_result": None,
        }
    ]


@pytest.mark.asyncio
async def test_messages_stream_since_id_returns_only_newer_events(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    first_id = _insert_jsonl(db, session_id="sess-a", uuid="uuid-1")
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-2")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        since_id=first_id,
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert [m["uuid"] for m in messages] == ["uuid-2"]
    assert events[0][1]["total"] == 1


@pytest.mark.asyncio
async def test_reconexao_informa_rewind_da_sessao_mesmo_sem_mensagens(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, uuid="mantida")
    cursor = _insert_jsonl(db, uuid="removida")
    rewind_id = db._insert_task_event("cockpit:rewind", None, "daniel", None, {
        "sessionId": "sess-a", "acao": "conversa", "ocultos": ["removida"],
    }, None)
    for sessao, acao in [("sess-b", "conversa"), ("sess-a", "codigo")]:
        db._insert_task_event("cockpit:rewind", None, "daniel", None, {
            "sessionId": sessao, "acao": acao, "ocultos": [],
        }, None)

    # Conexão nova, sem depender do aviso de reset em memória.
    app, _ = _build_app(tmp_path)
    _, _, events = await _drive_stream(
        app, session_id="sess-a", since_id=cursor, stop_after="replay-end",
    )
    assert events[0][1] == {"session_id": "sess-a", "total": 0, "rewind_id": rewind_id}
    _, _, cauda = await _drive_stream(
        app, session_id="sess-a", recentes=True, stop_after="replay-end",
    )
    assert cauda[0][1]["rewind_id"] == rewind_id
    assert [m["uuid"] for name, m in cauda if name == "message"] == ["mantida"]


@pytest.mark.asyncio
async def test_troca_informa_rewind_da_sessao_retomada(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-b", uuid="mantida")
    _insert_jsonl(db, session_id="sess-b", uuid="removida")
    rewind_id = db._insert_task_event("cockpit:rewind", None, "daniel", None, {
        "sessionId": "sess-b", "acao": "conversa", "ocultos": ["removida"],
    }, None)
    cursor = _insert_jsonl(db, session_id="sess-a", uuid="atual")
    troca = {"session_id": "sess-b", "motivo": "retomar"}
    # A abertura com cursor é vazia. A primeira mensagem já é da retomada.
    with patch.object(claude_runtime, "runtime_for_agent", return_value=None), patch(
        "routers.agents.operacao_conversa.trocas_desde", return_value=([troca], 1)
    ):
        _, _, events = await _drive_stream(app, since_id=cursor, stop_after="message")

    assert events[0] == ("replay-start", {"session_id": "sess-a", "total": 0})
    assert events[-3] == ("conversa-trocada", troca)
    assert events[-2] == ("replay-start", {
        "session_id": "sess-b", "total": 1, "rewind_id": rewind_id,
    })
    assert events[-1][1]["uuid"] == "mantida"


@pytest.mark.asyncio
async def test_messages_stream_since_id_greater_than_max_returns_empty_replay(
    tmp_path: Path,
) -> None:
    app, db = _build_app(tmp_path)
    last_id = _insert_jsonl(db, session_id="sess-a", uuid="uuid-1")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        since_id=last_id + 100,
        stop_after="replay-end",
    )

    assert [name for name, _ in events] == ["replay-start", "replay-end"]
    assert events[0][1] == {"session_id": "sess-a", "total": 0}
    assert events[-1][1]["last_id"] == last_id + 100


@pytest.mark.asyncio
async def test_messages_stream_agent_without_sessions_returns_null_session_id(
    tmp_path: Path,
) -> None:
    app, _ = _build_app(tmp_path)

    _, _, events = await _drive_stream(app, stop_after="replay-end")

    assert [name for name, _ in events] == ["replay-start", "replay-end"]
    assert events[0][1] == {"session_id": None, "total": 0}


@pytest.mark.asyncio
async def test_messages_stream_corrupt_payload_does_not_break_stream(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    app, db = _build_app(tmp_path)
    caplog.set_level("WARNING", logger="db.store")
    _insert_legacy_corrupt_event(db, kind="jsonl:user", payload="{not-json")

    with patch.object(
        claude_runtime, "read_runtime",
        AsyncMock(return_value=claude_runtime.ClaudeRuntime(None, None)),
    ):
        _, _, events = await _drive_stream(app, stop_after="replay-end")

    assert [name for name, _ in events] == ["replay-start", "replay-end"]
    assert events[0][1] == {"session_id": None, "total": 0}
    assert "payload JSON inválido em task_events.id=" in caplog.text


@pytest.mark.asyncio
async def test_messages_stream_filters_by_session_id(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-a")
    _insert_jsonl(db, session_id="sess-b", uuid="uuid-b")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-b",
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert [m["session_id"] for m in messages] == ["sess-b"]
    assert [m["uuid"] for m in messages] == ["uuid-b"]


@pytest.mark.asyncio
async def test_messages_stream_tags_synthetic_wakeup_dynamic(
    tmp_path: Path,
) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(
        db,
        session_id="sess-a",
        uuid="uuid-wakeup",
        text="<<autonomous-loop-dynamic>>",
    )

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert messages[0]["meta"]["kind"] == "wakeup-dynamic"
    assert messages[0]["meta"]["raw_text"] == "<<autonomous-loop-dynamic>>"


@pytest.mark.asyncio
async def test_messages_stream_default_session_is_latest_com_registro_ilegivel(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-a")
    _insert_jsonl(db, session_id="sess-b", uuid="uuid-b")

    with patch.object(
        claude_runtime, "read_runtime",
        AsyncMock(return_value=claude_runtime.ClaudeRuntime(None, None)),
    ):
        _, _, events = await _drive_stream(app, stop_after="replay-end")

    messages = [payload for name, payload in events if name == "message"]
    assert events[0][1]["session_id"] == "sess-b"
    assert [m["uuid"] for m in messages] == ["uuid-b"]


@pytest.mark.asyncio
async def test_messages_stream_limit_is_capped_at_500(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    for index in range(505):
        _insert_jsonl(db, session_id="sess-a", uuid=f"uuid-{index:03d}")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        limit=999,
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert events[0][1]["total"] == 500
    assert len(messages) == 500
    assert messages[0]["uuid"] == "uuid-000"
    assert messages[-1]["uuid"] == "uuid-499"


@pytest.mark.asyncio
async def test_messages_stream_recentes_replays_the_tail_not_the_head(
    tmp_path: Path,
) -> None:
    """`recentes=1` troca QUAL ponta do histórico o replay entrega.

    Sem ele o replay manda a cabeça (o teste acima: uuid-000..499) e o loop live
    puxa todo o resto — então `limit` dimensiona o primeiro lote, não o histórico
    que o cliente acumula. Foi isso que fez três níveis de medição (250/500/1000)
    convergirem para a mesma lista e invalidou duas rodadas.
    """
    app, db = _build_app(tmp_path)
    for index in range(505):
        _insert_jsonl(db, session_id="sess-a", uuid=f"uuid-{index:03d}")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        limit=10,
        recentes=True,
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert len(messages) == 10
    # A CAUDA, e ainda em ordem crescente: o cursor do SSE depende disso.
    assert messages[0]["uuid"] == "uuid-495"
    assert messages[-1]["uuid"] == "uuid-504"


@pytest.mark.asyncio
async def test_messages_stream_recentes_is_ignored_on_reconnect(tmp_path: Path) -> None:
    """Em reconexão o cliente quer o que PERDEU, em ordem — não a cauda.

    Pedir a cauda com cursor na mão abriria buraco no meio: os eventos entre o
    cursor e o início da cauda nunca chegariam, e o cliente não teria como saber.
    """
    app, db = _build_app(tmp_path)
    for index in range(20):
        _insert_jsonl(db, session_id="sess-a", uuid=f"uuid-{index:03d}")

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        limit=5,
        since_id=1,
        recentes=True,
        stop_after="replay-end",
    )

    messages = [payload for name, payload in events if name == "message"]
    assert [m["uuid"] for m in messages] == [f"uuid-{i:03d}" for i in range(1, 6)]


@pytest.mark.asyncio
async def test_messages_stream_heartbeat_after_replay(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-a")

    with patch("routers.agents._MESSAGES_STREAM_HEARTBEAT_S", 0.01), patch(
        "routers.agents._MESSAGES_STREAM_POLL_S", 0.01
    ):
        _, _, events = await _drive_stream(
            app,
            session_id="sess-a",
            stop_after="heartbeat",
        )

    assert [name for name, _ in events][:3] == ["replay-start", "message", "replay-end"]
    assert events[-1][0] == "heartbeat"
    assert isinstance(events[-1][1]["ts"], int)


@pytest.mark.asyncio
async def test_messages_stream_emits_session_reset_after_replay(tmp_path: Path) -> None:
    app, _ = _build_app(tmp_path)
    real_sleep = asyncio.sleep
    published = False

    async def publish_during_live_loop(_: float) -> None:
        nonlocal published
        if not published:
            published = True
            publish_session_reset(
                "daniel",
                {
                    "slug": "daniel",
                    "at": 1_775_100_000,
                    "reason": "relaunch-fresh",
                    "deleted": 4,
                },
            )
        await real_sleep(0)

    with patch("routers.agents.asyncio.sleep", new=publish_during_live_loop):
        _, _, events = await _drive_stream(
            app,
            stop_after="session-reset",
        )

    names = [name for name, _ in events]
    assert names.index("replay-end") < names.index("session-reset")
    assert events[-1] == (
        "session-reset",
        {
            "slug": "daniel",
            "at": 1_775_100_000,
            "reason": "relaunch-fresh",
            "deleted": 4,
        },
    )


@pytest.mark.asyncio
async def test_messages_stream_emits_subagent_active_status(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(
        db,
        kind="assistant",
        session_id="sess-a",
        uuid="sidechain-1",
        parent_uuid="toolu-parent-1",
        is_sidechain=True,
        text="subagent rodando",
    )

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        stop_after="subagent_status",
    )

    event_name, payload = events[-1]
    assert event_name == "subagent_status"
    assert payload["parent_uuid"] == "toolu-parent-1"
    assert payload["status"] == "active"
    assert isinstance(payload["started_at_ms"], int)
    assert isinstance(payload["last_seen_ms"], int)


@pytest.mark.asyncio
async def test_messages_stream_emits_subagent_completed_status(tmp_path: Path) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(
        db,
        kind="assistant",
        session_id="sess-a",
        uuid="sidechain-1",
        parent_uuid="toolu-parent-1",
        is_sidechain=True,
    )
    _insert_jsonl(
        db,
        kind="user",
        session_id="sess-a",
        uuid="tool-result-1",
        content=[
            {
                "type": "tool_result",
                "tool_use_id": "toolu-parent-1",
                "content": "done",
            }
        ],
    )

    _, _, events = await _drive_stream(
        app,
        session_id="sess-a",
        stop_after="subagent_status",
        stop_after_status="completed",
    )

    status_events = [payload for name, payload in events if name == "subagent_status"]
    assert status_events[-1]["parent_uuid"] == "toolu-parent-1"
    assert status_events[-1]["status"] == "completed"
    assert status_events[-1]["duration_ms"] >= 0
    assert isinstance(status_events[-1]["started_at_ms"], int)


@pytest.mark.asyncio
async def test_messages_stream_emits_subagent_stalled_after_30s(tmp_path: Path) -> None:
    app, _ = _build_app(tmp_path)
    jsonl_watcher.update_subagent_state_from_jsonl(
        "daniel",
        {
            "type": "assistant",
            "uuid": "sidechain-1",
            "parentUuid": "toolu-parent-1",
            "sessionId": "sess-a",
            "isSidechain": True,
            "message": {"role": "assistant", "content": []},
        },
        "assistant",
        now_ms=1_000,
    )

    with patch("routers.agents._MESSAGES_STREAM_SUBAGENT_STALL_SCAN_S", 0.01), patch(
        "routers.agents._MESSAGES_STREAM_POLL_S", 0.01
    ), patch("orchestrator.jsonl_watcher._now_ms", return_value=32_000):
        _, _, events = await _drive_stream(
            app,
            session_id="sess-a",
            stop_after="subagent_status",
            stop_after_status="stalled",
            max_wait_s=3.0,
        )

    stalled = [
        payload
        for name, payload in events
        if name == "subagent_status" and payload["status"] == "stalled"
    ]
    assert stalled[-1]["parent_uuid"] == "toolu-parent-1"
    assert stalled[-1]["started_at_ms"] == 1_000
    assert stalled[-1]["last_seen_ms"] == 1_000
    assert stalled[-1]["duration_ms"] == 31_000


def test_subagent_completed_uses_real_jsonl_shape() -> None:
    # Regressão pós-E2E vivo 2026-05-16: no JSONL real do Claude Code, o
    # tool_result.tool_use_id é o ID da Anthropic (toolu_xxx), NÃO o
    # parentUuid da msg. _subagent_state é indexado por parentUuid (uuid
    # de msg). Sem o mapa _subagent_task_tool_use, nunca casaria → chip
    # ficava em "active" pra sempre na UI. Esse teste reproduz o fluxo
    # real: assistant Task → sidechain → tool_result → completed.
    jsonl_watcher.reset_subagent_state_for_tests()

    assistant_uuid = "msg-uuid-task"
    tool_use_id = "toolu_real_01"

    # 1. Assistant principal emite tool_use Task
    jsonl_watcher.update_subagent_state_from_jsonl(
        "pavan",
        {
            "type": "assistant",
            "uuid": assistant_uuid,
            "sessionId": "sess-real",
            "isSidechain": False,
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": tool_use_id,
                    "name": "Task",
                    "input": {
                        "subagent_type": "general-purpose",
                        "description": "revisar UI",
                        "prompt": "checar pílula de subagente",
                    },
                }],
            },
        },
        "assistant",
        now_ms=1_000,
    )

    # 2. Subagent começa (sidechain com parentUuid = uuid da msg do assistant)
    jsonl_watcher.update_subagent_state_from_jsonl(
        "pavan",
        {
            "type": "assistant",
            "uuid": "sidechain-msg-1",
            "parentUuid": assistant_uuid,
            "sessionId": "sess-real",
            "isSidechain": True,
            "message": {"role": "assistant", "content": [{"type": "text", "text": "trabalhando"}]},
        },
        "assistant",
        now_ms=2_000,
    )

    assert assistant_uuid in jsonl_watcher._subagent_state.get("pavan", {})
    assert jsonl_watcher._subagent_state["pavan"][assistant_uuid]["agent_type"] == "general-purpose"

    # 3. Tool_result vem referenciando tool_use_id (NÃO parentUuid).
    #    Esse é o shape real do CC — antes do fix, mismatch silencioso.
    jsonl_watcher.update_subagent_state_from_jsonl(
        "pavan",
        {
            "type": "user",
            "uuid": "user-result",
            "parentUuid": "prev-msg",
            "sessionId": "sess-real",
            "isSidechain": False,
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": "..."}],
            },
        },
        "user",
        now_ms=5_000,
    )

    # Estado limpo, evento completed emitido
    assert assistant_uuid not in jsonl_watcher._subagent_state.get("pavan", {})
    events = jsonl_watcher._subagent_status_events.get("pavan", [])
    completed = [e for e in events if e["status"] == "completed"]
    assert len(completed) == 1
    assert completed[-1]["parent_uuid"] == assistant_uuid
    assert completed[-1]["duration_ms"] == 3_000
    assert completed[-1]["agent_type"] == "general-purpose"
    assert completed[-1]["description"] == "revisar UI"
    assert completed[-1]["prompt"] == "checar pílula de subagente"


def test_subagent_state_uses_agent_id_as_stable_identity() -> None:
    jsonl_watcher.reset_subagent_state_for_tests()

    prompt = "analisar pílula"
    agent_id = "agent-stable-1"
    jsonl_watcher.update_subagent_state_from_jsonl(
        "lucas",
        {
            "type": "assistant",
            "uuid": "task-msg-1",
            "isSidechain": False,
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu-agent-1",
                    "name": "Agent",
                    "input": {
                        "subagent_type": "code-reviewer",
                        "description": "revisar pílula",
                        "prompt": prompt,
                    },
                }],
            },
        },
        "assistant",
        now_ms=1_000,
    )
    jsonl_watcher.update_subagent_state_from_jsonl(
        "lucas",
        {
            "type": "user",
            "uuid": "side-user-1",
            "parentUuid": None,
            "isSidechain": True,
            "agentId": agent_id,
            "message": {"role": "user", "content": prompt},
        },
        "user",
        now_ms=2_000,
    )
    jsonl_watcher.update_subagent_state_from_jsonl(
        "lucas",
        {
            "type": "assistant",
            "uuid": "side-tool-1",
            "parentUuid": "different-parent",
            "isSidechain": True,
            "agentId": agent_id,
            "message": {
                "role": "assistant",
                "content": [{
                    "type": "tool_use",
                    "id": "toolu-bash",
                    "name": "Bash",
                    "input": {"description": "rodando validação"},
                }],
            },
        },
        "assistant",
        now_ms=3_000,
    )

    snapshot = jsonl_watcher.subagent_active_snapshot("lucas")
    assert len(snapshot) == 1
    assert snapshot[0]["parent_uuid"] == "side-user-1"
    assert snapshot[0]["agent_id"] == agent_id
    assert snapshot[0]["agent_type"] == "code-reviewer"
    assert snapshot[0]["description"] == "revisar pílula"
    assert snapshot[0]["current_tool"] == "Bash"
    assert snapshot[0]["current_tool_summary"] == "rodando validação"

    jsonl_watcher.update_subagent_state_from_jsonl(
        "lucas",
        {
            "type": "user",
            "uuid": "tool-result-1",
            "isSidechain": False,
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "toolu-agent-1", "content": "..."}],
            },
            "toolUseResult": {
                "status": "completed",
                "agentId": agent_id,
                "agentType": "code-reviewer",
                "totalDurationMs": 12_345,
                "totalTokens": 9876,
                "totalToolUseCount": 2,
            },
        },
        "user",
        now_ms=20_000,
    )

    assert jsonl_watcher.subagent_active_snapshot("lucas") == []
    completed = [
        e for e in jsonl_watcher._subagent_status_events.get("lucas", [])
        if e["status"] == "completed"
    ]
    assert completed[-1]["duration_ms"] == 12_345
    assert completed[-1]["total_tokens"] == 9876
    assert completed[-1]["total_tool_use_count"] == 2


def test_mark_stalled_subagents_emits_once_and_clears_state() -> None:
    # Regressão pós-review: stalled deve ser emitido UMA VEZ por parent_uuid
    # e o parent removido do state in-memory, senão (1) cada scan de 10s
    # re-emite o mesmo stalled e (2) o dict cresce monotônico em produção.
    jsonl_watcher.reset_subagent_state_for_tests()
    jsonl_watcher.update_subagent_state_from_jsonl(
        "daniel",
        {
            "type": "assistant",
            "uuid": "sidechain-once",
            "parentUuid": "toolu-once",
            "sessionId": "sess-once",
            "isSidechain": True,
            "message": {"role": "assistant", "content": []},
        },
        "assistant",
        now_ms=1_000,
    )

    first = jsonl_watcher.mark_stalled_subagents("daniel", now_ms=32_000)
    second = jsonl_watcher.mark_stalled_subagents("daniel", now_ms=42_000)
    third = jsonl_watcher.mark_stalled_subagents("daniel", now_ms=120_000)

    assert len(first) == 1
    assert first[0]["parent_uuid"] == "toolu-once"
    assert second == []
    assert third == []
    assert "toolu-once" not in jsonl_watcher._subagent_state.get("daniel", {})


def test_mark_stalled_keeps_native_subagent_inside_long_tool() -> None:
    jsonl_watcher.reset_subagent_state_for_tests()
    jsonl_watcher._subagent_state.setdefault("felipe", {})["subagent-long-tool"] = {
        "started_at_ms": 1_000,
        "last_seen_ms": 1_000,
        "current_tool": "Bash",
        "current_tool_summary": "until-loop",
    }

    stalled = jsonl_watcher.mark_stalled_subagents("felipe", now_ms=61_000)

    assert stalled == []
    assert "subagent-long-tool" in jsonl_watcher._subagent_state.get("felipe", {})


@pytest.mark.asyncio
async def test_messages_stream_reanchors_when_clear_opens_new_session(
    tmp_path: Path,
) -> None:
    """`/clear` abre outra sessão no CC — o stream tem de segui-la.

    Sem isto o gerador fica preso na sessão de quando o cliente conectou e a
    tela do Rica congela até o F5.
    """
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-a", text="antes do clear")

    real_sleep = asyncio.sleep
    deu_clear = False

    async def clear_no_meio(_: float) -> None:
        nonlocal deu_clear
        if not deu_clear:
            deu_clear = True
            _insert_jsonl(db, session_id="sess-b", uuid="uuid-b", text="/clear")
        await real_sleep(0)

    with patch("routers.agents._MESSAGES_STREAM_SESSION_SCAN_S", 0), patch(
        "routers.agents.asyncio.sleep", new=clear_no_meio
    ):
        _, _, events = await _drive_stream(app, stop_after="session-reset")

    assert events[-1][0] == "session-reset"
    assert events[-1][1]["session_id"] == "sess-b"


@pytest.mark.asyncio
async def test_messages_stream_entrega_a_sessao_nova_na_mesma_conexao(
    tmp_path: Path,
) -> None:
    """Re-ancorar não é só avisar: o v1 não escuta `session-reset` e só
    descongela se as mensagens novas vierem por este mesmo stream."""
    app, db = _build_app(tmp_path)
    id_antes = _insert_jsonl(db, session_id="sess-a", uuid="uuid-a", text="antes do clear")

    real_sleep = asyncio.sleep
    deu_clear = False

    async def clear_no_meio(_: float) -> None:
        nonlocal deu_clear
        if not deu_clear:
            deu_clear = True
            _insert_jsonl(db, session_id="sess-b", uuid="uuid-b", text="depois do clear")
        await real_sleep(0)

    # `since_id` no evento anterior deixa o replay vazio — assim a primeira
    # `message` do stream é necessariamente a que chegou DEPOIS do clear.
    with patch("routers.agents._MESSAGES_STREAM_SESSION_SCAN_S", 0), patch(
        "routers.agents.asyncio.sleep", new=clear_no_meio
    ):
        _, _, events = await _drive_stream(
            app, since_id=id_antes, stop_after="message", max_wait_s=3.0
        )

    uuids = [payload["uuid"] for name, payload in events if name == "message"]
    assert uuids == ["uuid-b"]


@pytest.mark.asyncio
async def test_messages_stream_keeps_pinned_session_when_client_asked_for_one(
    tmp_path: Path,
) -> None:
    """Cliente que pediu uma sessão quer AQUELA sessão — histórico não muda
    debaixo de quem foi buscá-lo."""
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, session_id="sess-a", uuid="uuid-a", text="antes do clear")

    real_sleep = asyncio.sleep
    deu_clear = False

    async def clear_no_meio(_: float) -> None:
        nonlocal deu_clear
        if not deu_clear:
            deu_clear = True
            _insert_jsonl(db, session_id="sess-b", uuid="uuid-b", text="/clear")
        await real_sleep(0)

    with patch("routers.agents._MESSAGES_STREAM_SESSION_SCAN_S", 0), patch(
        "routers.agents._MESSAGES_STREAM_HEARTBEAT_S", 0.01
    ), patch("routers.agents.asyncio.sleep", new=clear_no_meio):
        _, _, events = await _drive_stream(
            app, session_id="sess-a", stop_after="heartbeat"
        )

    assert [name for name, _ in events].count("session-reset") == 0
    assert all(payload["uuid"] != "uuid-b" for name, payload in events if name == "message")


_THINKING_ASSINADO = [
    {"type": "thinking", "thinking": "", "signature": "s" * 500},
    {"type": "text", "text": "resposta"},
]


@pytest.mark.asyncio
async def test_messages_stream_sem_enxuto_entrega_evento_inteiro(tmp_path: Path) -> None:
    """O v1 não passa `enxuto`: recebe assinatura e usage como sempre."""
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, kind="assistant", uuid="uuid-1", content=_THINKING_ASSINADO)

    _, _, events = await _drive_stream(app, session_id="sess-a", stop_after="replay-end")

    message = next(data for name, data in events if name == "message")
    assert message["message"]["usage"] == {"input_tokens": 1, "output_tokens": 2}
    assert message["message"]["content"][0]["signature"] == "s" * 500


@pytest.mark.asyncio
async def test_messages_stream_enxuto_tira_signature_e_usage_no_replay_e_no_live(
    tmp_path: Path,
) -> None:
    app, db = _build_app(tmp_path)
    _insert_jsonl(db, kind="assistant", uuid="uuid-1", content=_THINKING_ASSINADO)

    disconnected = False

    async def is_disconnected() -> bool:
        return disconnected

    request = SimpleNamespace(app=app, is_disconnected=is_disconnected)
    response = await agents_router.stream_agent_messages(
        "daniel",
        request,  # type: ignore[arg-type]
        session_id="sess-a",
        limit=200,
        since_id=0,
        recentes=False,
        enxuto=True,
    )
    mensagens: list[dict[str, Any]] = []

    async def collect() -> None:
        live_inserido = False
        async for chunk in response.body_iterator:
            assert isinstance(chunk, dict)
            if chunk["event"] == "message":
                mensagens.append(json.loads(chunk["data"]))
                if len(mensagens) == 2:
                    return
            elif chunk["event"] == "replay-end" and not live_inserido:
                live_inserido = True
                _insert_jsonl(db, kind="assistant", uuid="uuid-2", content=_THINKING_ASSINADO)

    try:
        await asyncio.wait_for(collect(), timeout=3.0)
    finally:
        disconnected = True
        await response.body_iterator.aclose()

    assert [m["uuid"] for m in mensagens] == ["uuid-1", "uuid-2"]
    for m in mensagens:
        assert "usage" not in m["message"]
        assert m["message"]["stop_reason"] == "end_turn"
        assert m["message"]["content"] == [
            {"type": "thinking", "thinking": ""},
            {"type": "text", "text": "resposta"},
        ]


@pytest.mark.asyncio
async def test_messages_before_id_pagina_na_ordem_do_replay_e_sinaliza_fim(tmp_path: Path) -> None:
    import httpx

    app, db = _build_app(tmp_path)
    primeiro = _insert_jsonl(db, uuid="primeiro")
    segundo = _insert_jsonl(db, uuid="segundo", kind="assistant")
    outra = _insert_jsonl(db, session_id="sess-b", uuid="outra")
    _insert_jsonl(db, uuid="residuo", text="<command-name>/clear</command-name>")
    terceiro = _insert_jsonl(db, uuid="terceiro")
    cursor = _insert_jsonl(db, uuid="cursor")
    _insert_jsonl(db, uuid="depois")
    # Recuperado tarde pelo watcher, vem ANTES de todos, apesar do id maior.
    antigo = _payload(uuid="antigo")
    antigo["timestamp"] = "2026-05-15T00:00:00Z"
    recuperado = db._insert_task_event("jsonl:user", None, "daniel", None, antigo, None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        async def pagina(antes: int) -> dict:
            resp = await client.get("/api/agents/daniel/messages", params={
                "sessionId": "sess-a", "before_id": antes, "limit": 2, "enxuto": 1,
            })
            assert resp.status_code == 200
            return resp.json()

        uma = await pagina(cursor)
        assert [m["id"] for m in uma["messages"]] == [segundo, terceiro]
        assert "usage" not in uma["messages"][0]["message"]
        assert uma["has_more"] is True
        duas = await pagina(segundo)
        assert [m["id"] for m in duas["messages"]] == [recuperado, primeiro]
        assert duas["has_more"] is False  # página cheia, mas acabou
        assert await pagina(recuperado) == {"messages": [], "has_more": False}
        assert await pagina(outra) == {"messages": [], "has_more": False}
