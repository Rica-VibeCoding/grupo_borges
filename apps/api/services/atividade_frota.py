"""Projeção do stream global para os cards da frota.

O tipo basta para hooks e eventos nomeados. No JSONL, só o efeito do turno
atravessa a rede. A paridade com efeitoNaCorrida e eventDetail é testada com
os mesmos casos no Python e no Node (fixtures/cockpit-v2/atividade-frota.json).
"""

from __future__ import annotations

import re
from typing import Any

from orchestrator.lifecycle_ruido import eh_interrupcao, eh_ruido_de_lifecycle


def _atividade_usuario(payload: dict, content: Any) -> str | None:
    partes = content if isinstance(content, list) else []
    textos = []
    for parte in partes:
        if not isinstance(parte, dict):
            continue
        if parte.get("type") == "tool_result":
            return "trabalhando"
        if parte.get("type") == "text" and isinstance(parte.get("text"), str):
            textos.append(parte["text"])

    # corrida-em-voo junta os blocos sem separador. O classificador do feed
    # usa uma quebra de linha entre blocos para reconhecer os envelopes.
    cru = content if isinstance(content, str) else "".join(textos)
    if eh_interrupcao(cru):
        return "ocioso"
    if re.fullmatch(r"\s*/[a-zA-Z0-9_:-]+(?:\s[^\n]*)?", cru):
        return None
    texto = ("\n".join(textos) if partes else cru).strip()
    if not texto and not partes:
        return None
    if payload.get("isCompactSummary") is True or texto.startswith(
        (
            "This session is being continued from a previous conversation that ran out of context",
            "Base directory for this skill: /",
        )
    ):
        return None
    if re.fullmatch(
        r"\[Image: original \d+x\d+, displayed at \d+x\d+\. "
        r"Multiply coordinates by [\d.]+ to map to original image\.\]",
        texto,
    ):
        return None
    if re.fullmatch(r"<system-reminder\s*>.*</system-reminder\s*>", texto, re.DOTALL):
        return None
    if re.fullmatch(
        r"<local-command-(?:stdout|caveat)\s*>.*</local-command-(?:stdout|caveat)\s*>",
        texto,
        re.DOTALL,
    ):
        return None
    # parseLocalCommand exige um nome e só aceita tags conhecidas ao redor.
    nome = re.search(r"<command-name\s*>(.*?)</command-name\s*>", texto, re.DOTALL)
    if nome and nome[1].strip() and eh_ruido_de_lifecycle(texto):
        return None
    return "trabalhando"


def _atividade_mensagem(payload: dict) -> str | None:
    message = payload.get("message")
    if not isinstance(message, dict):
        return "trabalhando"  # mesmo fallback de activityFromTaskEvent
    if payload.get("isSidechain") is True or payload.get("is_sidechain") is True:
        return None
    if payload.get("kind") == "system" and payload.get("subtype") == "turn_duration":
        return "ocioso"
    if message.get("role") == "assistant":
        return "trabalhando" if message.get("stop_reason") in (None, "tool_use") else "ocioso"
    if message.get("role") == "user":
        return _atividade_usuario(payload, message.get("content"))
    return None


def projeta_atividade(evento: dict) -> dict:
    kind = evento["kind"]
    payload = evento["payload"] if isinstance(evento["payload"], dict) else {}
    # O router ainda filtra a sessão confirmada antes de descartar o payload.
    dados = {
        "id": evento["id"],
        "agent_slug": evento["agent_slug"],
        "kind": kind,
        "payload": {k: payload[k] for k in ("session_id", "sessionId") if k in payload},
    }
    if kind in ("jsonl:user", "jsonl:assistant"):
        dados["activity"] = _atividade_mensagem(payload)
    elif kind == "jsonl:system":
        sidechain = payload.get("isSidechain") is True or payload.get("is_sidechain") is True
        dados["activity"] = (
            "ocioso" if payload.get("subtype") == "turn_duration" and not sidechain else None
        )

    body = payload["body"] if isinstance(payload.get("body"), dict) else payload
    item = body["item"] if isinstance(body.get("item"), dict) else {}
    for valor in (
        item.get("command"),
        item.get("text"),
        item.get("type"),
        body.get("tool_name"),
        body.get("matcher"),
    ):
        if isinstance(valor, str):
            dados["detail"] = valor[:160]
            break
    return dados
