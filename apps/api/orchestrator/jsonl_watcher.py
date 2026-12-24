"""
JsonlWatcher — observa append-only writes em JSONLs do Claude Code.

Watcheia ~/.claude/projects/ (raiz, recursivo). Filtra por:
  - extensão .jsonl
  - encoded-cwd (subpasta) que bate com workspace_path de algum agente conhecido

Na partida, retoma cada JSONL desde o último offset confirmado no SQLite.
Sem cursor anterior, começa no fim para evitar importar todo o histórico.

Por arquivo, mantém último offset lido. Em cada Change.modified, lê só os
bytes novos, parseia linhas completas e dispara para o DB:
  - insert_task_event(kind=f"jsonl:{type}", agent_slug=slug, payload=parsed, raw_jsonl=line)
  - upsert_agent_state(slug, jsonl_path=path)

Encoded-cwd format do CC (validado contra ~/.claude/projects/ real em PC e VPS):
  todo char fora de [A-Za-z0-9-] vira '-', sem consolidar consecutivos.
    /home/clawd/repos/ze_claude/daniel       → -home-clawd-repos-ze-claude-daniel
    C:\\...\\projetos\\ze claude\\daniel     → C--Users-...-projetos-ze-claude-daniel
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from watchfiles import Change, awatch

from db.store import raw_se_identidade
from orchestrator.checkpoint_parser import checkpoint_hash, parse_checkpoint
from orchestrator.lifecycle_ruido import eh_interrupcao, eh_ruido_de_lifecycle
from services import claude_runtime, tmux_driver
from util import parse_dict_or_none

logger = logging.getLogger(__name__)

_NON_ENCODED_CHAR = re.compile(r"[^A-Za-z0-9-]")
_subagent_state: dict[str, dict[str, dict[str, Any]]] = {}
_subagent_status_events: dict[str, list[dict[str, Any]]] = {}
_subagent_event_seq = 0
# Reverse lookup pra fechamento de subagent: quando o assistant principal
# emite `tool_use {name: "Task", id: TUID}`, o JSONL do CC depois entrega o
# tool_result referenciando esse TUID (não a uuid da msg). Pra correlacionar
# tool_result → parent_uuid (uuid da msg que disparou o Task), guardamos
# {slug → {tool_use_id → parent_uuid}}. Populado em assistant.tool_use Task,
# consumido em user.tool_result, limpo no fechamento.
_subagent_task_tool_use: dict[str, dict[str, str]] = {}
_subagent_task_meta: dict[str, dict[str, dict[str, Any]]] = {}
_subagent_prompt_meta: dict[str, dict[str, dict[str, Any]]] = {}
# {slug → {agentId → parent_uuid}} — pro caso ASYNC (Agent run_in_background),
# o fim do subagent vem como queue-operation enqueue com task-notification,
# que só tem agentId pra identificar de qual subagent é. Esse mapa traduz
# pro parent_uuid armazenado em _subagent_state.
_subagent_agent_to_parent: dict[str, dict[str, str]] = {}
# {slug → {agentId}} — quando a task-notification do CC chega ANTES de
# vermos o primeiro sidechain do subagent (subagent ultra-rápido onde o
# JsonlWatcher leu o final do arquivo antes do meio), guardamos aqui pra
# fechar assim que o primeiro sidechain chegar.
_subagent_pending_close: dict[str, set[str]] = {}


# Religamento do watcher: começa rápido porque a maioria dos locks é curta, e
# teto baixo porque feed parado é sintoma que o Rica vê na tela.
_RELIGA_ESPERA_INICIAL_SEGUNDOS = 1.0
_RELIGA_ESPERA_MAX_SEGUNDOS = 30.0
# Sobreviveu a isso, a queda seguinte é evento novo — não continuação de surto.
_RELIGA_RESET_SEGUNDOS = 60.0
# Linha que falha isto tudo não é lock passageiro: é defeito nela. Descartar UMA
# custa um evento; insistir para o feed inteiro que vem atrás dela.
_TENTATIVAS_POR_LINHA = 5

# 01/09: o laço de religar (`_run`) segue "vivo" mesmo travado — só a task
# terminar não denuncia isso. `_last_progress_ms` é o heartbeat real.
#
# Ele NÃO pode andar só quando chega linha de JSONL: com a frota inteira
# ociosa (madrugada, domingo) nenhum arquivo muda por horas, e um heartbeat
# preso a evento gritaria "doente" todo dia — alarme que grita à toa vira
# alarme que ninguém lê (achado do Pavan, revisão de 27/09). O que precisa
# provar é "o laço está girando", não "chegou dado": por isso `_observar`
# chama `awatch(..., yield_on_timeout=True)`, que devolve um conjunto vazio
# a cada `_RUST_TIMEOUT_SEGUNDOS` mesmo sem mudança nenhuma, e o heartbeat é
# carimbado a cada volta do `async for`, com ou sem eventos.
_RUST_TIMEOUT_SEGUNDOS = 30
# Folga de várias voltas do laço antes de acusar doente — uma volta perdida
# por GC pause ou scheduling não é sintoma; várias seguidas são.
_SAUDE_SEM_PROGRESSO_SEGUNDOS = 180


def encoded_cwd(workspace_path: str) -> str:
    return _NON_ENCODED_CHAR.sub("-", workspace_path)


def _short_text(value: object, *, limit: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def _content_blocks(payload: dict) -> list[dict]:
    message = payload.get("message")
    if not isinstance(message, dict):
        return []
    content = message.get("content")
    if isinstance(content, list):
        return [block for block in content if isinstance(block, dict)]
    return []


def _now_ms() -> int:
    return int(time.time() * 1000)


def _timestamp_ms(value: object) -> int:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value * 1000)
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return _now_ms()
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return int(parsed.timestamp() * 1000)
    return _now_ms()


def _jsonl_bool(payload: dict, *keys: str) -> bool:
    return any(bool(payload.get(key)) for key in keys)


def _jsonl_value(payload: dict, *keys: str) -> Any:
    for key in keys:
        value = payload.get(key)
        if value is not None:
            return value
    return None


def _append_subagent_status(slug: str, payload: dict[str, Any]) -> None:
    global _subagent_event_seq
    _subagent_event_seq += 1
    event = {"seq": _subagent_event_seq, **payload}
    events = _subagent_status_events.setdefault(slug, [])
    events.append(event)
    del events[:-200]


def _tool_result_ids(payload: dict) -> set[str]:
    ids: set[str] = set()
    for block in _content_blocks(payload):
        if block.get("type") != "tool_result":
            continue
        tool_use_id = block.get("tool_use_id")
        if isinstance(tool_use_id, str) and tool_use_id:
            ids.add(tool_use_id)
    # tool_use_id_match: chave custom opcional pro caller informar diretamente
    # qual tool_use_id está sendo fechado, sem precisar mergulhar em content[].
    # Mantida pra evolução defensiva — payloads sintéticos de teste/cli a usam.
    match = payload.get("tool_use_id_match")
    if isinstance(match, str) and match:
        ids.add(match)
    return ids


def _register_subagent_tool_use(slug: str, payload: dict) -> None:
    # Assistant principal emitiu `tool_use {name: "Task"|"Agent", id: TUID}`.
    # Registra TUID → uuid da própria msg, pra que o tool_result subsequente
    # (que só carrega TUID, não parent_uuid) consiga fechar o subagent quando
    # for o caso síncrono (Task). Caso async (Agent run_in_background) o fim
    # real vem por `assistant.isSidechain + stop_reason=end_turn` — ver
    # `_close_subagent_by_agent_id` abaixo.
    msg_uuid = payload.get("uuid")
    if not isinstance(msg_uuid, str) or not msg_uuid:
        return
    for block in _content_blocks(payload):
        if block.get("type") != "tool_use":
            continue
        if block.get("name") not in ("Task", "Agent"):
            continue
        tool_use_id = block.get("id")
        if isinstance(tool_use_id, str) and tool_use_id:
            _subagent_task_tool_use.setdefault(slug, {})[tool_use_id] = msg_uuid
            tool_input = block.get("input")
            meta: dict[str, Any] = {}
            if isinstance(tool_input, dict):
                for src, dest in (
                    ("subagent_type", "agent_type"),
                    ("agent_type", "agent_type"),
                    ("description", "description"),
                    ("prompt", "prompt"),
                ):
                    value = tool_input.get(src)
                    if isinstance(value, str) and value.strip():
                        meta[dest] = value.strip()
            if meta:
                _subagent_task_meta.setdefault(slug, {})[msg_uuid] = meta
                prompt = meta.get("prompt")
                if isinstance(prompt, str) and prompt:
                    _subagent_prompt_meta.setdefault(slug, {})[prompt] = meta


def _message_text(payload: dict) -> str | None:
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    return None


def _delivery_evidence(payload: dict) -> tuple[str, str] | None:
    if payload.get("isSidechain"):
        return None
    event_type = payload.get("type")
    text = None
    via = "turno"
    if event_type == "user":
        origin = payload.get("origin")
        if isinstance(origin, dict) and origin.get("kind") not in {None, "human"}:
            return None
        text = _message_text(payload)
        if text is None:
            text = "".join(block.get("text", "") for block in _content_blocks(payload)
                           if block.get("type") == "text" and isinstance(block.get("text"), str))
    elif event_type == "attachment":
        attachment = payload.get("attachment")
        if isinstance(attachment, dict) and attachment.get("type") == "queued_command":
            text, via = attachment.get("prompt"), "fila"
    elif (event_type == "queue-operation" and payload.get("operation") == "remove"
          and payload.get("reason") == "absorbed_mid_turn"):
        text, via = payload.get("content"), "absorvida"
    return (text, via) if isinstance(text, str) and text.strip() else None


def _tool_activity(payload: dict) -> dict[str, Any]:
    for block in _content_blocks(payload):
        if block.get("type") != "tool_use":
            continue
        name = block.get("name")
        if not isinstance(name, str) or not name:
            continue
        meta: dict[str, Any] = {"current_tool": name}
        tool_input = block.get("input")
        if isinstance(tool_input, dict):
            for key in ("description", "command", "file_path", "pattern", "query", "url"):
                value = _short_text(tool_input.get(key))
                if value:
                    meta["current_tool_summary"] = value
                    break
        return meta
    return {}


def _tool_result_meta(payload: dict) -> dict[str, Any]:
    result = payload.get("toolUseResult")
    if not isinstance(result, dict):
        return {}
    meta: dict[str, Any] = {}
    agent_id = result.get("agentId")
    if isinstance(agent_id, str) and agent_id:
        meta["agent_id"] = agent_id
    agent_type = result.get("agentType")
    if isinstance(agent_type, str) and agent_type:
        meta["agent_type"] = agent_type
    prompt = result.get("prompt")
    if isinstance(prompt, str) and prompt:
        meta["prompt"] = prompt
    total_duration = result.get("totalDurationMs")
    if isinstance(total_duration, int | float):
        meta["duration_ms"] = max(0, int(total_duration))
    total_tokens = result.get("totalTokens")
    if isinstance(total_tokens, int):
        meta["total_tokens"] = total_tokens
    total_tools = result.get("totalToolUseCount")
    if isinstance(total_tools, int):
        meta["total_tool_use_count"] = total_tools
    tool_stats = result.get("toolStats")
    if isinstance(tool_stats, dict):
        meta["tool_stats"] = tool_stats
    status = result.get("status")
    if isinstance(status, str) and status:
        meta["result_status"] = status
    return meta


def _subagent_public_meta(state: dict[str, Any]) -> dict[str, Any]:
    return {
        k: state[k]
        for k in (
            "task_id", "session_name", "worktree_path", "workspace_path",
            "visibility", "spawned_by_tool", "agent_slug", "agent_type",
            "description", "prompt", "agent_id", "current_tool",
            "current_tool_summary", "total_tokens", "total_tool_use_count",
            "tool_stats", "result_status",
        )
        if k in state
    }


_TASK_NOTIF_ID_RE = re.compile(r"<task-id>\s*([A-Za-z0-9_-]+)\s*</task-id>")


def _close_subagent_by_agent_id(
    slug: str,
    agent_id: str,
    now: int,
    *,
    meta: dict[str, Any] | None = None,
) -> None:
    parent_uuid = _subagent_agent_to_parent.get(slug, {}).get(agent_id)
    if not parent_uuid:
        return
    active_by_parent = _subagent_state.get(slug, {})
    state = active_by_parent.pop(parent_uuid, None)
    if state is None:
        return
    if meta:
        state.update(meta)
    duration_ms = state.get("duration_ms")
    if not isinstance(duration_ms, int):
        duration_ms = max(0, now - state["started_at_ms"])
    _append_subagent_status(
        slug,
        {
            "parent_uuid": parent_uuid,
            "status": "completed",
            "started_at_ms": state["started_at_ms"],
            "duration_ms": duration_ms,
            "last_seen_ms": state["last_seen_ms"],
            **_subagent_public_meta(state),
        },
    )
    _subagent_agent_to_parent.get(slug, {}).pop(agent_id, None)


def _maybe_close_subagent_via_task_notification(slug: str, payload: dict, now: int) -> None:
    # Fim do subagent ASYNC (Agent run_in_background): CC enfileira um evento
    # `queue-operation` no JSONL principal com content `<task-notification>
    # <task-id>X</task-id> <status>completed</status>...` — é o sinal oficial
    # de fim do subagent quando o caller é assíncrono. (stop_reason="end_turn"
    # NÃO é emitido pelo CC pra subagents async, confirmado em E2E vivo.)
    content = payload.get("content")
    if not isinstance(content, str) or "<task-notification>" not in content:
        return
    match = _TASK_NOTIF_ID_RE.search(content)
    if not match:
        return
    agent_id = match.group(1)
    parent_uuid = _subagent_agent_to_parent.get(slug, {}).get(agent_id)
    if parent_uuid:
        _close_subagent_by_agent_id(slug, agent_id, now)
        return
    # Race: task-notification chegou antes de qualquer sidechain do agentId
    # (subagent ultra-rápido). Marca pra fechar assim que o sidechain entrar.
    _subagent_pending_close.setdefault(slug, set()).add(agent_id)


def update_subagent_state_from_jsonl(
    slug: str,
    payload: dict | None,
    event_type: str,
    *,
    now_ms: int | None = None,
) -> None:
    """Atualiza estado in-memory de subagents ativos a partir de uma linha JSONL."""
    if not payload:
        return
    now = now_ms if now_ms is not None else _now_ms()

    if event_type == "assistant":
        _register_subagent_tool_use(slug, payload)

    raw_parent_uuid = _jsonl_value(payload, "parentUuid", "parent_uuid")
    payload_uuid = payload.get("uuid") if isinstance(payload.get("uuid"), str) else None
    agent_id = payload.get("agentId") if isinstance(payload.get("agentId"), str) else None
    if _jsonl_bool(payload, "isSidechain", "is_sidechain"):
        active_by_parent = _subagent_state.setdefault(slug, {})
        mapped_parent = _subagent_agent_to_parent.get(slug, {}).get(agent_id or "")
        if mapped_parent:
            parent_uuid = mapped_parent
        elif isinstance(raw_parent_uuid, str) and raw_parent_uuid in active_by_parent:
            parent_uuid = raw_parent_uuid
        elif agent_id and payload_uuid:
            parent_uuid = payload_uuid
        elif isinstance(raw_parent_uuid, str) and raw_parent_uuid:
            parent_uuid = raw_parent_uuid
        else:
            parent_uuid = None

        if not parent_uuid:
            return

        state = active_by_parent.get(parent_uuid)
        if state is None:
            state = {"started_at_ms": now, "last_seen_ms": now}
            state.update(_subagent_task_meta.get(slug, {}).get(parent_uuid, {}))
            text = _message_text(payload)
            if text:
                state.update(_subagent_prompt_meta.get(slug, {}).get(text, {}))
            if agent_id:
                state["agent_id"] = agent_id
            state.update(_tool_activity(payload))
            active_by_parent[parent_uuid] = state
            if agent_id:
                _subagent_agent_to_parent.setdefault(slug, {})[agent_id] = parent_uuid
            _append_subagent_status(
                slug,
                {
                    "parent_uuid": parent_uuid,
                    "status": "active",
                    "started_at_ms": state["started_at_ms"],
                    "last_seen_ms": state["last_seen_ms"],
                    **_subagent_public_meta(state),
                },
            )
            # Race-handling: se a task-notification chegou ANTES desse
            # primeiro sidechain, fecha já agora (emit completed back-to-back).
            if agent_id and agent_id in _subagent_pending_close.get(slug, set()):
                _subagent_pending_close[slug].discard(agent_id)
                _close_subagent_by_agent_id(slug, agent_id, now)
                return
        else:
            state["last_seen_ms"] = now
            if agent_id:
                state["agent_id"] = agent_id
            tool_meta = _tool_activity(payload)
            if tool_meta:
                state.update(tool_meta)
                _append_subagent_status(
                    slug,
                    {
                        "parent_uuid": parent_uuid,
                        "status": "active",
                        "started_at_ms": state["started_at_ms"],
                        "last_seen_ms": state["last_seen_ms"],
                        **_subagent_public_meta(state),
                    },
                )
            if agent_id and agent_id not in _subagent_agent_to_parent.setdefault(slug, {}):
                _subagent_agent_to_parent[slug][agent_id] = parent_uuid

    # Caso 1: fim do subagent ASYNC — queue-operation enqueue com
    # content `<task-notification><task-id>X</task-id>...`. Esse é o sinal
    # oficial do CC.
    if event_type == "queue-operation" and payload.get("operation") == "enqueue":
        _maybe_close_subagent_via_task_notification(slug, payload, now)
        return

    if event_type != "user":
        return
    active_by_parent = _subagent_state.get(slug)
    if not active_by_parent:
        return
    result_meta = _tool_result_meta(payload)
    result_agent_id = result_meta.get("agent_id")
    if isinstance(result_agent_id, str) and result_agent_id:
        _close_subagent_by_agent_id(slug, result_agent_id, now, meta=result_meta)
    # Caso 2: fim do subagent SÍNCRONO (Task tool clássico) — tool_result
    # carrega tool_use_id; via _subagent_task_tool_use traduzimos pra
    # parent_uuid. Mantemos o match direto pra payloads sintéticos onde
    # tool_use_id já é o parent_uuid (ver testes).
    completed_ids = _tool_result_ids(payload)
    tool_use_map = _subagent_task_tool_use.get(slug, {})
    candidate_parents: set[str] = set(completed_ids)
    for tuid in completed_ids:
        mapped_parent = tool_use_map.get(tuid)
        if mapped_parent:
            candidate_parents.add(mapped_parent)
    for completed_parent in candidate_parents & set(active_by_parent):
        state = active_by_parent.pop(completed_parent)
        _append_subagent_status(
            slug,
            {
                "parent_uuid": completed_parent,
                "status": "completed",
                "started_at_ms": state["started_at_ms"],
                "duration_ms": max(0, now - state["started_at_ms"]),
                "last_seen_ms": state["last_seen_ms"],
                **_subagent_public_meta(state),
            },
        )
    # GC: tira do map os TUIDs cujo parent já fechou (ou nunca esteve ativo)
    for tuid in list(tool_use_map.keys()):
        mapped = tool_use_map.get(tuid)
        if mapped and mapped not in active_by_parent:
            tool_use_map.pop(tuid, None)
            meta = _subagent_task_meta.get(slug, {}).pop(mapped, None)
            prompt = meta.get("prompt") if isinstance(meta, dict) else None
            if isinstance(prompt, str):
                _subagent_prompt_meta.get(slug, {}).pop(prompt, None)


def subagent_active_snapshot(
    slug: str,
    *,
    task_id: str | None = None,
) -> list[dict[str, Any]]:
    # task_id filtra subsessões tool-spawned daquela task (LB-9 Bloco 3 popover).
    # Nativas CC (sem task_id no state) ficam fora quando o filtro é aplicado —
    # o popover só renderiza tool-spawned mesmo.
    return [
        {
            "parent_uuid": parent_uuid,
            "status": "active",
            "started_at_ms": state["started_at_ms"],
            "last_seen_ms": state["last_seen_ms"],
            **_subagent_public_meta(state),
        }
        for parent_uuid, state in _subagent_state.get(slug, {}).items()
        if task_id is None or state.get("task_id") == task_id
    ]


def register_spawned_subagent(
    slug: str,
    subsession_id: str,
    *,
    task_id: str,
    session_name: str,
    worktree_path: str,
    workspace_path: str,
    visibility: bool,
    agent_slug: str,
    now_ms: int | None = None,
) -> None:
    """Registra subsessão criada via tool MCP spawn_subsession no estado in-memory."""
    now = now_ms if now_ms is not None else _now_ms()
    active_by_parent = _subagent_state.setdefault(slug, {})
    active_by_parent[subsession_id] = {
        "started_at_ms": now,
        "last_seen_ms": now,
        "task_id": task_id,
        "session_name": session_name,
        "worktree_path": worktree_path,
        "workspace_path": workspace_path,
        "visibility": visibility,
        "agent_slug": agent_slug,
        "spawned_by_tool": True,
    }
    _append_subagent_status(
        slug,
        {
            "parent_uuid": subsession_id,
            "status": "starting",
            "started_at_ms": now,
            "last_seen_ms": now,
            "task_id": task_id,
            "session_name": session_name,
            "visibility": visibility,
            "agent_slug": agent_slug,
            "spawned_by_tool": True,
        },
    )


def subagent_status_events_since(
    slug: str,
    after_seq: int,
) -> tuple[list[dict[str, Any]], int]:
    events = [
        event
        for event in _subagent_status_events.get(slug, [])
        if int(event.get("seq", 0)) > after_seq
    ]
    latest_seq = after_seq
    if events:
        latest_seq = max(int(event["seq"]) for event in events)
    return events, latest_seq


def count_active_subsessions_for_task(task_id: str) -> int:
    """Conta subsessões tool-spawned ativas para um task_id específico."""
    count = 0
    for slug_state in _subagent_state.values():
        for state in slug_state.values():
            if state.get("spawned_by_tool") and state.get("task_id") == task_id:
                count += 1
    return count


def mark_stalled_subagents(slug: str, *, now_ms: int | None = None) -> list[dict[str, Any]]:
    # Stalled é emitido UMA VEZ por parent_uuid: removemos do state após emitir
    # pra evitar (1) re-emissão a cada scan de 10s e (2) crescimento monotônico
    # do dict quando subagent crasha sem tool_result. Itera sobre snapshot pra
    # mutar dict no loop.
    #
    # TTL: spawned_by_tool = 600s (10min — não têm JSONL, só expiram por tempo).
    #      nativo CC = 30s (JSONL atualiza last_seen_ms a cada evento).
    now = now_ms if now_ms is not None else _now_ms()
    stalled: list[dict[str, Any]] = []
    slug_state = _subagent_state.get(slug, {})
    for parent_uuid in list(slug_state.keys()):
        state = slug_state[parent_uuid]
        ttl_ms = 600_000 if state.get("spawned_by_tool") or state.get("current_tool") else 30_000
        if now - state["last_seen_ms"] <= ttl_ms:
            continue
        payload: dict[str, Any] = {
            "parent_uuid": parent_uuid,
            "status": "stalled",
            "started_at_ms": state["started_at_ms"],
            "last_seen_ms": state["last_seen_ms"],
            "duration_ms": max(0, now - state["started_at_ms"]),
        }
        # Inclui campos de cleanup para subsessões tool-spawned
        payload.update(_subagent_public_meta(state))
        _append_subagent_status(slug, payload)
        stalled.append(payload)
        slug_state.pop(parent_uuid, None)
    return stalled


def mark_completed_when_tmux_gone(
    alive_tmux_sessions: set[str],
    *,
    now_ms: int | None = None,
) -> list[dict[str, Any]]:
    """Tool-spawned cuja tmux session sumiu = terminou limpo, marca como completed.

    Antes desse check, claude --bg que encerrava normalmente ficava grudado em
    _subagent_state até o TTL 600s do mark_stalled. Popover do task continuava
    mostrando subsessão "ativa" durante esses 10min.

    Chamado pelo SubsessionSweeper a cada tick com snapshot atual do tmux.
    Retorna entries com status:"completed" (mesmo formato de mark_stalled) para
    o sweeper drenar (kill_tmux no-op + cleanup_worktree).
    """
    now = now_ms if now_ms is not None else _now_ms()
    completed: list[dict[str, Any]] = []
    for slug in list(_subagent_state.keys()):
        slug_state = _subagent_state[slug]
        for parent_uuid in list(slug_state.keys()):
            state = slug_state[parent_uuid]
            if not state.get("spawned_by_tool"):
                continue
            session_name = state.get("session_name", "")
            if not session_name or session_name in alive_tmux_sessions:
                continue
            payload: dict[str, Any] = {
                "parent_uuid": parent_uuid,
                "status": "completed",
                "started_at_ms": state["started_at_ms"],
                "last_seen_ms": state["last_seen_ms"],
                "duration_ms": max(0, now - state["started_at_ms"]),
            }
            payload.update(_subagent_public_meta(state))
            _append_subagent_status(slug, payload)
            completed.append(payload)
            slug_state.pop(parent_uuid, None)
    return completed


def mark_stalled_all_slugs(*, now_ms: int | None = None) -> list[dict[str, Any]]:
    """Varre todos os slugs e retorna todas as entradas stalled.

    Usado pelo SubsessionSweeper periódico — não pelo SSE tick por slug.
    """
    all_stalled: list[dict[str, Any]] = []
    for slug in list(_subagent_state.keys()):
        all_stalled.extend(mark_stalled_subagents(slug, now_ms=now_ms))
    return all_stalled


def reset_subagent_state_for_tests() -> None:
    global _subagent_event_seq
    _subagent_state.clear()
    _subagent_status_events.clear()
    _subagent_task_tool_use.clear()
    _subagent_task_meta.clear()
    _subagent_prompt_meta.clear()
    _subagent_agent_to_parent.clear()
    _subagent_pending_close.clear()
    _subagent_event_seq = 0


# DS-64 F4-3 A4 — sessão nova do CC = JSONL novo. Sem reset, subagents
# active da sessão antiga continuam grudados no `_subagent_state[slug]`
# (UI mostra spinner pra subagent que já morreu). Limpa só índices por
# slug; `_subagent_event_seq` é global (não tem por slug) e segue.
def reset_subagent_state_for_slug(slug: str) -> None:
    _subagent_state.pop(slug, None)
    _subagent_status_events.pop(slug, None)
    _subagent_task_tool_use.pop(slug, None)
    _subagent_task_meta.pop(slug, None)
    _subagent_prompt_meta.pop(slug, None)
    _subagent_agent_to_parent.pop(slug, None)
    _subagent_pending_close.pop(slug, None)


def _jsonl_lifecycle(payload: dict | None, event_type: str) -> tuple[str | None, str | None]:
    if not payload:
        return None, None
    if event_type == "user":
        message = payload.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            texto = None
            if isinstance(content, str) and content.strip():
                texto = content
            else:
                juntado = "".join(
                    block.get("text", "")
                    for block in _content_blocks(payload)
                    if block.get("type") == "text" and isinstance(block.get("text"), str)
                )
                if juntado.strip():
                    texto = juntado
            # `/rename`, `/clear`, `/compact` e o system-reminder que o boot
            # injeta gravam `role: user` sem que nada tenha sido pedido ao
            # modelo — sem esta guarda, o lifecycle liga "trabalhando" e não
            # desliga nunca, porque comando local não gera `end_turn`. Achado
            # de 16/08 (Maestro preso depois do `/rename` do boot).
            if texto is not None and eh_interrupcao(texto):
                return "ocioso", "interrompido"
            if texto is not None and not eh_ruido_de_lifecycle(texto):
                return "trabalhando", "mensagem do usuário"
        return None, None
    if event_type == "summary":
        return None, None
    if event_type == "result":
        outcome = _short_text(payload.get("outcome"), limit=80)
        return "ocioso", outcome or "sessão finalizada"
    if event_type == "assistant":
        message = payload.get("message")
        if not isinstance(message, dict):
            return None, None
        stop_reason = _short_text(message.get("stop_reason"), limit=40)
        if stop_reason == "end_turn":
            return "ocioso", "passou a bola"
        if any(block.get("type") == "tool_use" for block in _content_blocks(payload)):
            return "trabalhando", "tool_use"
        return None, None
    if event_type == "system" and payload.get("subtype") == "turn_duration":
        return "ocioso", "passou a bola"
    return None, None


def _mapear_por_encoded(agents: list[dict]) -> dict[str, str]:
    """Mapa `encoded-cwd → slug`, com a colisão tratada em vez de sofrida.

    Era um dict comprehension, e em 04/08 isso custou um dia inteiro: embutir o
    Daniel em `grupo_borges` deu a ele o mesmo `workspace_path` do canário, as
    duas chaves colidiram, o **último do `agents.yaml` venceu calado** e todo
    evento do Daniel passou a chegar carimbado como `canario`. O envio nunca
    quebrou — usa `tmux_session`, que não colide — então a tela mostrava mensagem
    saindo pra um agente e resposta aparecendo em outro.

    Colidiu, **ninguém** fica com a chave. Não atribuir custa um card parado, que
    faz olhar; atribuir errado faz duvidar do sistema inteiro, que foi o que
    aconteceu. E o log é `error` de propósito: config que se contradiz não pode
    subir muda.
    """
    por_encoded: dict[str, list[str]] = {}
    for agente in agents:
        por_encoded.setdefault(encoded_cwd(agente["workspace_path"]), []).append(
            agente["slug"]
        )

    mapa: dict[str, str] = {}
    for encoded, slugs in por_encoded.items():
        if len(slugs) > 1:
            logger.error(
                "JSONL watcher: %d agentes dividem o mesmo workspace_path (%s): %s — "
                "nenhum deles receberá eventos por esse caminho. Dê a cada um um "
                "diretório próprio no agents.yaml.",
                len(slugs),
                encoded,
                ", ".join(sorted(slugs)),
            )
            continue
        mapa[encoded] = slugs[0]
    return mapa


class JsonlWatcher:
    def __init__(
        self,
        *,
        claude_projects_dir: str,
        agents: list[dict],
        db,  # GrupoBorgesDB — não importamos pra evitar ciclo
        backfill_current: bool = False,
        ao_mudar_jsonl=None,
    ) -> None:
        self._root = Path(claude_projects_dir)
        self._root_resolved = self._root.resolve() if self._root.exists() else self._root
        self._db = db
        self._agents = {agent["slug"]: agent for agent in agents}
        self._backfill_current = backfill_current
        self._ao_mudar_jsonl = ao_mudar_jsonl
        self._catchup_paths: set[Path] = set()
        self._slug_by_encoded: dict[str, str] = _mapear_por_encoded(agents)
        self._offsets: dict[str, int] = {}
        self._inodes: dict[str, int] = {}
        # F4-3 A4 — último JSONL processado por slug. Mudança = nova sessão
        # CC → reseta subagent state pro slug pra não carregar fantasmas.
        self._last_jsonl_by_slug: dict[str, str] = {}
        # path → (offset da linha, falhas seguidas nela). Ver `_desistir_da_linha`.
        self._falhas_por_linha: dict[str, tuple[int | None, int]] = {}
        self._stop = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._started_at_ms: int | None = None
        self._last_progress_ms: int | None = None

    async def start(self) -> None:
        saved = await self._db.load_jsonl_offsets()
        initial, pending = await asyncio.to_thread(self._prepopulate_offsets, saved)
        if initial:
            await self._db.save_jsonl_offsets(initial)
        for path, slug, size in pending:
            await self._recover(path, slug, self._offsets[str(path)], size)
        if self._backfill_current:
            await self.backfill_current_conversations()
        self._started_at_ms = _now_ms()
        self._task = asyncio.create_task(self._run(), name="jsonl-watcher")

    def health(self) -> dict[str, Any]:
        """Vivo = task não terminada E o laço `_observar` girando de fato.

        `last_progress_ms` anda a cada volta do `async for` (com ou sem
        mudança de arquivo, via `yield_on_timeout`) e a cada linha processada
        — por isso frota ociosa não vira doente, só laço travado vira.

        `last_progress_ms=None` (ainda na primeira volta) usa `started_at_ms`
        como base do prazo — recém-subido não é doente só por não ter dado a
        primeira volta ainda.
        """
        now = _now_ms()
        task_viva = self._task is not None and not self._task.done()
        referencia = self._last_progress_ms if self._last_progress_ms is not None else self._started_at_ms
        sem_progresso_ms = (now - referencia) if referencia is not None else None
        stale = sem_progresso_ms is None or sem_progresso_ms >= _SAUDE_SEM_PROGRESSO_SEGUNDOS * 1000
        return {
            "alive": task_viva and not stale,
            "started_at_ms": self._started_at_ms,
            "last_progress_ms": self._last_progress_ms,
            "stale_after_seconds": _SAUDE_SEM_PROGRESSO_SEGUNDOS,
        }

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    # ---------- internals ----------

    async def backfill_current_conversations(self) -> None:
        """Importa a conversa atual, sem executar lifecycle antigo."""
        if not self._backfill_current:
            return
        for agent in self._agents.values():
            encoded = encoded_cwd(agent["workspace_path"])
            slug = agent["slug"]
            if self._slug_by_encoded.get(encoded) != slug:
                continue
            session_id = await claude_runtime.current_session_id(self._db, agent)
            if not isinstance(session_id, str) or not tmux_driver._SESSION_ID_PATTERN.fullmatch(session_id):
                logger.warning("Backfill: conversa atual indisponível para %s", slug)
                continue
            path = self._root / encoded / f"{session_id}.jsonl"
            if self._slug_for_path(str(path)) != slug:
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            self._inodes[str(path)] = stat.st_ino
            await self._recover(path, slug, 0, stat.st_size, session_id=session_id)
            self._last_jsonl_by_slug[slug] = str(self._root_resolved / encoded / path.name)
            await self._db.upsert_agent_state(slug, jsonl_path=str(path))

    async def _recover(self, path: Path, slug: str, offset: int, size: int, *, session_id: str | None = None) -> None:
        """Só persiste o histórico. Lifecycle, heartbeat e entregas pertencem ao fluxo vivo."""
        key = str(path)
        self._catchup_paths.add(path)
        self._offsets[key] = offset
        while offset < size:
            try:
                lines, end = await asyncio.to_thread(_read_backfill_batch, path, offset, size, self._inodes[key])
            except FileNotFoundError:
                return
            if end == offset:
                break  # linha parcial
            events = []
            for line, _ in lines:
                payload = parse_dict_or_none(line)
                if not payload:
                    continue
                if session_id is None:
                    events.append((payload, line))
                elif payload.get("sessionId") == session_id and not payload.get("isSidechain"):
                    # O backfill integral opcional mantém seu ledger próprio.
                    await self._db.insert_jsonl_event_once(
                        kind=f"jsonl:{payload.get('type') or 'unknown'}", agent_slug=slug,
                        payload=payload, raw_jsonl=line,
                    )
            await self._db.save_jsonl_offsets([(key, self._inodes[key], end)], slug=slug, events=events)
            self._offsets[key] = offset = end

    def _prepopulate_offsets(self, saved: dict[str, tuple[int, int]] | None = None):
        """Primeiro encontro marca EOF. Arquivo substituído ou encurtado recomeça do zero."""
        saved = saved or {}
        initial, pending = [], []
        if not self._root.exists():
            logger.warning("JSONL watcher: %s não existe — watcher inativo", self._root)
            return initial, pending

        found_slugs: set[str] = set()
        for encoded, slug in self._slug_by_encoded.items():
            agent_dir = self._root / encoded
            if not agent_dir.is_dir():
                continue
            found_slugs.add(slug)
            for jsonl in agent_dir.rglob("*.jsonl"):
                key = str(jsonl)
                try:
                    stat = jsonl.stat()
                except OSError:
                    continue
                inode, size = stat.st_ino, stat.st_size
                previous = saved.get(key)
                if previous is None:
                    offset = size
                    initial.append((key, inode, offset))
                else:
                    old_inode, offset = previous
                    if old_inode != inode or offset > size:
                        offset = 0
                        initial.append((key, inode, offset))
                    if offset < size and self._slug_for_path(key) == slug:
                        pending.append((jsonl, slug, size))
                self._inodes[key] = inode
                self._offsets[key] = offset

        missing = set(self._slug_by_encoded.values()) - found_slugs
        if missing:
            logger.warning(
                "JSONL watcher: nenhuma pasta encoded-cwd encontrada em %s pros agentes: %s",
                self._root,
                sorted(missing),
            )

        return initial, pending

    async def _run(self) -> None:
        """Supervisiona o `awatch`: exceção aqui não pode ser fim de linha.

        Em 01/09 um `database is locked` transitório saiu do laço e o feed
        ficou mudo por 1h19 — a API respondendo 200 o tempo todo, ninguém
        acusando. Escrita no sqlite falha de vez em quando por desenho
        (`busy_timeout` é espera com prazo, e a poda segura lock pra `VACUUM`);
        o que não pode é a falha ser terminal.
        """
        if not self._root.exists():
            return  # já avisado em _prepopulate_offsets
        espera = _RELIGA_ESPERA_INICIAL_SEGUNDOS
        while not self._stop.is_set():
            nasceu_em = time.monotonic()
            try:
                await self._observar()
                return  # `stop_event` encerrou o awatch — saída limpa
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("JSONL watcher caiu — religando em %.0fs", espera)
            # Quem viveu bem e caiu agora religa rápido; quem cai em sequência
            # para de martelar um banco que já está em apuros.
            if time.monotonic() - nasceu_em > _RELIGA_RESET_SEGUNDOS:
                espera = _RELIGA_ESPERA_INICIAL_SEGUNDOS
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=espera)
                return  # pediram parada durante a espera
            except TimeoutError:
                espera = min(espera * 2, _RELIGA_ESPERA_MAX_SEGUNDOS)

    async def _observar(self) -> None:
        async for changes in awatch(
            str(self._root),
            stop_event=self._stop,
            watch_filter=self._filter,
            recursive=True,
            rust_timeout=int(_RUST_TIMEOUT_SEGUNDOS * 1000),
            yield_on_timeout=True,
        ):
            # Carimba MESMO sem mudanças (timeout devolve `set()`): é o que
            # prova que o laço está girando, não que chegou dado. Ver
            # `_SAUDE_SEM_PROGRESSO_SEGUNDOS` acima.
            self._last_progress_ms = _now_ms()
            # Fecha a janela entre o snapshot do boot e o registro do inotify.
            for path in tuple(self._catchup_paths):
                await self._process_jsonl(path)
                self._catchup_paths.discard(path)
            for change_type, raw_path in changes:
                if self._ao_mudar_jsonl is not None:
                    path = Path(raw_path)
                    slug = self._slug_for_path(raw_path)
                    if (slug is not None and path.parent.parent.resolve() == self._root_resolved
                            and tmux_driver._SESSION_ID_PATTERN.fullmatch(path.stem)):
                        self._ao_mudar_jsonl(slug, self._root / path.parent.name)
                if change_type != Change.modified and not (self._backfill_current and change_type == Change.added):
                    continue
                await self._process_jsonl(Path(raw_path))

    def _filter(self, change: Change, path: str) -> bool:
        if not path.endswith(".jsonl"):
            return False
        return self._slug_for_path(path) is not None

    def _slug_for_path(self, path: str) -> str | None:
        try:
            rel = Path(path).resolve().relative_to(self._root_resolved)
        except ValueError:
            return None
        return self._slug_by_encoded.get(rel.parts[0]) if rel.parts else None

    async def _process_jsonl(self, path: Path) -> None:
        slug = self._slug_for_path(str(path))
        if slug is None:
            return
        key = str(path)
        last_offset = self._offsets.get(key, 0)
        try:
            # o fim da rajada não interessa mais: quem manda no offset agora é
            # cada linha, marcada só depois de gravada
            new_lines, inode, last_offset = await asyncio.to_thread(
                _read_appended, path, last_offset, self._inodes.get(key),
            )
        except FileNotFoundError:
            return
        if inode != self._inodes.get(key) or last_offset != self._offsets.get(key):
            await self._db.save_jsonl_offsets([(key, inode, last_offset)])
            self._inodes[key], self._offsets[key] = inode, last_offset
        if not new_lines:
            return

        rel = (await asyncio.to_thread(path.resolve)).relative_to(self._root_resolved)
        arquivo_da_sessao = Path(rel.parts[1]).stem if len(rel.parts) > 1 else None
        agent = self._agents[slug]
        runtime = await claude_runtime.runtime_for_agent(agent)
        confirmada = runtime.session_id if runtime is not None else None
        if last_offset == 0 and confirmada is not None and confirmada != arquivo_da_sessao:
            # O primeiro lote após /clear pode preceder a atualização do registro.
            await asyncio.sleep(0.05)
            runtime = await claude_runtime.runtime_for_agent(agent)
            confirmada = runtime.session_id if runtime is not None else None
        # Sem ID confirmado, o arquivo mapeado ao agente mantém o fluxo
        # antigo. Avançar o offset sem aplicar a linha perderia a atualização.
        ativa = arquivo_da_sessao is not None and (confirmada is None or confirmada == arquivo_da_sessao)
        if ativa:
            # Subagentes escrevem abaixo da pasta do UUID da sessão principal.
            # Só a troca dessa sessão zera o estado derivado da linha.
            principal = str(self._root_resolved / rel.parts[0] / f"{arquivo_da_sessao}.jsonl")
            previous_path = self._last_jsonl_by_slug.get(slug)
            if previous_path is not None and previous_path != principal:
                reset_subagent_state_for_slug(slug)
            self._last_jsonl_by_slug[slug] = principal

        for line, offset_depois in new_lines:
            try:
                await self._processar_linha(slug, line, sessao_ativa=arquivo_da_sessao if ativa else None)
            except Exception:
                if not self._desistir_da_linha(str(path), offset_depois):
                    raise  # o supervisor religa e reprocessa ESTA linha
                logger.exception(
                    "JSONL: linha descartada depois de %d tentativas (%s @ %d) — "
                    "segurá-la mais tempo travaria todo o feed atrás dela",
                    _TENTATIVAS_POR_LINHA,
                    path.name,
                    offset_depois,
                )
            # Só agora a linha conta como lida. Marcar antes de gravar foi o que
            # tornou permanente o buraco de 01/09: nem religar nem reiniciar volta.
            await self._db.save_jsonl_offsets([(key, inode, offset_depois)])
            self._offsets[key] = offset_depois
            self._last_progress_ms = _now_ms()

        self._falhas_por_linha.pop(str(path), None)
        if ativa and len(rel.parts) == 2:
            await self._db.upsert_agent_state(slug, jsonl_path=str(path))

    def _desistir_da_linha(self, path: str, offset: int) -> bool:
        """Conta falhas seguidas na MESMA linha; zera quando o offset anda."""
        anterior, tentativas = self._falhas_por_linha.get(path, (None, 0))
        tentativas = tentativas + 1 if anterior == offset else 1
        self._falhas_por_linha[path] = (offset, tentativas)
        return tentativas >= _TENTATIVAS_POR_LINHA

    async def _processar_linha(self, slug: str, line: str, *, sessao_ativa: str | None) -> None:
        payload = parse_dict_or_none(line)
        event_type = str((payload or {}).get("type") or "unknown")
        da_sessao_ativa = bool(
            sessao_ativa and payload and payload.get("sessionId", sessao_ativa) == sessao_ativa
        )
        if da_sessao_ativa and not self._backfill_current:
            update_subagent_state_from_jsonl(slug, payload, event_type)
        if da_sessao_ativa and isinstance(payload, dict):
            evidence = _delivery_evidence(payload)
            if evidence is not None:
                text, via = evidence
                message_key = payload.get("uuid")
                if not isinstance(message_key, str) or not message_key:
                    message_key = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                meta = await self._db.claim_message_origin(
                    agent_slug=slug,
                    executor_kind="tmux",
                    expected_text=text,
                    message_key=message_key,
                    observed_at_ms=_timestamp_ms(payload.get("timestamp")),
                    via=via,
                )
                if meta is not None:
                    payload["meta"] = meta
        if self._backfill_current and payload:
            inserted = await self._db.insert_jsonl_event_once(
                kind=f"jsonl:{event_type}", agent_slug=slug, payload=payload, raw_jsonl=line,
            )
            if inserted is None:
                return
            if da_sessao_ativa:
                update_subagent_state_from_jsonl(slug, payload, event_type)
        else:
            await self._db.insert_task_event(
                kind=f"jsonl:{event_type}", agent_slug=slug, payload=payload,
                raw_jsonl=raw_se_identidade(payload, line),
            )
        if not da_sessao_ativa:
            return
        lifecycle_status, lifecycle_detail = _jsonl_lifecycle(payload, event_type)
        if lifecycle_status is not None:
            await self._db.update_agent_lifecycle(
                slug,
                status=lifecycle_status,
                detail=lifecycle_detail,
                event=f"jsonl:{event_type}",
            )
        await self._db.touch_agent_run_heartbeat(
            slug,
            source_kind=f"jsonl:{event_type}",
        )
        if lifecycle_status is not None:
            await self._db.advance_task_from_lifecycle(
                slug,
                lifecycle_status=lifecycle_status,
                source_event=f"jsonl:{event_type}",
            )
        # Fonte 3 (JSONL lossless): detectar STATE: em texto de mensagens assistant
        if event_type == "assistant" and payload:
            await self._try_detect_checkpoint(slug, payload)

    async def _try_detect_checkpoint(self, slug: str, payload: dict) -> None:
        """Detecta STATE: no texto de mensagem assistant e aciona record_checkpoint."""
        text = _extract_assistant_text(payload)
        if not text:
            return
        cp = parse_checkpoint(text)
        if cp is None:
            return
        # Busca a task running mais recente deste agente como target
        running_tasks = await self._db.list_tasks(assignee=slug, status="running", limit=1)
        if not running_tasks:
            return
        task_id = running_tasks[0]["id"]
        chash = checkpoint_hash(
            state=cp["state"],
            summary=cp.get("summary"),
            files_changed=cp.get("files_changed"),
            next_step=cp.get("next_step"),
        )
        await self._db.record_checkpoint(
            task_id=task_id,
            agent_slug=slug,
            state=cp["state"],
            summary=cp.get("summary"),
            files_changed=cp.get("files_changed"),
            next_step=cp.get("next_step"),
            handoff_to=cp.get("handoff_to"),
            content_hash=chash,
            source="jsonl_watcher",
        )


def _extract_assistant_text(payload: dict) -> str | None:
    """Extrai texto de um evento JSONL assistant. Retorna None se não tiver texto."""
    message = payload.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content or None
    if isinstance(content, list):
        parts = [
            block.get("text", "")
            for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        return "\n".join(p for p in parts if p) or None
    return None


def _read_backfill_batch(path: Path, offset: int, limit: int, inode: int) -> tuple[list[tuple[str, int]], int]:
    lines = []
    with path.open("rb") as source:
        if os.fstat(source.fileno()).st_ino != inode:
            return [], offset
        source.seek(offset)
        for _ in range(128):
            if source.tell() >= limit:
                break
            raw = source.readline(limit - source.tell())
            if not raw.endswith(b"\n"):
                break
            offset = source.tell()
            text = raw.decode("utf-8", errors="replace").rstrip("\n")
            if text.strip():
                lines.append((text, offset))
    return lines, offset


def _read_appended(path: Path, offset: int, inode: int | None) -> tuple[list[tuple[str, int]], int, int]:
    """Devolve linhas completas, inode e posição inicial efetiva do arquivo aberto."""
    with path.open("rb") as f:
        stat = os.fstat(f.fileno())
        if stat.st_ino != inode or stat.st_size < offset:
            offset = 0
        f.seek(offset)
        data = f.read(stat.st_size - offset)
    last_newline = data.rfind(b"\n")
    consumed_bytes = data[: last_newline + 1]
    # O offset de cada linha sai da contagem de BYTES, antes de decodificar:
    # `errors="replace"` troca byte inválido por um caractere de outro tamanho, e
    # linha em branco é pulada — recontar pelo texto erraria a posição.
    lines: list[tuple[str, int]] = []
    posicao = offset
    for bruta in consumed_bytes.split(b"\n")[:-1]:  # o split deixa b"" no fim
        posicao += len(bruta) + 1  # +1 do "\n" consumido
        texto = bruta.decode("utf-8", errors="replace")
        if texto.strip():
            lines.append((texto, posicao))
    return lines, stat.st_ino, offset
