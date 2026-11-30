from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routers.hooks import _hook_lifecycle


AGENT = {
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


def _setup_db(tmp_path: Path):
    from db.store import GrupoBorgesDB

    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([AGENT])
    return db


@pytest.mark.parametrize(
    ("event_kind", "payload", "expected"),
    [
        ("SessionStart", {}, ("ocioso", "sessão iniciada")),
        ("UserPromptSubmit", {"prompt": "executa a missão"}, ("trabalhando", "executa a missão")),
        (
            "PreToolUse",
            {"tool_name": "Edit", "tool_input": {"file_path": "apps/api/routers/hooks.py"}},
            ("trabalhando", "apps/api/routers/hooks.py"),
        ),
        (
            "PreToolUse",
            {"tool_name": "Bash", "tool_input": {"command": "uv run pytest tests/test_hooks.py"}},
            ("trabalhando", "uv run pytest tests/test_hooks.py"),
        ),
        (
            "PreToolUse",
            {"tool_name": "WebSearch", "tool_input": {"query": "FastAPI SSE docs"}},
            ("trabalhando", "FastAPI SSE docs"),
        ),
        ("PostToolUse", {"tool_name": "Edit"}, ("trabalhando", "Edit")),
        ("PostToolUseFailure", {"tool_name": "Bash"}, ("aguardando", "Bash")),
        ("SubagentStart", {"agent_type": "general-purpose"}, ("trabalhando", "general-purpose")),
        ("SubagentStop", {"agent_type": "general-purpose"}, ("trabalhando", "general-purpose")),
        ("Stop", {}, ("ocioso", "passou a bola")),
        ("StopFailure", {"reason": "precisa de input"}, ("aguardando", "precisa de input")),
        ("UnknownEvent", {}, ("trabalhando", "UnknownEvent")),
    ],
)
def test_hook_lifecycle_returns_4_states_only(
    event_kind: str,
    payload: dict,
    expected: tuple[str, str],
) -> None:
    status, detail = _hook_lifecycle(event_kind, payload)
    assert (status, detail) == expected
    assert status in {"ocioso", "trabalhando", "aguardando"}


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        (
            {
                "last_seen": None,
                "session_present": False,
                "agent_process_present": False,
                "now": 1_000,
            },
            "offline",
        ),
        (
            {
                "last_seen": 950,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "trabalhando",
                "lifecycle_updated_at": 950,
                "now": 1_000,
            },
            "trabalhando",
        ),
        (
            {
                "last_seen": 950,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "aguardando",
                "lifecycle_updated_at": 100,
                "now": 1_000,
            },
            "ocioso",
        ),
        (
            {
                "last_seen": 950,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "ocioso",
                "lifecycle_updated_at": 950,
                "now": 1_000,
            },
            "ocioso",
        ),
        (
            {
                "last_seen": 950,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "trabalhando",
                "lifecycle_updated_at": 100,
                "now": 1_000,
            },
            "ocioso",
        ),
        (
            {
                "last_seen": 950,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "offline",
                "lifecycle_updated_at": 950,
                "now": 1_000,
            },
            "offline",
        ),
        (
            {
                "last_seen": 100,
                "session_present": True,
                "agent_process_present": True,
                "lifecycle_status": "trabalhando",
                "lifecycle_updated_at": 950,
                "now": 1_000,
            },
            "trabalhando",
        ),
    ],
)
def test_derive_agent_status_4_values(kwargs: dict, expected: str) -> None:
    from db.store import derive_agent_status

    status = derive_agent_status(**kwargs)
    assert status == expected
    assert status in {"ocioso", "trabalhando", "aguardando", "offline"}


def test_stale_lifecycle_with_live_claude_process_is_idle() -> None:
    from db.store import derive_agent_status

    assert derive_agent_status(
        100,
        session_present=True,
        agent_process_present=True,
        lifecycle_status="trabalhando",
        lifecycle_updated_at=100,
        now=1_000,
    ) == "ocioso"


def test_tmux_session_without_agent_process_is_offline() -> None:
    from db.store import derive_agent_status

    assert derive_agent_status(
        100,
        session_present=True,
        agent_process_present=False,
        lifecycle_status="trabalhando",
        lifecycle_updated_at=100,
        now=1_000,
    ) == "offline"


def test_missing_tmux_session_is_offline() -> None:
    from db.store import derive_agent_status

    assert derive_agent_status(
        950,
        session_present=False,
        agent_process_present=False,
        lifecycle_status="trabalhando",
        lifecycle_updated_at=950,
        now=1_000,
    ) == "offline"


@pytest.mark.parametrize("lifecycle_status", ["trabalhando", "aguardando"])
def test_fresh_lifecycle_with_tmux_session_is_preserved(
    lifecycle_status: str,
) -> None:
    from db.store import derive_agent_status

    assert derive_agent_status(
        950,
        session_present=True,
        agent_process_present=True,
        lifecycle_status=lifecycle_status,
        lifecycle_updated_at=950,
        now=1_000,
    ) == lifecycle_status


def test_derive_lifecycle_from_jsonl_assistant_end_turn() -> None:
    from db.store import derive_lifecycle_from_event

    payload = {"message": {"stop_reason": "end_turn", "content": []}}
    status, detail = derive_lifecycle_from_event("jsonl:assistant", payload)
    assert status == "ocioso"
    assert detail == "passou a bola"


def test_derive_lifecycle_jsonl_assistant_tool_use_marks_trabalhando() -> None:
    """assistant com tool_use (sem end_turn) deve marcar trabalhando — DS-52."""
    from db.store import derive_lifecycle_from_event

    payload = {
        "message": {
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
        },
    }
    status, detail = derive_lifecycle_from_event("jsonl:assistant", payload)
    assert status == "trabalhando"
    assert detail == "tool_use"


def test_derive_lifecycle_jsonl_assistant_end_turn_beats_tool_use() -> None:
    """end_turn ainda vence mesmo se houver tool_use no conteúdo — não deve regressar."""
    from db.store import derive_lifecycle_from_event

    payload = {
        "message": {
            "stop_reason": "end_turn",
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
        },
    }
    status, detail = derive_lifecycle_from_event("jsonl:assistant", payload)
    assert status == "ocioso"
    assert detail == "passou a bola"


def test_jsonl_watcher_assistant_tool_use_marks_trabalhando() -> None:
    """Simetria: _jsonl_lifecycle no watcher marca trabalhando pra tool_use — DS-52."""
    from orchestrator.jsonl_watcher import _jsonl_lifecycle

    payload = {
        "type": "assistant",
        "message": {
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
        },
    }
    status, detail = _jsonl_lifecycle(payload, "assistant")
    assert status == "trabalhando"
    assert detail == "tool_use"


def test_jsonl_watcher_assistant_end_turn_beats_tool_use() -> None:
    """Simetria watcher: end_turn ainda vence mesmo com tool_use no conteúdo."""
    from orchestrator.jsonl_watcher import _jsonl_lifecycle

    payload = {
        "type": "assistant",
        "message": {
            "stop_reason": "end_turn",
            "content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ls"}}],
        },
    }
    status, detail = _jsonl_lifecycle(payload, "assistant")
    assert status == "ocioso"
    assert detail == "passou a bola"


async def test_hook_e_jsonl_paralelos_so_entram_na_auditoria(tmp_path, monkeypatch) -> None:
    import json
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from orchestrator.jsonl_watcher import JsonlWatcher, encoded_cwd
    from routers import hooks, stream
    from services import claude_runtime

    atual = "11111111-1111-4111-8111-111111111111"
    paralela = "22222222-2222-4222-8222-222222222222"
    monkeypatch.setattr(
        claude_runtime, "read_runtime",
        AsyncMock(return_value=claude_runtime.ClaudeRuntime(atual, "idle")),
    )
    db = _setup_db(tmp_path)
    app = FastAPI()
    app.state.db = db
    app.state.agents_config = {"agents": [AGENT]}
    app.include_router(hooks.router, prefix="/hooks")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://cockpit") as client:
        for kind, sid, esperado in (
            ("UserPromptSubmit", paralela, None),
            ("UserPromptSubmit", atual, "trabalhando"),
            ("Stop", paralela, "trabalhando"),
        ):
            resposta = await client.post(f"/hooks/{kind}", json={
                "hook_event_name": kind, "session_id": sid, "cwd": AGENT["workspace_path"],
            })
            assert resposta.status_code == 200
            agent = await db.get_agent(AGENT["slug"])
            assert agent["lifecycle_status"] == esperado
            frota = await db.fleet_snapshot(
                sparkline_hours=1, active_tmux_sessions={"daniel"},
                active_claude_process_sessions={"daniel"},
            )
            assert frota["agents"][0]["status"] == (esperado or "ocioso")

    watcher = JsonlWatcher(claude_projects_dir=str(tmp_path), agents=[AGENT], db=db)
    pasta = tmp_path / encoded_cwd(AGENT["workspace_path"])
    pasta.mkdir()
    for sid in (paralela, atual):
        path = pasta / f"{sid}.jsonl"
        path.write_text(json.dumps({
            "type": "assistant", "uuid": sid, "sessionId": sid,
            "message": {"stop_reason": "end_turn", "content": []},
        }) + "\n")
        await watcher._process_jsonl(path)
        agent = await db.get_agent(AGENT["slug"])
        assert agent["lifecycle_status"] == ("ocioso" if sid == atual else "trabalhando")

    events = await db.list_events_after(0)
    assert [(e["kind"], e["payload"].get("session_id", e["payload"].get("sessionId"))) for e in events] == [
        ("hook:UserPromptSubmit", paralela),
        ("hook:UserPromptSubmit", atual),
        ("hook:Stop", paralela),
        ("jsonl:assistant", paralela),
        ("jsonl:assistant", atual),
    ]

    app.state.settings = SimpleNamespace(poll_interval_ms=0)
    request = SimpleNamespace(
        app=app, headers={}, query_params={"since_id": "0"},
        is_disconnected=AsyncMock(side_effect=[False, True]),
    )
    publicados = [event["id"] async for event in stream._event_generator(request)]
    assert publicados == [str(events[1]["id"]), str(events[4]["id"])]
