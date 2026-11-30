"""Associa telemetria à conversa do processo vivo, sem escolher por mtime."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import NamedTuple

from services import tmux_driver


class ClaudeRuntime(NamedTuple):
    session_id: str | None
    status: str | None


def _read_registration(pid: int, workspace: Path) -> ClaudeRuntime:
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        config_dir = next(
            (Path(os.fsdecode(item.partition(b"=")[2])) for item in env
             if item.startswith(b"CLAUDE_CONFIG_DIR=") and item.partition(b"=")[2]),
            Path.home() / ".claude",
        )
        data = json.loads((config_dir / "sessions" / f"{pid}.json").read_text())
        sid = data.get("sessionId")
        if (data.get("pid") == pid and data.get("kind", "interactive") == "interactive"
                and isinstance(sid, str) and tmux_driver._SESSION_ID_PATTERN.fullmatch(sid)
                and Path(data["cwd"]).resolve() == workspace):
            status = data.get("status")
            return ClaudeRuntime(sid, status if status in ("idle", "busy") else None)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return ClaudeRuntime(None, None)


def _read_runtime(session: str, workspace: str) -> ClaudeRuntime | None:
    server = tmux_driver._server_for(session)
    result = server.cmd(
        "display-message", "-p", "#{pane_pid} #{pane_dead} #{pane_current_command}",
        target=f"={session}:",
    )
    if result.returncode != 0:
        error = " ".join(result.stderr).lower()
        if any(reason in error for reason in (
            "can't find session", "no sessions", "no server running", "no such file or directory",
        )):
            return None
        return ClaudeRuntime(None, None)

    pane = result.stdout[0].split(maxsplit=2) if result.stdout else []
    if not pane:
        return None
    pane_pid, dead, command = pane
    if dead == "1":
        return None
    pane_pid = int(pane_pid)
    foreground_pid = next(iter(tmux_driver._pane_owner_pids(pane_pid) - {pane_pid}), pane_pid)
    pending = [foreground_pid]
    while pending:
        pid = pending.pop()
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            names = {Path(os.fsdecode(arg)).name for arg in argv[:2] if arg}
            if names & {"claude", "claude.exe", "cli.js"}:
                if b"-p" not in argv and b"--print" not in argv:
                    return _read_registration(pid, Path(workspace).resolve())
                continue
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        except (OSError, ValueError):
            continue
        for child in map(int, children):
            try:
                # Shells e wrappers podem intermediar o Claude. Os jobs de
                # background ficam fora do grupo que detém o terminal.
                if os.getpgid(child) == foreground_pid:
                    pending.append(child)
            except ProcessLookupError:
                continue
    return ClaudeRuntime(None, None) if command in tmux_driver._CLAUDE_PANE_COMMANDS else None


async def read_runtime(session: str, workspace: str) -> ClaudeRuntime | None:
    """None significa pane sem Claude. Registro ilegível deixa a sessão sem confirmação."""
    try:
        return await asyncio.to_thread(_read_runtime, session, workspace)
    except Exception:  # Falha de observação não vira contexto de outra conversa.
        return ClaudeRuntime(None, None)


async def runtime_for_agent(agent: dict) -> ClaudeRuntime | None:
    if not agent.get("tmux_session") or (agent.get("cli_default") or "claude_code") != "claude_code":
        return None
    return await read_runtime(agent["tmux_session"], agent["workspace_path"])


def read_status(session_id: str) -> dict | None:
    try:
        payload = json.loads((Path("/tmp") / f"cc-status-{session_id}.json").read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("session_id") != session_id:
        return None
    return payload
