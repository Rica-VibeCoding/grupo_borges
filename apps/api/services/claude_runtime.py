"""Associa telemetria à conversa do processo vivo, sem escolher por mtime."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import TYPE_CHECKING, NamedTuple

from services import operacao_conversa, tmux_driver

if TYPE_CHECKING:
    from db.store import GrupoBorgesDB


_PANE_TTL_S = 1.5
_pane_cache: dict[str, tuple[str, float, tuple[int, ...] | None]] = {}
_pane_locks: dict[str, Lock] = {}


class ClaudeRuntime(NamedTuple):
    session_id: str | None
    status: str | None
    iniciado_em_ms: int | None = None
    troca_motor_id: str | None = None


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
            inicio = data.get("startedAt")
            troca = next((item.partition(b"=")[2] for item in env if item.startswith(b"FROTA_TROCA_ID=")), b"")
            return ClaudeRuntime(
                sid, status if status in ("idle", "busy") else None,
                inicio if type(inicio) is int and inicio > 0 else None,
                os.fsdecode(troca) or None,
            )
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        pass
    return ClaudeRuntime(None, None)


def _foreground_claudes(pane_pid: int) -> set[int]:
    foreground_pid = next(iter(tmux_driver._pane_owner_pids(pane_pid) - {pane_pid}), pane_pid)
    pending = [foreground_pid]
    found: set[int] = set()
    while pending:
        pid = pending.pop()
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            names = {Path(os.fsdecode(arg)).name for arg in argv[:2] if arg}
            if names & {"claude", "claude.exe", "cli.js"}:
                if b"-p" not in argv and b"--print" not in argv:
                    found.add(pid)
                continue
            children = Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        except (FileNotFoundError, ProcessLookupError):
            continue
        for child in map(int, children):
            try:
                # Shells e wrappers podem intermediar o Claude. Os jobs de
                # background ficam fora do grupo que detém o terminal.
                if os.getpgid(child) == foreground_pid:
                    pending.append(child)
            except ProcessLookupError:
                continue
    return found


def _find_pane_claudes(session: str) -> tuple[int, ...] | None:
    server = tmux_driver._server_for(session)
    result = server.cmd(
        "list-panes", "-s", "-F", "#{pane_pid} #{pane_dead}", target=f"={session}",
    )
    if result.returncode != 0:
        error = " ".join(result.stderr).lower()
        if any(reason in error for reason in (
            "can't find session", "no sessions", "no server running", "no such file or directory",
        )):
            return ()
        return None
    found: set[int] = set()
    for line in result.stdout:
        pid, dead = line.split()
        if dead == "0":
            found.update(_foreground_claudes(int(pid)))
    return tuple(found)


def _cached_pane_claudes(slug: str, session: str) -> tuple[int, ...] | None:
    # Compartilhado pelos consumidores do agente e por chamadas concorrentes.
    with _pane_locks.setdefault(slug, Lock()):
        cached = _pane_cache.get(slug)
        if cached is not None and cached[0] == session and monotonic() < cached[1]:
            return cached[2]
        pids = _find_pane_claudes(session)
        _pane_cache[slug] = (session, monotonic() + _PANE_TTL_S, pids)
        return pids


def _read_runtime(session: str, workspace: str, slug: str | None = None) -> ClaudeRuntime | None:
    pids = _find_pane_claudes(session) if slug is None else _cached_pane_claudes(slug, session)
    if pids == ():
        return None
    if pids is None or len(pids) != 1:
        return ClaudeRuntime(None, None)
    # /clear, /resume e Stop trocam o registro sem trocar o PID.
    return _read_registration(pids[0], Path(workspace).resolve())


async def read_runtime(session: str, workspace: str, *, slug: str | None = None) -> ClaudeRuntime | None:
    """None indica ausência de Claude interativo. Uma observação inconclusiva não tem ID."""
    try:
        return await asyncio.to_thread(_read_runtime, session, workspace, slug)
    except Exception:  # Falha de observação não vira contexto de outra conversa.
        return ClaudeRuntime(None, None)


async def runtime_for_agent(agent: dict) -> ClaudeRuntime | None:
    if not agent.get("tmux_session") or (agent.get("cli_default") or "claude_code") != "claude_code":
        return None
    return await read_runtime(
        agent["tmux_session"], agent["workspace_path"], slug=agent.get("slug"),
    )


async def session_from_db(db: GrupoBorgesDB, slug: str) -> str | None:
    return operacao_conversa.corrigir_atual(slug, await db.latest_jsonl_session_id(slug))


async def current_session_id(db: GrupoBorgesDB, agent: dict, *, relaunch: bool = False) -> str | None:
    if relaunch:
        # Um PID em cache pode ter saído. Só a ausência confirmada do Claude
        # permite retomar pelo banco antes de destruir o processo.
        runtime = await read_runtime(agent["tmux_session"], agent["workspace_path"])
    else:
        runtime = await runtime_for_agent(agent)
    if runtime is not None and (relaunch or runtime.session_id is not None):
        return runtime.session_id
    return await session_from_db(db, agent["slug"])


def read_status(session_id: str, *, desde_ms: int | None = None) -> dict | None:
    try:
        with (Path("/tmp") / f"cc-status-{session_id}.json").open() as arquivo:
            # No --continue, o arquivo antigo tem o mesmo nome. O descritor
            # vincula a data ao JSON lido mesmo se a statusline substituir o arquivo.
            if desde_ms is not None and os.fstat(arquivo.fileno()).st_mtime_ns < desde_ms * 1_000_000:
                return None
            payload = json.load(arquivo)
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("session_id") != session_id:
        return None
    return payload
