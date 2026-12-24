import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from services import checkpoints


@pytest.fixture
def medicao(monkeypatch, tmp_path):
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path))
    arquivo = tmp_path / "medicao.jsonl"

    def grava(*itens):
        with arquivo.open("a", encoding="utf-8") as saida:
            for evento, sessao, nova in itens:
                saida.write(json.dumps({"evento": evento, "sessao": sessao, "nova": nova}) + "\n")

    return grava


def test_conta_a_corrente_e_zera_em_conversa_nova(medicao):
    medicao(("limpando", "a", None), ("limpo", "a", "b"), ("entregue", "a", "b"), ("limpo", "b", "c"))
    assert [checkpoints.quantos(s) for s in ("a", "b", "c", "outra", None)] == [0, 1, 2, 0, 0]


def test_ve_o_checkpoint_que_acabou_de_rodar(medicao):
    medicao(("limpo", "a", "b"))
    assert checkpoints.quantos("b") == 1
    medicao(("limpo", "b", "c"))
    assert checkpoints.quantos("c") == 2


def test_cancelado_nao_conta_e_laco_nao_trava(medicao):
    medicao(("cancelado", "a", "b"), ("limpo", "x", "y"), ("limpo", "y", "x"))
    assert checkpoints.quantos("b") == 0
    assert checkpoints.quantos("x") == 2


def test_sem_arquivo_e_linha_quebrada(medicao, tmp_path):
    assert checkpoints.quantos("a") == 0
    (tmp_path / "medicao.jsonl").write_text('{"evento": "lim\n[1]\n', encoding="utf-8")
    assert checkpoints.quantos("a") == 0


def test_byte_quebrado_nao_zera_os_outros(medicao, tmp_path):
    medicao(("limpo", "a", "b"))
    with (tmp_path / "medicao.jsonl").open("ab") as saida:
        saida.write(b'{"evento": "limpo", "motivo": "n\xc3')
    assert checkpoints.quantos("b") == 1


def test_voltar_por_copia_mantem_a_conta(medicao):
    medicao(("limpo", "a", "b"))
    checkpoints.registrar_copia("b", "copia")
    assert checkpoints.quantos("copia") == 1
    medicao(("limpo", "copia", "c"))
    assert checkpoints.quantos("c") == 2


def test_copia_que_nao_subiu_ja_tem_a_conta(medicao, monkeypatch):
    from routers import conversas
    from services import rewind

    medicao(("limpo", "a", "b"))
    vista_na_subida = []

    async def nada(*_):
        return None

    async def nao_sobe(_agent, _pasta, nova):
        vista_na_subida.append(checkpoints.quantos(nova))
        return "prazo"

    monkeypatch.setattr(conversas, "_pasta_no_app", lambda *_: Path("/x"))
    monkeypatch.setattr(conversas, "_voltar_para_a_anterior", nada)
    monkeypatch.setattr(conversas, "_subir_e_esperar", nao_sobe)
    monkeypatch.setattr(conversas.tmux_driver, "shutdown_agent", nada)
    monkeypatch.setattr(conversas.desligamento_deliberado, "marcar", lambda *_: None)
    monkeypatch.setattr(conversas.desligamento_deliberado, "desmarcar", lambda *_: None)
    monkeypatch.setattr(rewind, "fork_ate", lambda *_: "copia")
    app = SimpleNamespace(state=SimpleNamespace(db=None))
    agent = {"slug": "teste-copia", "tmux_session": "teste-copia", "workspace_path": "/x"}
    with pytest.raises(rewind.RewindError, match="religar_falhou"):
        asyncio.run(conversas.voltar_por_copia(app, agent, Path("/x/b.jsonl"), "p", "c"))
    assert vista_na_subida == [1]
    assert checkpoints.quantos("copia") == 1


@pytest.fixture
def estado(medicao, tmp_path):
    def grava(sessao, fase, ha=0, **mais):
        (tmp_path / sessao).mkdir(exist_ok=True)
        (tmp_path / sessao / "estado.json").write_text(
            json.dumps({"sessao": sessao, "fase": fase, "mudou": time.time() - ha, **mais}), encoding="utf-8")

    return grava


@pytest.mark.parametrize("fase, tela, prazo", [
    ("preparando", "guardando", 300), ("limpando", "guardando", 300), ("adiado", "esperando", 7200),
    ("limpo", "guardando", 300), ("entregue", "feito", 30), ("reprovada", "falhou", 180), ("vazia", "falhou", 180),
])
def test_andamento_traduz_a_fase_e_vence(estado, fase, tela, prazo):
    estado("a", fase, motivo="porque sim")
    visto = checkpoints.andamento("a")
    assert (visto["fase"], visto["etapa"], visto["motivo"]) == (tela, fase, "porque sim")
    estado("a", fase, ha=prazo + 5)
    assert checkpoints.andamento("a") is None


def test_andamento_feito_aparece_na_conversa_nova(estado, medicao):
    medicao(("limpo", "a", "b"))
    estado("a", "entregue", nova="b")
    assert checkpoints.andamento("b")["fase"] == "feito"
    estado("b", "adiado", motivo="x")
    assert checkpoints.andamento("b")["fase"] == "esperando"


def test_andamento_sem_nada_a_dizer(estado, tmp_path):
    assert checkpoints.andamento(None) is None
    assert checkpoints.andamento("nunca") is None
    estado("a", "cancelado")
    assert checkpoints.andamento("a") is None
    (tmp_path / "a" / "estado.json").write_text("[1", encoding="utf-8")
    assert checkpoints.andamento("a") is None
