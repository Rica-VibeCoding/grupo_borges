from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest

from db.store import GrupoBorgesDB
from main import app
from routers import agents
from services import tmux_driver
from services.pergunta_plano import detecta_pergunta_plano

_FIXTURES = Path(__file__).parent / "fixtures" / "pergunta_plano"
_PENDENTE = "/api/agents/plano-pendente"
_RESPONDER = "/api/agents/teste-plano/plano/responder"
_RESPONDER_POR_SESSAO = "/api/agents/plano/responder-por-sessao"
_SESSAO = "pane-teste-plano"
_IDENTIDADE = {"Tailscale-User-Login": "teste@example.org"}


def _tela(nome: str = "auto_mode_160col") -> str:
    return (_FIXTURES / f"{nome}.txt").read_text(encoding="utf-8")


def _hook() -> dict:
    linha = (_FIXTURES / "gancho_permissionrequest.jsonl").read_text(encoding="utf-8").splitlines()[0]
    return {**json.loads(linha), "tmux_session": _SESSAO}


@pytest.mark.parametrize(("nome", "rotulo", "foco", "feedback"), [
    ("auto_mode_160col", "Yes, and use auto mode", 1, "Tell Claude what to change"),
    ("canario_bypass_200col", "Yes, and switch to BYPASS PERMISSIONS (no further prompts) for this session",
     1, "Tell Claude what to change"),
    ("opcao3_digitando_160col", "Yes, and use auto mode", 3, "use o nome tchau.txt"),
])
def test_detecta_menu_no_excerpt_da_frota(nome, rotulo, foco, feedback):
    excerpt = tmux_driver._clean_pane_lines(_tela(nome).splitlines(), max_chars=1200)
    for texto in (_tela(nome), excerpt):
        pergunta = detecta_pergunta_plano(texto)
        assert pergunta is not None
        assert pergunta.em_foco == foco
        assert [(o.numero, o.rotulo, o.acao) for o in pergunta.opcoes] == [
            (1, rotulo, "aprovar_tudo"),
            (2, "Yes, manually approve edits", "aprovar_manual"),
            (3, feedback, "mudar"),
        ]


def test_rejeita_menu_antigo_e_opcoes_sem_titulo():
    tela = _tela("canario_bypass_200col")
    assert detecta_pergunta_plano(tela + "\n● Menu citado acima.\n❯ ") is None
    assert detecta_pergunta_plano(tela.replace("Would you like to proceed?", "")) is None
    assert detecta_pergunta_plano(tela + "\nClaude continua trabalhando\n───── Canário ─") is None


def test_mantem_opcao_desconhecida_sem_acao():
    tela = _tela().replace("3. Tell Claude what to change", "3. Tell Claude what to change\n   4. Help")
    pergunta = detecta_pergunta_plano(tela)
    assert pergunta is not None
    assert pergunta.opcoes[-1].rotulo == "Help"
    assert pergunta.opcoes[-1].acao is None


@pytest.fixture
async def bancada(banco_fora_da_frota, monkeypatch):
    agente = {
        "slug": "teste-plano", "name": "Teste Plano", "tmux_session": _SESSAO,
        "workspace_path": "/tmp/teste-plano", "model_default": "opus",
    }
    db = GrupoBorgesDB(str(banco_fora_da_frota))
    db._sync_agents([agente])
    monkeypatch.setattr(app.state, "db", db, raising=False)
    monkeypatch.setattr(app.state, "agents_config", {"agents": [agente]}, raising=False)
    monkeypatch.setattr(app.state, "planos_pendentes", {}, raising=False)
    monkeypatch.setattr(app.state, "respostas_plano_lock", {}, raising=False)
    monkeypatch.setattr(agents, "_RESPOSTA_PLANO_INTERVALO_S", 0.005)
    monkeypatch.setattr(agents, "_RESPOSTA_PLANO_TIMEOUT_S", 0.05)
    captura = AsyncMock(return_value=_tela())
    tecla = AsyncMock(return_value=True)
    feedback = AsyncMock(return_value=True)
    monkeypatch.setattr(tmux_driver, "capture_pane_excerpt", captura)
    monkeypatch.setattr(tmux_driver, "send_named_key", tecla)
    monkeypatch.setattr(tmux_driver, "send_plan_feedback", feedback)
    monkeypatch.setattr(tmux_driver, "list_session_inventory", AsyncMock(
        return_value=tmux_driver.TmuxSessionInventory({_SESSAO}, {_SESSAO})
    ))
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 54321))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as cliente:
        yield cliente, captura, tecla, feedback


async def test_hook_e_frota_usam_mesmo_excerpt(bancada):
    cliente, captura, _, _ = bancada
    hook = _hook()
    resposta = await cliente.post(_PENDENTE, json=hook)
    assert resposta.status_code == 200
    id_plano = resposta.json()["id"]
    assert 0 < len(id_plano) <= 12
    assert app.state.planos_pendentes["teste-plano"]["criado_em"] > 0

    frota = await cliente.get("/api/fleet", headers=_IDENTIDADE)
    assert frota.status_code == 200
    agente = frota.json()["agents"][0]
    assert agente["pane_excerpt"] == _tela()
    assert agente["pergunta_plano"] == {
        "id": id_plano, "plano": hook["tool_input"]["plan"], "em_foco": 1,
        "opcoes": [
            {"numero": 1, "rotulo": "Yes, and use auto mode", "acao": "aprovar_tudo"},
            {"numero": 2, "rotulo": "Yes, manually approve edits", "acao": "aprovar_manual"},
            {"numero": 3, "rotulo": "Tell Claude what to change", "acao": "mudar"},
        ],
    }
    captura.assert_awaited_once_with(_SESSAO)

    captura.return_value = "Claude está trabalhando."
    frota = await cliente.get("/api/fleet", headers=_IDENTIDADE)
    assert frota.json()["agents"][0]["pergunta_plano"] is None


async def test_frota_tem_menu_mesmo_sem_hook(bancada, monkeypatch, tmp_path):
    from routers import fleet

    # Sem gancho e sem o arquivo do rodapé nesta máquina: menu sem texto.
    monkeypatch.setattr(fleet, "_PASTA_DOS_PLANOS", tmp_path)
    cliente, _, _, _ = bancada
    frota = await cliente.get("/api/fleet", headers=_IDENTIDADE)
    pergunta = frota.json()["agents"][0]["pergunta_plano"]
    assert pergunta["id"] is None and pergunta["plano"] is None
    assert pergunta["em_foco"] == 1


@pytest.mark.parametrize(("acao", "key"), [
    ("aprovar_tudo", "2"), ("aprovar_manual", "1"), ("fechar", "Escape"),
])
async def test_resposta_por_slug_usa_digito_da_tela_e_limpa_pendente(bancada, acao, key):
    cliente, captura, tecla, feedback = bancada
    await cliente.post(_PENDENTE, json=_hook())
    tela = _tela().replace("1. Yes, and use auto mode", "1. Yes, manually approve edits")
    tela = tela.replace("2. Yes, manually approve edits", "2. Yes, and use auto mode")
    captura.side_effect = [tela, None, tela, "Claude está trabalhando."]
    resposta = await cliente.post(_RESPONDER, json={"acao": acao}, headers=_IDENTIDADE)
    assert resposta.status_code == 200 and resposta.json() == {"respondida": True}
    tecla.assert_awaited_once_with(_SESSAO, key)
    feedback.assert_not_awaited()
    assert not app.state.planos_pendentes


async def test_resposta_do_telegram_encaminha_feedback_literal(bancada):
    cliente, captura, tecla, feedback = bancada
    captura.side_effect = [_tela(), "Claude pediu as mudanças."]
    texto = "Escape\nMude para tchau.txt"
    resposta = await cliente.post(_RESPONDER_POR_SESSAO, json={
        "tmux_session": _SESSAO, "acao": "mudar", "texto": texto,
    })
    assert resposta.status_code == 200 and resposta.json() == {"respondida": True}
    feedback.assert_awaited_once_with(_SESSAO, "3", texto)
    tecla.assert_not_awaited()


@pytest.mark.parametrize("caminho", [_RESPONDER, _RESPONDER_POR_SESSAO])
async def test_sem_menu_recusa_resposta(bancada, caminho):
    cliente, captura, tecla, feedback = bancada
    captura.return_value = _tela() + "\nClaude está trabalhando."
    resposta = await cliente.post(caminho, json={"tmux_session": _SESSAO, "acao": "fechar"}, headers=_IDENTIDADE)
    assert resposta.status_code == 409
    assert resposta.json() == {"detail": {"code": "sem_pergunta_plano"}}
    tecla.assert_not_awaited()
    feedback.assert_not_awaited()


@pytest.mark.parametrize("texto", [None, "", "  ", "a" * 4001])
async def test_mudar_exige_texto_valido(bancada, texto):
    cliente, captura, _, _ = bancada
    resposta = await cliente.post(_RESPONDER, json={"acao": "mudar", "texto": texto}, headers=_IDENTIDADE)
    assert resposta.status_code == 422
    captura.assert_not_awaited()


async def test_menu_que_continua_aberto_mantem_pendente(bancada):
    cliente, _, _, _ = bancada
    hook = await cliente.post(_PENDENTE, json=_hook())
    resposta = await cliente.post(_RESPONDER, json={"acao": "aprovar_tudo"}, headers=_IDENTIDADE)
    assert resposta.status_code == 200 and resposta.json() == {"respondida": False}
    assert app.state.planos_pendentes["teste-plano"]["id"] == hook.json()["id"]


async def test_respostas_concorrentes_so_apertam_uma_tecla(bancada):
    cliente, captura, tecla, _ = bancada
    captura.side_effect = [_tela(), "Claude está trabalhando.", "Claude está trabalhando."]
    respostas = await asyncio.gather(
        cliente.post(_RESPONDER, json={"acao": "aprovar_tudo"}, headers=_IDENTIDADE),
        cliente.post(_RESPONDER_POR_SESSAO, json={"tmux_session": _SESSAO, "acao": "fechar"}),
    )
    assert sorted(resposta.status_code for resposta in respostas) == [200, 409]
    assert tecla.await_count == 1


async def test_rotas_por_sessao_respeitam_a_origem_e_a_frota(bancada):
    cliente, captura, _, _ = bancada
    hook = await cliente.post(_PENDENTE, json=_hook(), headers={"X-Forwarded-For": "100.64.0.2"})
    assert hook.status_code == 403
    telegram = await cliente.post(_RESPONDER_POR_SESSAO, json={"tmux_session": _SESSAO, "acao": "fechar"},
                                  headers={"X-Forwarded-For": "100.64.0.2"})
    assert telegram.status_code == 401
    desconhecida = await cliente.post(_RESPONDER_POR_SESSAO, json={"tmux_session": "fora", "acao": "fechar"})
    assert desconhecida.status_code == 404
    captura.assert_not_awaited()


@pytest.mark.parametrize("paste_returncode", [0, 1])
def test_driver_cola_entre_digito_e_enter(monkeypatch, paste_returncode):
    servidor = Mock(socket_name=None)
    pane = servidor.sessions.get.return_value.active_pane
    pane.cmd.side_effect = [Mock(returncode=0), Mock(returncode=paste_returncode), Mock(returncode=0)]
    monkeypatch.setattr(tmux_driver, "_server_for", Mock(return_value=servidor))
    load = Mock(return_value="feedback-buffer")
    monkeypatch.setattr(tmux_driver, "_load_tmux_buffer", load)

    texto = "Escape\nMude para tchau.txt"
    assert tmux_driver._send_plan_feedback_sync(_SESSAO, "3", texto) is (paste_returncode == 0)
    load.assert_called_once_with(servidor, texto)
    comandos = [call("send-keys", "3"), call("paste-buffer", "-d", "-p", "-r", "-b", "feedback-buffer")]
    if paste_returncode == 0:
        comandos.append(call("send-keys", "Enter"))
    else:
        servidor.cmd.assert_called_once_with("delete-buffer", "-b", "feedback-buffer")
    assert pane.cmd.call_args_list == comandos


def test_rodape_entrega_o_arquivo_do_plano():
    texto = (_FIXTURES / "canario_bypass_200col.txt").read_text()
    assert detecta_pergunta_plano(texto).arquivo == (
        "~/.claude/plans/concurrent-leaping-rain-of-3fd3232a-4c13-4cca-815d-5bcf9c048a37.md"
    )


def test_plano_do_arquivo_so_dentro_da_pasta_dos_planos(tmp_path, monkeypatch):
    from routers import fleet

    pasta = tmp_path / "plans"
    pasta.mkdir()
    (pasta / "a.md").write_text("# Plano A")
    (tmp_path / "fora.md").write_text("segredo")
    monkeypatch.setattr(fleet, "_PASTA_DOS_PLANOS", pasta)
    assert fleet._plano_do_arquivo(str(pasta / "a.md")) == "# Plano A"
    assert fleet._plano_do_arquivo(str(pasta / ".." / "fora.md")) is None
    assert fleet._plano_do_arquivo(None) is None
