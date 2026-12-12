"""Contrato do /api/stream?projecao=atividade, compartilhado com frota-activity.test.ts."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from db.store import GrupoBorgesDB
from routers.stream import _event_generator
from services import claude_runtime

CASOS = Path(__file__).resolve().parents[3] / "fixtures/cockpit-v2/atividade-frota.json"


@pytest.fixture
def db(banco_fora_da_frota):
    db = GrupoBorgesDB(str(banco_fora_da_frota))
    db._sync_agents(
        [
            {
                "slug": "tara",
                "name": "Tara",
                "tmux_session": "tara",
                "workspace_path": "/tmp/tara",
                "model_default": "opus",
            }
        ]
    )
    return db


async def _lote(db, *, headers=None, agentes=None, **params):
    state = SimpleNamespace(db=db, settings=SimpleNamespace(poll_interval_ms=0))
    state.agents_config = {"agents": agentes or []}
    request = SimpleNamespace(
        app=SimpleNamespace(state=state),
        headers=headers or {},
        query_params={"since_id": "0", **params},
        is_disconnected=AsyncMock(side_effect=[False, True]),
    )
    return [event async for event in _event_generator(request)]


async def test_turno_com_resultado_grande_so_vai_inteiro_sem_projecao(db):
    turno = [
        (
            "jsonl:assistant",
            {
                "message": {
                    "role": "assistant",
                    "stop_reason": "tool_use",
                    "content": [
                        {
                            "type": "tool_use",
                            "id": "tu-1",
                            "name": "Bash",
                            "input": {"command": "ls"},
                        }
                    ],
                }
            },
        ),
        (
            "jsonl:user",
            {
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "tu-1", "content": "x" * 102_400},
                    ],
                }
            },
        ),
        (
            "jsonl:assistant",
            {"message": {"role": "assistant", "stop_reason": "end_turn", "content": "pronto"}},
        ),
    ]
    ids = [await db.insert_task_event(kind, agent_slug="tara", payload=p) for kind, p in turno]
    completo = await _lote(db)
    frota = await _lote(db, projecao="atividade")
    assert [json.loads(e["data"])["payload"] for e in completo] == [p for _, p in turno]
    assert [(e["id"], e["event"]) for e in frota] == [
        (str(i), kind) for i, (kind, _) in zip(ids, turno, strict=True)
    ]
    antes = [len(e["data"].encode()) for e in completo]
    depois = [len(e["data"].encode()) for e in frota]
    print(f"data UTF-8: {antes} ({sum(antes)} B) -> {depois} ({sum(depois)} B)")
    assert max(depois) < 2048
    assert [json.loads(e["data"]) for e in frota] == [
        {"id": i, "agent_slug": "tara", "kind": kind, "activity": estado}
        for i, (kind, _), estado in zip(
            ids, turno, ("trabalhando", "trabalhando", "ocioso"), strict=True
        )
    ]


async def test_projecao_preserva_sinais_do_classificador(db):
    esperados = []
    for caso in json.loads(CASOS.read_text()):
        kind = caso["kind"]
        i = await db.insert_task_event(kind, agent_slug="tara", payload=caso["payload"])
        esperados.append({"id": i, "agent_slug": "tara", "kind": kind, **caso["projection"]})
    assert [json.loads(e["data"]) for e in await _lote(db, projecao="atividade")] == esperados


async def test_projecao_limita_detalhe_e_descarta_conteudo_do_assistente(db):
    grande = "💡" * 100_000
    await db.insert_task_event(
        "tara.exec.started", agent_slug="tara", payload={"item": {"text": grande}}
    )
    await db.insert_task_event(
        "jsonl:assistant",
        agent_slug="tara",
        payload={
            "message": {"role": "assistant", "content": grande},
            "toolUseResult": grande,
        },
    )
    item, resposta = await _lote(db, projecao="atividade")
    assert max(len(e["data"].encode()) for e in (item, resposta)) < 2048
    assert json.loads(item["data"])["detail"] == grande[:160]
    assert json.loads(resposta["data"])["activity"] == "trabalhando"


async def test_projecao_respeita_cursor_e_sessao_sem_repassar_identificadores(db, monkeypatch):
    monkeypatch.setattr(
        claude_runtime,
        "runtime_for_agent",
        AsyncMock(
            return_value=SimpleNamespace(session_id="atual"),
        ),
    )
    cursor = await db.insert_task_event("dispatch", agent_slug="tara")
    await db.insert_task_event("hook:Stop", agent_slug="tara", payload={"session_id": "outra"})
    await db.insert_task_event("jsonl:user", agent_slug="tara", payload={"sessionId": "outra"})
    atual = await db.insert_task_event(
        "jsonl:user", agent_slug="tara", payload={"sessionId": "atual"}
    )
    sem_id = await db.insert_task_event("hook:Stop", agent_slug="tara")
    lote = await _lote(
        db, projecao="atividade", agentes=[{"slug": "tara"}], headers={"last-event-id": str(cursor)}
    )
    assert [json.loads(e["data"]) for e in lote] == [
        {"id": atual, "kind": "jsonl:user", "agent_slug": "tara", "activity": "trabalhando"},
        {"id": sem_id, "kind": "hook:Stop", "agent_slug": "tara"},
    ]


async def test_recibo_continua_completo_sem_opt_in(db):
    recibo = {"agent_slug": "tara", "delivery_id": "d1", "via": "turno"}
    await db.insert_task_event("entrega.confirmada", agent_slug="tara", payload=recibo)
    (evento,) = await _lote(db, limit="500")
    assert evento["event"] == "entrega.confirmada"
    assert json.loads(evento["data"])["payload"] == recibo
