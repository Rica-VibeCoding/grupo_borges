"""Cerca da bancada: nenhum teste escreve no estado REAL da frota.

Nasceu de um vazamento medido em 16/09. O endpoint `/desligar` passou a carimbar
quem o Rica desliga de propósito, num arquivo do home (`~/.claude/channels/`) —
e a suíte inteira, que já chamava `/desligar` com o driver de tmux dublado mas
sem dublar o carimbo, gravou `canarinho` no arquivo de produção. Um slug que não
existe fica inofensivo; o mesmo descuido sobre um slug de verdade some com o
agente do radar do vigia.

É a mesma armadilha já registrada no MURAL ("teste de API sem mock injeta
payload de verdade no pane tmux real"): fixture com slug de mentira, efeito no
lugar de verdade. Por isso a cerca é `autouse` e vale pra suíte toda — proteção
que cada teste precisa lembrar de pedir é proteção que o próximo teste esquece.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import desligamento_deliberado


@pytest.fixture(autouse=True)
def banco_fora_da_frota(monkeypatch, tmp_path):
    from db.store import GrupoBorgesDB

    caminho = tmp_path / "grupo-borges.db"
    monkeypatch.setenv("GB_DB_PATH", str(caminho))
    GrupoBorgesDB(str(caminho))._apply_schema()
    return caminho


@pytest.fixture(autouse=True)
def checkpoints_fora_do_home(monkeypatch, tmp_path):
    monkeypatch.setenv("CHECKPOINT_DIR", str(tmp_path / "checkpoint"))


@pytest.fixture(autouse=True)
def carimbo_fora_do_home(monkeypatch, tmp_path):
    alvo = tmp_path / "carimbo" / ".desligados-de-proposito.json"
    monkeypatch.setattr(desligamento_deliberado, "CAMINHO", alvo)
    monkeypatch.setattr(desligamento_deliberado, "TRAVA", alvo.with_suffix(".lock"))
    return alvo


@pytest.fixture(autouse=True)
def sem_lancador_local_herdado(monkeypatch):
    # Rodando a suíte de dentro de um agente do cockpit local, o shell herda
    # COCKPIT_LANCADOR e a API inteira desvia para o lançador: 32 testes do
    # caminho padrão quebravam. Quem testa o lançador liga a variável na mão.
    monkeypatch.delenv("COCKPIT_LANCADOR", raising=False)
