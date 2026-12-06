import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from routers import agents, fleet
from services import claude_runtime as runtime

SID = "11111111-1111-4111-8111-111111111111"


@pytest.mark.parametrize("cwd,pid,expected", [("/workspace", 321, True), ("/other", 321, False), ("/workspace", 322, False)])
def test_registro_precisa_pertencer_ao_pid_e_workspace(monkeypatch, tmp_path, cwd, pid, expected):
    sessions = tmp_path / ".claude/sessions"
    sessions.mkdir(parents=True)
    (sessions / "321.json").write_text(json.dumps(dict(pid=pid, cwd=cwd, sessionId=SID, status="idle")))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(Path, "read_bytes", lambda _: b"/usr/bin/claude\0--model\0haiku\0")
    result = SimpleNamespace(returncode=0, stdout=["321 0"])
    server = SimpleNamespace(cmd=lambda *_, **__: result)
    with (patch.object(runtime.tmux_driver, "_server_for", return_value=server),
          patch.object(runtime.tmux_driver, "_pane_owner_pids", return_value={321})):
        found = runtime._read_runtime("teste", "/workspace")
    assert found == (runtime.ClaudeRuntime(SID, "idle") if expected else runtime.ClaudeRuntime(None, None))


async def test_gaveta_usa_sessao_viva_sem_evento_no_banco(monkeypatch):
    monkeypatch.setattr(agents, "get_settings", lambda: SimpleNamespace(local_claude_telemetry=True))
    db = SimpleNamespace(get_agent=AsyncMock(return_value=dict(tmux_session="teste", workspace_path="/workspace")))
    with (patch.object(runtime, "read_runtime", AsyncMock(return_value=runtime.ClaudeRuntime(SID, "idle"))),
          patch.object(runtime, "read_status", return_value=dict(session_id=SID))):
        status = await agents._load_cc_status(db, "teste")
    assert status.session_id == SID and not status.fell_back


async def test_sidebar_usa_modelo_contexto_e_estado_da_sessao_viva(monkeypatch):
    monkeypatch.setattr(fleet, "get_settings", lambda: SimpleNamespace(local_claude_telemetry=True))
    agent = dict(slug="teste", tmux_session="teste", workspace_path="/workspace", context_pct=99)
    with (patch.object(runtime, "read_runtime", AsyncMock(return_value=runtime.ClaudeRuntime(SID, "busy"))),
          patch.object(runtime, "read_status", return_value=dict(model=dict(id="claude-haiku-5-5"))),
          patch.object(fleet, "_read_cc_context", return_value=(18, 36000, 123))):
        await fleet._hydrate_cc_context_pct(SimpleNamespace(), [agent])
    assert agent["state_model"] == "claude-haiku-5-5"
    assert agent["context_pct"] == 18 and agent["context_tokens"] == 36000
    assert agent["status"] == agent["lifecycle_status"] == "trabalhando"


async def test_sem_processo_nao_usa_contexto_anterior(monkeypatch):
    monkeypatch.setattr(fleet, "get_settings", lambda: SimpleNamespace(local_claude_telemetry=True))
    agent = dict(slug="teste", tmux_session="teste", workspace_path="/workspace", context_pct=99)
    with patch.object(runtime, "read_runtime", AsyncMock(return_value=None)):
        await fleet._hydrate_cc_context_pct(SimpleNamespace(), [agent])
    assert agent["context_pct"] is None and agent["context_tokens"] is None


def test_registro_segue_o_foreground_do_pane_atraves_do_wrapper(monkeypatch, tmp_path):
    sessions = tmp_path / ".claude/sessions"
    sessions.mkdir(parents=True)
    for pid, sid in ((323, SID), (324, "22222222-2222-4222-8222-222222222222")):
        (sessions / f"{pid}.json").write_text(json.dumps({
            "pid": pid, "cwd": "/workspace", "sessionId": sid, "kind": "interactive",
        }))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    cmdlines = {
        "/proc/322/cmdline": b"wrapper\0",
        "/proc/323/cmdline": b"claude\0",
        "/proc/323/environ": b"",
    }
    monkeypatch.setattr(Path, "read_bytes", lambda path: cmdlines[str(path)])
    ler = Path.read_text
    monkeypatch.setattr(
        Path, "read_text",
        lambda path: "323 324" if str(path) == "/proc/322/task/322/children" else ler(path),
    )
    monkeypatch.setattr(runtime.os, "getpgid", lambda pid: {323: 322, 324: 324}[pid])
    result = SimpleNamespace(returncode=0, stdout=["321 0"])
    server = SimpleNamespace(cmd=lambda *_, **__: result)
    with (patch.object(runtime.tmux_driver, "_server_for", return_value=server),
          patch.object(runtime.tmux_driver, "_pane_owner_pids", return_value={321, 322})):
        assert runtime._read_runtime("teste", "/workspace") == runtime.ClaudeRuntime(SID, None)


@pytest.mark.parametrize("segundo_pane", [b"bash\0", b"claude\0--print\0", b"claude\0"])
def test_runtime_varre_todas_as_janelas_e_exige_um_claude_interativo(monkeypatch, segundo_pane):
    cmdlines = {"/proc/321/cmdline": b"claude\0", "/proc/322/cmdline": segundo_pane}
    monkeypatch.setattr(Path, "read_bytes", lambda path: cmdlines[str(path)])
    monkeypatch.setattr(Path, "read_text", lambda _: "")
    monkeypatch.setattr(runtime.tmux_driver, "_pane_owner_pids", lambda pid: {pid})
    monkeypatch.setattr(runtime, "_read_registration", lambda *_: runtime.ClaudeRuntime(SID, "idle"))
    with patch.object(runtime.tmux_driver, "_server_for") as server:
        cmd = server.return_value.cmd
        cmd.return_value = SimpleNamespace(returncode=0, stdout=["321 0", "322 0"])
        found = runtime._read_runtime("teste", "/workspace")
        cmd.assert_called_once_with("list-panes", "-s", "-F", "#{pane_pid} #{pane_dead}", target="=teste")
    assert found == (
        runtime.ClaudeRuntime(None, None) if segundo_pane == b"claude\0"
        else runtime.ClaudeRuntime(SID, "idle")
    )


async def test_runtime_cache_compartilha_busca_e_rele_registro(monkeypatch):
    now = 0.0
    monkeypatch.setattr(runtime, "monotonic", lambda: now)
    monkeypatch.setattr(runtime, "_pane_cache", {})
    monkeypatch.setattr(runtime, "_pane_locks", {})
    agent = dict(slug="cache", tmux_session="teste", workspace_path="/workspace")
    inicial = runtime.ClaudeRuntime(SID, "busy")
    novo = runtime.ClaudeRuntime("22222222-2222-4222-8222-222222222222", "idle")
    with (patch.object(runtime, "_find_pane_claudes", return_value=(321,)) as discover,
          patch.object(runtime, "_read_registration", return_value=inicial) as registration):
        assert await asyncio.gather(*(runtime.runtime_for_agent(agent) for _ in range(4))) == [inicial] * 4
        discover.assert_called_once_with("teste")
        registration.return_value = novo
        assert await runtime.runtime_for_agent(agent) == novo
        discover.assert_called_once_with("teste")
        now = 2
        assert await runtime.runtime_for_agent(agent) == novo
        assert discover.call_count == 2


async def test_telemetry_local_com_registro_ilegivel_usa_sessao_do_banco(monkeypatch):
    settings = SimpleNamespace(local_claude_telemetry=True)
    monkeypatch.setattr(agents, "get_settings", lambda: settings)
    monkeypatch.setattr(fleet, "get_settings", lambda: settings)
    agent = dict(slug="teste", tmux_session="teste", workspace_path="/workspace")
    db = SimpleNamespace(get_agent=AsyncMock(return_value=agent), latest_jsonl_session_id=AsyncMock(return_value=SID))
    with (patch.object(runtime, "read_runtime", AsyncMock(return_value=runtime.ClaudeRuntime(None, None))),
          patch.object(runtime, "read_status", return_value={"session_id": SID, "effort": {"level": "high"}}),
          patch.object(fleet, "_read_cc_context", return_value=(18, 36000, 123))):
        status = await agents._load_cc_status(db, "teste")
        confirmou, _ = await agents._claude_effort_convergiu(db, "teste", "high", status)
        await fleet._hydrate_cc_context_pct(db, [agent])
    assert status.session_id == SID and not status.fell_back
    assert agents._nivel_da_sessao_viva(status) is None and not confirmou
    assert agent["context_pct"] == 18 and agent["context_tokens"] == 36000
