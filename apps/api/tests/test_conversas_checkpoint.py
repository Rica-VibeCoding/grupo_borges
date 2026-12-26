"""O Checkpoint troca o arquivo, mas para o Rica a conversa é uma só (26/12)."""

import json
import os
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from test_conversas_lista import bancada  # noqa: F401
from test_conversas_paginacao import _criar, _ids, _lista, _sid
from test_messages_stream import _build_app, _insert_jsonl

from routers import conversas as conversas_router
from services import conversas

AGORA = time.time()


@pytest.fixture
def corrente(bancada, monkeypatch, tmp_path):  # noqa: F811
    """Três partes da mesma conversa (1 → 2 → 3) e uma conversa solta (9)."""
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path / "checkpoint"))
    for caminho in bancada.pasta.glob("*.jsonl"):
        caminho.unlink()
    for i, quando in ((1, 3000), (2, 2000), (3, 1000), (9, 500)):
        _criar(bancada.pasta, i, texto="Pavan", quando=AGORA - quando)
    _checkpoint(tmp_path, 1, 2, AGORA - 3000, "Berço da Saveiro")
    _checkpoint(tmp_path, 2, 3, AGORA - 2000, "Tampa do berço")
    return bancada


def _fala_na_parte(caminho, quando):
    fala = {"type": "user", "timestamp": datetime.fromtimestamp(quando, timezone.utc).isoformat(),
            "message": {"role": "user", "content": "assunto"}}
    with caminho.open("a", encoding="utf-8") as saida:
        saida.write(json.dumps(fala) + "\n" + '{"type":"last-prompt"}\n')


def _checkpoint(tmp_path, de, para, quando, titulo=None):
    pasta = tmp_path / "checkpoint"
    pasta.mkdir(exist_ok=True)
    with (pasta / "medicao.jsonl").open("a", encoding="utf-8") as saida:
        saida.write(json.dumps({
            "quando": datetime.fromtimestamp(quando, timezone.utc).isoformat(), "evento": "limpo",
            "sessao": _sid(de), "nova": _sid(para), "titulo": titulo,
        }) + "\n")


def test_corrente_vira_uma_linha_com_o_nome_e_os_turnos_de_todas(corrente):
    with TestClient(corrente.app) as client:
        corpo = _lista(client).json()
    assert _ids(corpo) == [_sid(9), _sid(3)]
    item = corpo["conversas"][1]
    assert (item["titulo"], item["titulo_origem"], item["turnos"]) == ("Tampa do berço", "ai", 9)


def test_parte_retomada_volta_a_aparecer(corrente):
    corrente.atuais["pavan"] = _sid(1)
    with TestClient(corrente.app) as client:
        assert _sid(1) in _ids(_lista(client).json())
        corrente.atuais["pavan"] = None
        caminho = corrente.pasta / f"{_sid(1)}.jsonl"
        _fala_na_parte(caminho, AGORA - 700)
        os.utime(caminho, (AGORA - 700, AGORA - 700))
        assert _ids(_lista(client).json()) == [_sid(9), _sid(1), _sid(3)]


def test_so_abrir_a_parte_antiga_nao_corta_a_conversa(corrente):
    _fala_na_parte(corrente.pasta / f"{_sid(1)}.jsonl", AGORA - 3100)
    with TestClient(corrente.app) as client:
        assert _ids(_lista(client).json()) == [_sid(9), _sid(3)]


def test_mesma_parte_em_duas_conversas_nao_mistura_os_nomes(corrente, tmp_path):
    _criar(corrente.pasta, 4, texto="Pavan", quando=AGORA - 300)
    _checkpoint(tmp_path, 1, 4, AGORA - 300, "Nota fiscal")
    with TestClient(corrente.app) as client:
        nomes = {c["id"]: c["titulo"] for c in _lista(client).json()["conversas"]}
    assert (nomes[_sid(3)], nomes[_sid(4)]) == ("Tampa do berço", "Nota fiscal")


def test_sem_o_arquivo_da_ponta_a_parte_de_antes_nao_some(corrente):
    (corrente.pasta / f"{_sid(3)}.jsonl").unlink()
    with TestClient(corrente.app) as client:
        assert _ids(_lista(client).json()) == [_sid(9), _sid(2)]


def test_nome_do_rica_e_estrela_seguem_e_tirar_a_estrela_vale(corrente, tmp_path):
    corrente.db._renomear_conversa("pavan", _sid(3), "Saveiro do Mauricio")
    corrente.db._marcar_estrela("pavan", _sid(3), True)
    _criar(corrente.pasta, 4, texto="Pavan", quando=AGORA - 300)
    _checkpoint(tmp_path, 3, 4, AGORA - 900, "Outro nome")
    corrente.db._estacionar_conversa("pavan", _sid(4), None, "parou aqui", 1)  # linha já existe
    with TestClient(corrente.app) as client:
        item = next(c for c in _lista(client).json()["conversas"] if c["id"] == _sid(4))
        assert (item["titulo"], item["estrela"]) == ("Saveiro do Mauricio", True)
        client.post(f"/api/agents/pavan/conversas/{_sid(4)}/estrela", json={"valor": False})
        item = next(c for c in _lista(client).json()["conversas"] if c["id"] == _sid(4))
        assert item["estrela"] is False
    assert not corrente.db._conversa_meta_do_agente("pavan")[_sid(3)]["estrela"]


def test_leitura_atravessa_as_partes_ate_o_comeco(corrente):
    lidas, cursor = [], None
    with TestClient(corrente.app) as client:
        for _ in range(10):
            params = {"limite": 2} | ({"cursor": cursor} if cursor else {})
            corpo = client.get(f"/api/agents/pavan/conversas/{_sid(3)}/leitura", params=params).json()
            lidas += corpo["mensagens"]
            if (cursor := corpo["proximo_cursor"]) is None:
                break
        intrusa = client.get(
            f"/api/agents/pavan/conversas/{_sid(3)}/leitura", params={"cursor": f"{_sid(9)}~"}
        )
    assert corpo["turnos"] == 9
    assert len(lidas) == len({m["id"] for m in lidas}) == 9
    assert intrusa.status_code == 409


def test_excluir_leva_as_partes_de_antes(corrente, monkeypatch):
    foram = []
    monkeypatch.setattr(
        conversas_router.conversas, "mandar_para_lixeira",
        lambda pasta, sid, caminho: (foram.append(sid), caminho.unlink(), {"id": sid, "pasta_irma": "ausente"})[2],
    )
    with TestClient(corrente.app) as client:
        assert client.delete(f"/api/agents/pavan/conversas/{_sid(3)}").status_code == 200
        assert foram == [_sid(1), _sid(2), _sid(3)]
        assert _ids(_lista(client).json()) == [_sid(9)]


@pytest.mark.parametrize("texto,esperado", [
    ("<task-notification> <task-id>a7</task-id>", None),
    ("The checkpoint plugin sent a message: A conversa foi limpa", None),
    ("[recado 8a15 de bambu] [volta: TMUX=/tmp/x] Peça pronta", "Peça pronta"),
    ('<pasted_content id="5e53"> [recado de87 de pavan] [volta: fora de tmux] Sobe o site', "Sobe o site"),
    ("[recado 9fba de pavan] [volta: TMUX=/tmp/tmux-1002/borg…", None),
    ("[urgente] arruma o deploy", "[urgente] arruma o deploy"),
])
def test_aviso_de_maquina_nao_da_nome(texto, esperado):
    assert conversas._fala_que_da_nome(texto) == esperado


@pytest.mark.asyncio
async def test_chat_sobe_para_antes_do_checkpoint(tmp_path, monkeypatch):
    import httpx

    from routers import agents

    app, db = _build_app(tmp_path)
    monkeypatch.setattr(conversas, "partes_de_antes", lambda _, sid: ["sess-a"] if sid == "sess-b" else [])
    antes = [_insert_jsonl(db, uuid=f"a{i}") for i in range(3)]
    agora = [_insert_jsonl(db, session_id="sess-b", uuid=f"b{i}") for i in range(2)]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        async def pagina(borda):
            return (await client.get("/api/agents/daniel/messages", params={
                "sessionId": "sess-b", "before_id": borda, "limit": 2})).json()
        uma = await pagina(agora[1])
        duas = await pagina(uma["messages"][0]["id"])
    assert [m["id"] for m in uma["messages"]] == [antes[2], agora[0]] and uma["has_more"]
    assert [m["id"] for m in duas["messages"]] == antes[:2] and not duas["has_more"]
    assert {m["session_id"] for m in uma["messages"] + duas["messages"]} == {"sess-b"}
    cauda = await agents._cauda_da_conversa(app, await db.get_agent("daniel"), "sess-b", 4)
    assert [e["id"] for e in cauda] == [*antes[1:], *agora]
    assert {e["payload"]["sessionId"] for e in cauda} == {"sess-b"}
