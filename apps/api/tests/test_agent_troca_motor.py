"""Troca de motor HTTP com banco real e tmux simulado."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI

from db.store import GrupoBorgesDB
from routers import agents
from services import claude_runtime, proxy_catalog

TROCA = "/api/agents/pavan/troca-de-motor"
ESCOLHA = {"familia": "codex-proxy", "modelo": "gpt-6-astra", "esforco": "max"}
MODELO = "gpt-6-astra[1m]"
HOOK = "/api/agents/sessao-iniciada"
PASSOS = ("conferida", "turno_livre", "gravada", "desligado", "subindo", "confirmada")


@pytest.fixture
async def cockpit(tmp_path, monkeypatch):
    db = GrupoBorgesDB(str(tmp_path / "teste.db"))
    await db.startup()
    agent = {
        "slug": "pavan", "name": "José Pavan", "tmux_session": "pane-pavan",
        "workspace_path": str(tmp_path / "pavan"), "model_default": "claude-opus-5-6",
    }
    await db.sync_agents_from_yaml([agent])
    await db.upsert_agent_state("pavan", model="claude-opus-5-6")

    app = FastAPI()
    app.state.db = db
    app.state.agents_config = {"agents": [agent]}
    app.include_router(agents.router, prefix="/api/agents")
    desligar = AsyncMock(return_value={
        "attempted": True, "sessao_encerrada": True, "scopes_resistiram": [],
    })
    boot = AsyncMock(return_value={"attempted": True, "confirmed": False})
    monkeypatch.setattr(agents.tmux_driver, "shutdown_agent", desligar)
    monkeypatch.setattr(agents.tmux_driver, "boot_agent", boot)
    monkeypatch.setattr(
        agents.tmux_driver, "responder_dialogo_de_conta", AsyncMock(return_value=False),
    )
    monkeypatch.setattr(claude_runtime, "runtime_for_agent", AsyncMock(return_value=None))
    monkeypatch.setattr(agents, "_TROCA_BOOT_LOG", tmp_path / "boot.log")
    monkeypatch.setattr(agents.desligamento_deliberado, "marcar", Mock())
    monkeypatch.setattr(agents.desligamento_deliberado, "desmarcar", Mock())
    monkeypatch.setattr(agents, "_TROCA_CONFIRMACAO_S", 1)
    monkeypatch.setattr(proxy_catalog, "catalogo", lambda *, forcar=False: (
        proxy_catalog.Modelo(
            MODELO, "GPT-6 Astra", "gpt-6-astra", ("high", "max", "ultra"), ("high", "max"),
        ),
        proxy_catalog.Modelo(
            "gpt-6-luna[1m]", "GPT-6 Luna", "gpt-6-luna", ("low", "max"), ("low", "max"),
        ),
    ))
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 5000))
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8002") as client:
        yield client, db, agent, desligar, boot
        await agents.concluir_trocas_de_motor(app)
    await db.shutdown()


@pytest.fixture
def statusline(tmp_path, monkeypatch):
    monkeypatch.setattr(claude_runtime, "Path", lambda caminho: tmp_path if caminho == "/tmp" else Path(caminho))

    def gravar(sid, updated_at, *, escrita_em_ms=None, **campos):
        caminho = tmp_path / f"cc-status-{sid}.json"
        caminho.write_text(json.dumps({
            "session_id": sid, "updated_at": updated_at, "model": {"id": MODELO}, **campos,
        }))
        if escrita_em_ms is not None:
            ns = escrita_em_ms * 1_000_000
            os.utime(caminho, ns=(ns, ns))

    return gravar


async def esperar(client, condicao):
    async with asyncio.timeout(3):
        while True:
            res = await client.get(f"{TROCA}/atual")
            assert res.status_code == 200
            operacao = res.json()
            if operacao and condicao(operacao):
                return operacao
            await asyncio.sleep(0.005)


@pytest.mark.parametrize(("mudanca", "motivo"), [
    ({"familia": "outra"}, "Família inválida"),
    ({"modelo": "claude-opus-5-6"}, "não pertence"),
    ({"esforco": "low"}, "não aceita"),
    ({"modelo": "gpt-6-luna", "esforco": "ultra"}, "não aceita"),
    ({"esforco": "ultra"}, "proxy do Claude Code"),
])
async def test_escolha_invalida_nao_toca_no_agente(cockpit, mudanca, motivo):
    client, db, _, desligar, boot = cockpit
    resposta = await client.post(TROCA, json=ESCOLHA | mudanca)
    assert resposta.status_code == 422
    assert motivo in resposta.json()["detail"]
    assert await db.troca_motor_atual("pavan") is None
    assert (await db.get_agent("pavan"))["state_model"] == "claude-opus-5-6"
    desligar.assert_not_called()
    boot.assert_not_called()


@pytest.mark.parametrize("familia", ["codex-proxy", "opencode"])
async def test_lancador_local_aceita_troca_para_outra_familia(cockpit, monkeypatch, familia):
    client, db, _, desligar, boot = cockpit
    monkeypatch.setenv("COCKPIT_LANCADOR", "/opt/agente.sh")
    escolha = ESCOLHA if familia == "codex-proxy" else {
        "familia": familia, "modelo": "deepseek-v4.1-flash[1m]", "esforco": "high",
    }
    resposta = await client.post(TROCA, json=escolha)
    assert resposta.status_code == 202
    atual = await esperar(client, lambda op: op["passos"][4]["estado"] == "ok")
    modelo = MODELO if familia == "codex-proxy" else escolha["modelo"]
    card = await db.get_agent("pavan")
    assert card["motor_familia"] == familia and card["state_model"] == modelo
    assert atual["tipo"] == "boot"
    desligar.assert_awaited_once_with("pane-pavan")
    boot.assert_awaited_once_with("pane-pavan", model=None, troca_motor_id=resposta.json()["id"])


async def test_ocupado_exige_force_e_so_reserva_uma_operacao(cockpit):
    client, db, _, _, boot = cockpit
    await db.update_agent_lifecycle("pavan", status="trabalhando", detail=None, event="teste")
    ocupado = await client.post(TROCA, json=ESCOLHA)
    assert ocupado.status_code == 409
    assert ocupado.json() == {"detail": "agent_busy_confirm_required"}
    boot.assert_not_called()

    async def postar():
        return await client.post(TROCA, json=ESCOLHA | {"force": True})

    duas = await asyncio.gather(postar(), postar())
    assert sorted(res.status_code for res in duas) == [202, 409]
    conflito = next(res for res in duas if res.status_code == 409)
    assert conflito.json() == {"detail": "troca_de_motor_em_curso"}


@pytest.mark.parametrize(("familia", "reportado", "estado"), [
    ("codex-proxy", "gpt-6-astra", "ok"),
    ("codex-proxy", "gpt-6-astra[1m]", "ok"),
    ("codex-proxy", "gpt-6.2-sol[1m]", "falhou"),
    ("anthropic", "claude-sonnet-5-6", "ok"),
])
async def test_passos_gravam_antes_do_boot_e_confirmam_so_o_modelo_reportado(
    cockpit, monkeypatch, familia, reportado, estado,
):
    client, db, agent, desligar, boot = cockpit
    assert (await client.get(f"{TROCA}/atual")).json() is None
    if familia == "anthropic":
        monkeypatch.setenv("COCKPIT_LANCADOR", "/opt/agente.sh")
        monkeypatch.setattr(claude_runtime, "runtime_for_agent", AsyncMock(return_value=None))
        escolha = {"familia": familia, "modelo": "sonnet", "esforco": "xhigh"}
        modelo_gravado, campo_esforco, modelo_boot = "sonnet", "motor_esforco", "sonnet"
    else:
        escolha = ESCOLHA
        modelo_gravado, campo_esforco, modelo_boot = MODELO, "codex_reasoning_effort", None

    async def ligar(session, *, model, troca_motor_id):
        desligar.assert_awaited_once_with("pane-pavan")
        assert session == "pane-pavan" and model == modelo_boot
        card = (await client.get("/api/agents/pavan")).json()
        assert card["state_model"] == modelo_gravado
        assert card["motor_familia"] == familia
        assert card[campo_esforco] == escolha["esforco"]
        if estado == "falhou":
            agents._TROCA_BOOT_LOG.write_text(
                "[06:56:28] [motor] FALLBACK troca=outra sessão=pane-pavan — antigo\n"
                f"[06:56:28] [motor] FALLBACK troca={troca_motor_id} sessão=pane-pavan — usando Sol\n"
            )
        relato = {
            "session_id": "conversa-original", "cwd": agent["workspace_path"],
            "source": "resume", "model": reportado, "tmux_session": session,
            "operacao_id": troca_motor_id,
        }
        for alteracao in (
            {"cwd": "/tmp/outro-workspace"}, {"tmux_session": "outro-pane"},
            {"operacao_id": None}, {"model": None}, {"source": "compact"},
        ):
            ignorado = await client.post(HOOK, json=relato | alteracao)
            assert ignorado.json() == {"aceito": False}
        assert (await client.post(HOOK, json=relato)).json() == {"aceito": True}
        return {"attempted": True, "confirmed": False}

    boot.side_effect = ligar
    criada = await client.post(TROCA, json=escolha)
    assert criada.status_code == 202
    assert criada.json()["passos"][1]["estado"] == "pendente"
    atual = await esperar(client, lambda op: op["estado"] != "andando")
    assert atual["id"] == criada.json()["id"]
    assert atual["tipo"] == "boot"
    assert atual["escolha"] == escolha | {"modelo": modelo_gravado, "force": False}
    assert atual["modelo_confirmado"] == reportado
    assert atual["estado"] == estado
    assert tuple(p["nome"] for p in atual["passos"]) == PASSOS
    assert [p["estado"] for p in atual["passos"]] == ["ok"] * 5 + [estado]
    assert all(isinstance(p["timestamp"], int) for p in atual["passos"])
    assert atual["encerrada_em"] >= atual["criada_em"]
    assert (await client.get(f"{TROCA}/atual")).json() == atual
    if estado == "falhou":
        assert reportado in atual["passos"][-1]["detalhe"]
        assert "Fallback no boot" in atual["passos"][-2]["detalhe"]
        assert "antigo" not in atual["passos"][-2]["detalhe"]
        assert familia not in await db.ultimos_modelos_por_familia("pavan")


async def test_boot_sem_relato_expira_mesmo_com_tmux_confirmado(cockpit, monkeypatch):
    client, _, agent, _, boot = cockpit
    monkeypatch.setattr(agents, "_TROCA_CONFIRMACAO_S", 0.05)
    boot.return_value = {"attempted": True, "confirmed": True}
    criada = await client.post(TROCA, json=ESCOLHA)
    assert criada.status_code == 202
    assert criada.json()["tipo"] is None
    falhou = await esperar(client, lambda op: op["estado"] == "falhou")
    assert falhou["modelo_confirmado"] is None
    assert "não confirmou" in falhou["passos"][-1]["detalhe"]
    atrasado = await client.post(HOOK, json={
        "session_id": "antiga", "cwd": agent["workspace_path"], "source": "startup", "model": MODELO,
    })
    assert atrasado.json() == {"aceito": False}
    assert (await client.get(f"{TROCA}/atual")).json() == falhou


async def test_boot_confirma_depois_de_responder_os_dois_dialogos_de_conta(
    cockpit, monkeypatch, statusline,
):
    client, _, _, _, boot = cockpit
    monkeypatch.setattr(agents, "_TROCA_STATUSLINE_INTERVALO_S", 0.01)

    async def ligar(*_, **__):
        claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime("nova", "idle")
        return {"attempted": True, "confirmed": False}

    respostas = iter([False, True, True])

    async def responder(sessao):
        assert sessao == "pane-pavan"
        respondeu = next(respostas)
        if respondeu and dialogo.await_count == 3:
            statusline("nova", int(time.time()), effort={"level": "max"})
        return respondeu

    boot.side_effect = ligar
    dialogo = agents.tmux_driver.responder_dialogo_de_conta
    dialogo.side_effect = responder
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    detalhe = terminou["passos"][-1]["detalhe"]
    assert terminou["estado"] == "ok", detalhe
    assert terminou["modelo_confirmado"] == MODELO
    assert dialogo.await_count == 3
    assert "Diálogo de troca de conta respondido no Claude Code." in detalhe


@pytest.mark.parametrize("nivel", ["max", None, "high"])
async def test_boot_codex_proxy_confirma_pela_statusline(cockpit, monkeypatch, statusline, nivel):
    client, _, agent, _, boot = cockpit
    monkeypatch.setattr(agents, "_TROCA_STATUSLINE_INTERVALO_S", 0.01)
    runtime = claude_runtime.runtime_for_agent
    runtime.return_value = claude_runtime.ClaudeRuntime("anterior", "idle")

    async def ligar(session, *, model, troca_motor_id):
        relato = await client.post(HOOK, json={
            "session_id": "nova", "cwd": agent["workspace_path"], "source": "resume",
            "hook_event_name": "SessionStart", "tmux_session": session, "operacao_id": troca_motor_id,
        })
        assert relato.json() == {"aceito": False}

        async def runtime_apos_boot(alvo):
            assert alvo["tmux_session"] == agent["tmux_session"]
            if runtime.await_count > 2:
                campos = {"effort": {"level": nivel}} if nivel is not None else {}
                statusline("nova", int(time.time()), **campos)
            return claude_runtime.ClaudeRuntime("nova", "idle")

        runtime.side_effect = runtime_apos_boot
        return {"attempted": True, "confirmed": False}

    boot.side_effect = ligar
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    detalhe = terminou["passos"][-1]["detalhe"]
    assert terminou["modelo_confirmado"] == MODELO, detalhe
    assert "via statusline do Claude Code" in detalhe
    if nivel == "high":
        assert terminou["estado"] == "falhou"
        assert "high" in detalhe and "max" in detalhe
    else:
        assert terminou["estado"] == "ok"


async def test_boot_demora_alem_do_prazo_original_e_confirma_pela_statusline(cockpit, monkeypatch, statusline):
    client, _, _, _, boot = cockpit
    tempo_real = time.time
    tempo_de_boot = 0
    monkeypatch.setattr(time, "time", lambda: tempo_real() + tempo_de_boot)
    monkeypatch.setattr(agents, "_TROCA_STATUSLINE_INTERVALO_S", 0.01)
    runtime = claude_runtime.runtime_for_agent

    async def runtime_apos_boot(_):
        statusline("nova", int(time.time()), effort={"level": "max"})
        return claude_runtime.ClaudeRuntime("nova", "idle")

    async def ligar(*_, **__):
        nonlocal tempo_de_boot
        tempo_de_boot = 2 * agents._TROCA_CONFIRMACAO_S
        runtime.side_effect = runtime_apos_boot
        return {"attempted": True, "confirmed": False}

    boot.side_effect = ligar
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    detalhe = terminou["passos"][-1]["detalhe"]
    assert terminou["estado"] == "ok", detalhe
    assert terminou["modelo_confirmado"] == MODELO
    assert "via statusline do Claude Code" in detalhe


@pytest.mark.parametrize("motivo", ["velha", "outra sessão", "sessão anterior", "outro modelo"])
async def test_boot_ignora_statusline_sem_confirmacao_valida(cockpit, monkeypatch, statusline, motivo):
    client, db, _, _, boot = cockpit
    monkeypatch.setattr(agents, "_TROCA_CONFIRMACAO_S", 0.12)
    monkeypatch.setattr(agents, "_TROCA_STATUSLINE_INTERVALO_S", 0.01)
    runtime = claude_runtime.runtime_for_agent
    runtime.return_value = claude_runtime.ClaudeRuntime("anterior", "idle")

    async def ligar(*_, **__):
        troca = await db.troca_motor_atual("pavan")
        inicio = troca["criada_em"] // 1000
        sid = "anterior" if motivo == "sessão anterior" else "nova"
        runtime.return_value = claude_runtime.ClaudeRuntime(sid, "idle")
        if motivo == "outra sessão":
            statusline("outra", inicio)
            statusline(sid, inicio, session_id="outra")
        elif motivo == "outro modelo":
            statusline(sid, inicio, model={"id": "gpt-6.2-sol[1m]"})
        else:
            statusline(sid, inicio - 1 if motivo == "velha" else inicio)
        return {"attempted": True, "confirmed": False}

    boot.side_effect = ligar
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] == "falhou")
    assert terminou["modelo_confirmado"] is None
    assert "não confirmou o modelo" in terminou["passos"][-1]["detalhe"]


@pytest.mark.parametrize("status", ["nova", "velha no mesmo segundo", "boot de outra troca"])
async def test_boot_com_continue_pode_manter_o_id_da_conversa(cockpit, monkeypatch, statusline, status):
    client, db, _, _, boot = cockpit
    monkeypatch.setattr(agents, "_TROCA_CONFIRMACAO_S", 0.12)
    monkeypatch.setattr(agents, "_TROCA_STATUSLINE_INTERVALO_S", 0.01)
    runtime = claude_runtime.runtime_for_agent
    runtime.return_value = claude_runtime.ClaudeRuntime("retomada", "idle")

    async def ligar(*_, troca_motor_id, **__):
        troca = await db.troca_motor_atual("pavan")
        inicio = troca["criada_em"] // 1000 + 1
        runtime.return_value = claude_runtime.ClaudeRuntime(
            "retomada", "idle", iniciado_em_ms=inicio * 1000 + 100,
            troca_motor_id=troca_motor_id if status != "boot de outra troca" else "outra",
        )
        deslocamento = 50 if status == "velha no mesmo segundo" else 200
        statusline("retomada", inicio, escrita_em_ms=inicio * 1000 + deslocamento)
        return {"attempted": True, "confirmed": False}

    boot.side_effect = ligar
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    if status == "nova":
        assert terminou["estado"] == "ok"
        assert terminou["modelo_confirmado"] == MODELO
        assert "via statusline do Claude Code" in terminou["passos"][-1]["detalhe"]
    else:
        assert terminou["estado"] == "falhou"
        assert terminou["modelo_confirmado"] is None


async def test_familia_null_com_sessao_viva_aplica_sonnet_a_quente(cockpit, monkeypatch, statusline):
    client, db, _, desligar, boot = cockpit
    agent = await db.get_agent("pavan")
    assert agent["model_family"] is None and agent["motor_familia"] is None
    claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime("viva", "idle")
    statusline("viva", int(time.time()), model={"id": "claude-opus-5-6"})
    modelo = AsyncMock(return_value=agents.ModelChangeResponse(
        model="sonnet", tmux_delivered=True, state_persisted=True, confirmed=True, runtime_switch=True,
    ))
    monkeypatch.setattr(agents, "_change_agent_model", modelo)
    monkeypatch.setattr(agents, "patch_agent_effort", AsyncMock(return_value=agents.AgentPainelEffortPatchResponse(
        slug="pavan", effort="medium", source="teste", tmux_delivered=True, confirmed=True,
    )))

    payload = {"familia": "anthropic", "modelo": "sonnet", "esforco": "medium"}
    assert (await client.post(TROCA, json=payload)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    assert terminou["estado"] == "ok", terminou
    assert terminou["modelo_confirmado"] == "claude-sonnet-5-6"
    modelo.assert_awaited_once()
    desligar.assert_not_called()
    boot.assert_not_called()


@pytest.mark.parametrize(("mesmo_modelo", "confirmou_na_tela"), [(False, False), (False, True), (True, False)])
async def test_anthropic_aplica_a_quente_com_relato_e_sem_religar(
    cockpit, monkeypatch, mesmo_modelo, confirmou_na_tela,
):
    client, db, agent, desligar, boot = cockpit
    runtime = claude_runtime.ClaudeRuntime("conversa-viva", "idle")
    monkeypatch.setattr(claude_runtime, "runtime_for_agent", AsyncMock(return_value=runtime))
    monkeypatch.setattr(claude_runtime, "read_status", lambda _: None)
    payload = {"familia": "anthropic", "modelo": "sonnet", "esforco": "xhigh"}
    relato = {
        "session_id": runtime.session_id, "cwd": agent["workspace_path"], "source": "command",
        "hook_event_name": "PostModelSwitch", "to_model": "claude-sonnet-5-6",
        "tmux_session": agent["tmux_session"],
    }

    async def modelar(_slug, pedido, _request, *, modelo_resolvido):
        assert pedido.model == "sonnet"
        assert modelo_resolvido == "claude-sonnet-5-6"
        fora = await client.post(HOOK, json=relato | {"session_id": "outra", "tmux_session": None})
        dentro = await client.post(HOOK, json=relato)
        assert fora.json() == {"aceito": False}
        assert dentro.json() == {"aceito": True}
        return agents.ModelChangeResponse(
            model="sonnet", tmux_delivered=True, state_persisted=confirmou_na_tela, confirmed=confirmou_na_tela,
            runtime_switch=True,
        )

    modelo = AsyncMock(side_effect=modelar)
    esforco = AsyncMock(return_value=agents.AgentPainelEffortPatchResponse(
        slug="pavan", effort="xhigh", source="teste", tmux_delivered=True, confirmed=True,
    ))
    monkeypatch.setattr(agents, "_change_agent_model", modelo)
    monkeypatch.setattr(agents, "patch_agent_effort", esforco)
    if mesmo_modelo:
        assert (await client.post(HOOK, json=relato)).json() == {"aceito": False}

    assert (await client.post(TROCA, json=payload)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    assert terminou["estado"] == "ok", terminou
    assert terminou["modelo_confirmado"] == "claude-sonnet-5-6"
    assert "gancho do Claude Code" in terminou["passos"][-1]["detalhe"]
    assert terminou["tipo"] == "quente"
    assert "mantida" in terminou["passos"][3]["detalhe"]
    assert (await db.get_agent("pavan"))["motor_esforco"] == "xhigh"
    assert modelo.await_count == (0 if mesmo_modelo else 1)
    esforco.assert_awaited_once()
    desligar.assert_not_called()
    boot.assert_not_called()


@pytest.mark.parametrize(("fonte_modelo", "esforco_mudou"), [
    ("json", True),
    ("rodape", True),
    ("resposta", True),
    ("resposta", False),
    ("resposta_antiga", False),
])
async def test_anthropic_mesmo_opus_sem_relato(cockpit, monkeypatch, fonte_modelo, esforco_mudou):
    client, db, _, desligar, boot = cockpit
    runtime = claude_runtime.ClaudeRuntime("conversa-viva", "idle")
    monkeypatch.setattr(claude_runtime, "runtime_for_agent", AsyncMock(return_value=runtime))
    monkeypatch.setenv("COCKPIT_LANCADOR", "/opt/agente.sh")
    monkeypatch.setattr(agents, "_TROCA_LEITURAS", 1)
    monkeypatch.setattr(agents, "_TROCA_LEITURA_INTERVALO_S", 0)
    comandos = []

    async def enviar(_sessao, comando):
        comandos.append(comando)
        return agents.tmux_driver.DELIVERED

    async def ler_pane(_sessao):
        if fonte_modelo == "rodape":
            return "❯ \n  Opus 5.6 - 01:17 - [█░░░] 17%"
        if fonte_modelo == "resposta_antiga" or "/model opus" in comandos:
            return "❯ /model opus\n  ⎿  Set model to Opus 5.6 and saved as your default\n❯ "
        return "❯ "

    def ler_status(session_id):
        nivel = "high" if esforco_mudou and "/effort high" in comandos else "medium"
        status = {"session_id": session_id, "effort": {"level": nivel}}
        if fonte_modelo == "json":
            status["model"] = {"id": "claude-opus-5-6"}
        return status

    monkeypatch.setattr(agents.tmux_driver, "send_message", enviar)
    monkeypatch.setattr(agents.tmux_driver, "capture_pane_excerpt", ler_pane)
    monkeypatch.setattr(claude_runtime, "read_status", ler_status)
    assert await db.ultimo_relato_motor("pavan", runtime.session_id) is None

    escolha = {"familia": "anthropic", "modelo": "opus", "esforco": "high"}
    assert (await client.post(TROCA, json=escolha)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    detalhe = terminou["passos"][-1]["detalhe"]
    desligar.assert_not_called()
    boot.assert_not_called()
    assert terminou["estado"] == ("ok" if esforco_mudou else "falhou"), detalhe
    if fonte_modelo == "resposta_antiga":
        assert terminou["modelo_confirmado"] is None
        assert "não confirmou o modelo" in detalhe
        assert comandos == ["/model opus"]
        return
    assert terminou["modelo_confirmado"] == "claude-opus-5-6", detalhe
    assert "tela do Claude Code" in detalhe
    assert ("esforço confirmado" if esforco_mudou else "não confirmou o esforço") in detalhe
    assert comandos == (["/model opus", "/effort high"] if fonte_modelo == "resposta" else ["/effort high"])


@pytest.mark.parametrize("rodape", [
    "  Opus 5.6 - 01:17 - [█░░░] 17%",
    "  Opus 5.6 - médio - woodpro - 02:46:20 - [█░░░] 12%",
    "  Opus 5.6 (1M context) - muito alto - 00:03 - [█░░░] 12%",
])
def test_rodape_com_esforco_e_conta_confirma_o_modelo(rodape):
    assert agents.tmux_driver.parse_confirmed_model_from_pane(rodape) == "claude-opus-5-6"


def test_frase_com_nome_de_modelo_nao_vira_rodape():
    frase = "  Opus 5.6 - médio foi o que ele pediu às 02:46"
    assert agents.tmux_driver.parse_confirmed_model_from_pane(frase) is None


async def test_quente_confirma_pelo_json_da_statusline_sem_tela_nem_gancho(cockpit, monkeypatch, statusline):
    client, _, _, desligar, boot = cockpit
    claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime("viva", "idle")
    statusline("viva", int(time.time()), model={"id": "claude-opus-5-6"})

    async def modelar(*_args, **_kwargs):
        statusline("viva", int(time.time()), model={"id": "claude-sonnet-5-6"})
        return agents.ModelChangeResponse(
            model="sonnet", tmux_delivered=True, state_persisted=False, confirmed=False, runtime_switch=True,
        )

    monkeypatch.setattr(agents, "_change_agent_model", modelar)
    monkeypatch.setattr(agents, "patch_agent_effort", AsyncMock(return_value=agents.AgentPainelEffortPatchResponse(
        slug="pavan", effort="medium", source="teste", tmux_delivered=True, confirmed=True,
    )))
    payload = {"familia": "anthropic", "modelo": "sonnet", "esforco": "medium"}
    assert (await client.post(TROCA, json=payload)).status_code == 202
    terminou = await esperar(client, lambda op: op["estado"] != "andando")
    assert terminou["estado"] == "ok", terminou
    assert terminou["modelo_confirmado"] == "claude-sonnet-5-6"
    assert "statusline do Claude Code" in terminou["passos"][-1]["detalhe"]
    desligar.assert_not_called()
    boot.assert_not_called()


@pytest.mark.parametrize("pergunta_aberta", [False, True])
async def test_model_confirma_pelo_json_dentro_do_laco_sem_rodape(
    cockpit, monkeypatch, statusline, pergunta_aberta,
):
    client, *_ = cockpit
    claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime("viva", "idle")
    statusline("viva", int(time.time()), model={"id": "claude-opus-5-6"})
    modal = (Path(__file__).parent / "fixtures" / "pergunta_motor" / "modelo-ocioso.txt").read_text()
    telas = ["❯ "]

    async def enviar(_sessao, _comando):
        statusline("viva", int(time.time()), model={"id": "claude-sonnet-5-6"})
        # A pergunta na tela é de outro destino: o JSON não pode passar por cima dela.
        telas[0] = modal if pergunta_aberta else "❯ "
        return agents.tmux_driver.DELIVERED

    monkeypatch.setattr(agents.tmux_driver, "send_message", enviar)
    monkeypatch.setattr(agents.tmux_driver, "capture_pane_excerpt", AsyncMock(
        side_effect=lambda _: telas[0],
    ))
    monkeypatch.setattr(agents, "_TROCA_LEITURA_INTERVALO_S", 0)

    corpo = (await client.post("/api/agents/pavan/model", json={"model": "sonnet"})).json()

    assert corpo["confirmed"] is not pergunta_aberta, corpo


@pytest.mark.parametrize("com_historico_anthropic", [False, True])
async def test_painel_devolve_ultimo_modelo_por_familia(cockpit, monkeypatch, com_historico_anthropic):
    client, db, _, _, _ = cockpit
    monkeypatch.setattr(
        agents.tmux_driver, "list_session_inventory",
        AsyncMock(return_value=agents.tmux_driver.TmuxSessionInventory(set(), set())),
    )
    trocas = [("codex-proxy", MODELO, "gpt-6-astra")]
    if com_historico_anthropic:
        trocas.append(("anthropic", "sonnet", "claude-sonnet-5-6"))
    trocas.extend([
        ("codex-proxy", "gpt-6-luna[1m]", "gpt-6-luna"),
        ("anthropic", "haiku", None),
        ("codex-proxy", MODELO, None),
    ])
    for familia, modelo, confirmado in trocas:
        op = await db.criar_troca_motor("pavan", familia, modelo, "high", False)
        await db.passo_troca_motor(
            op["id"], "gravada", "ok", "Escolha gravada.",
            aguardar=("boot", time.time() + 60, None),
        )
        if confirmado is not None:
            assert await db.registrar_relato_motor("pavan", None, confirmado, "boot") == op["id"]
        await db.passo_troca_motor(
            op["id"], "confirmada", "ok" if confirmado else "falhou", "Fim da troca.",
        )

    resposta = await client.get("/api/agents/pavan/painel")
    assert resposta.status_code == 200
    motor = resposta.json()["motor"]
    assert motor["familia"] == "codex-proxy"
    assert motor["ultimo_por_familia"] == {
        "codex-proxy": "gpt-6-luna",
        "anthropic": "claude-sonnet-5-6" if com_historico_anthropic else "claude-opus-5-6",
    }


@pytest.mark.parametrize(("origem", "modelo"), [
    ("composer", "sonnet"),
    ("terminal", "claude-haiku-5-5"),
])
async def test_saida_da_familia_lembra_troca_fora_da_gaveta(cockpit, monkeypatch, statusline, origem, modelo):
    client, db, agent, _, boot = cockpit
    anterior = await db.criar_troca_motor("pavan", "anthropic", "opus", "high", False)
    await db.passo_troca_motor(
        anterior["id"], "gravada", "ok", "Escolha gravada.",
        aguardar=("boot", time.time() + 60, None),
    )
    await db.registrar_relato_motor("pavan", None, "claude-opus-5-6", "boot")
    await db.passo_troca_motor(anterior["id"], "confirmada", "ok", "Troca confirmada.")

    if origem == "composer":
        monkeypatch.setattr(agents.tmux_driver, "capture_pane_excerpt", AsyncMock(
            return_value="Sonnet 5.6 - 00:01 - [...] 1%",
        ))
        resposta = await client.post("/api/agents/pavan/model", json={"model": modelo})
        assert resposta.json()["state_persisted"] is True
    else:
        sessao = "sessao-de-saida"
        claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime(sessao, "idle")
        statusline(sessao, int(time.time()), model={"id": modelo})
        assert (await db.get_agent("pavan"))["state_model"] == "opus"

    async def ligar(session, *, model, troca_motor_id):
        reportado = "claude-fable-5-2" if model else "gpt-6-astra"
        statusline("nova", int(time.time()), model={"id": reportado})
        claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime("nova", "idle")
        resposta = await client.post(HOOK, json={
            "session_id": "nova", "cwd": agent["workspace_path"], "source": "resume",
            "model": reportado,
            "tmux_session": session, "operacao_id": troca_motor_id,
        })
        assert resposta.json() == {"aceito": True}
        return {"attempted": True}

    boot.side_effect = ligar
    assert (await client.post(TROCA, json=ESCOLHA)).status_code == 202
    assert (await esperar(client, lambda op: op["estado"] != "andando"))["estado"] == "ok"
    assert (await db.ultimos_modelos_por_familia("pavan"))["anthropic"] == modelo

    volta = {"familia": "anthropic", "modelo": "fable", "esforco": "high"}
    assert (await client.post(TROCA, json=volta)).status_code == 202
    assert (await esperar(client, lambda op: op["estado"] != "andando"))["estado"] == "ok"
    assert await db.ultimos_modelos_por_familia("pavan") == {
        "anthropic": "claude-fable-5-2", "codex-proxy": "gpt-6-astra",
    }


@pytest.mark.parametrize(("default", "esperado"), [
    ("gpt-6-astra[1m]", {}),
    ("claude-opus-4-6", {}),
    ("opus[1m]", {"anthropic": "opus[1m]"}),
])
async def test_painel_so_lembra_default_do_catalogo_anthropic(cockpit, monkeypatch, default, esperado):
    client, db, agent, _, _ = cockpit
    await db.sync_agents_from_yaml([agent | {"model_default": default}])
    monkeypatch.setattr(agents.tmux_driver, "list_session_inventory", AsyncMock(
        return_value=agents.tmux_driver.TmuxSessionInventory(set(), set()),
    ))

    resposta = await client.get("/api/agents/pavan/painel")
    assert resposta.status_code == 200
    assert resposta.json()["motor"]["ultimo_por_familia"] == esperado


@pytest.mark.parametrize(("familia", "modelo", "novo_esforco", "confirmado"), [
    ("anthropic", "sonnet", "xhigh", True),
    ("opencode", "deepseek-v4.1-flash[1m]", "max", False),
])
async def test_patch_effort_atualiza_esforco_do_proximo_boot(
    cockpit, monkeypatch, familia, modelo, novo_esforco, confirmado,
):
    client, db, _, _, _ = cockpit
    op = await db.criar_troca_motor("pavan", familia, modelo, "high", False)
    await db.passo_troca_motor(op["id"], "gravada", "ok", "Escolha gravada.")
    await db.passo_troca_motor(op["id"], "confirmada", "ok", "Troca confirmada.")
    card_url = "/api/agents/pavan"
    assert (await client.get(card_url)).json()["motor_esforco"] == "high"

    antes = agents._CCStatus("sessao-viva", None, {"effort": {"level": "high"}})
    depois = agents._CCStatus("sessao-viva", None, {"effort": {"level": novo_esforco}})
    monkeypatch.setattr(agents, "_load_cc_status", AsyncMock(side_effect=[
        antes, depois if confirmado else antes,
    ]))
    monkeypatch.setattr(agents, "_TROCA_LEITURAS", 1)
    monkeypatch.setattr(agents, "_TROCA_LEITURA_INTERVALO_S", 0)
    monkeypatch.setattr(agents.tmux_driver, "capture_pane_excerpt", AsyncMock(return_value=None))
    envio = AsyncMock(return_value=agents.tmux_driver.DELIVERED)
    monkeypatch.setattr(agents.tmux_driver, "send_message", envio)

    resposta = await client.patch(f"{card_url}/effort", json={"effort": novo_esforco})
    assert resposta.status_code == 200
    assert resposta.json()["confirmed"] is confirmado
    envio.assert_awaited_once_with("pane-pavan", f"/effort {novo_esforco}")
    # O subir-frota.sh lê o esforço deste endpoint a cada Ligar.
    card = (await client.get(card_url)).json()
    assert card["motor_esforco"] == novo_esforco
    assert card["codex_reasoning_effort"] is None


async def test_hook_e_apenas_local(cockpit):
    client, _, _, _, _ = cockpit
    corpo = {"session_id": "x", "cwd": "/tmp", "model": MODELO}
    for header in ("x-forwarded-for", "forwarded", "origin", "tailscale-user-login"):
        resposta = await client.post(HOOK, json=corpo, headers={header: "test"})
        assert resposta.status_code == 403


async def test_migracao_e_recuperacao_abrem_o_banco_sem_reexecutar(tmp_path):
    path = str(tmp_path / "antigo.db")
    antigo = GrupoBorgesDB(path)
    await antigo.startup()
    await antigo.sync_agents_from_yaml([{
        "slug": "pavan", "name": "José Pavan", "tmux_session": "pavan",
        "workspace_path": str(tmp_path), "model_default": "opus",
    }])
    with antigo._connect() as conn, conn:
        conn.execute("ALTER TABLE agent_state DROP COLUMN motor_esforco")
        conn.execute("DROP TABLE troca_motor")
        conn.execute("DROP TABLE agent_motor_relato")

    novo = GrupoBorgesDB(path)
    await novo.startup()
    assert (await novo.get_agent("pavan"))["motor_esforco"] is None
    op = await novo.criar_troca_motor("pavan", "codex-proxy", MODELO, "max", False)
    await novo.passo_troca_motor(op["id"], "turno_livre", "andando", "Verificando turno.")
    await novo.encerrar_trocas_motor_interrompidas()
    atual = await novo.troca_motor_atual("pavan")
    assert atual["estado"] == "falhou"
    assert "interrompida" in atual["passos"][1]["detalhe"]
    assert await novo.criar_troca_motor("pavan", "codex-proxy", MODELO, "max", False)
