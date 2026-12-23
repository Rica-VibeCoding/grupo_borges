"""Recarga de MCPs em segundo plano: uma por agente, guardas e confirmação por log."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from routers import agents as agents_router
from routers import conversas as conversas_router
from services import claude_runtime, mcp_recarga, operacao_conversa, tmux_driver
from tests.test_agent_mcp import _build_request, _recargas_limpas, _run, _write_json  # noqa: F401


def _linha(pasta, texto, *, sessao="viva", quando=None, chave="debug"):
    pasta.mkdir(parents=True, exist_ok=True)
    carimbo = datetime.fromtimestamp(quando or mcp_recarga.time.time(), timezone.utc)
    with (pasta / "a.jsonl").open("a", encoding="utf-8") as arquivo:
        arquivo.write(json.dumps({
            chave: texto, "sessionId": sessao,
            "timestamp": carimbo.isoformat().replace("+00:00", "Z"),
        }) + "\n")


def test_o_log_so_vale_da_sessao_viva_e_o_ultimo_evento_decide(tmp_path):
    pasta = tmp_path / "mcp-logs-x"
    envio = mcp_recarga.time.time()
    le = lambda: mcp_recarga.estado_no_log(pasta, "viva", envio)  # noqa: E731
    _linha(pasta, "Successfully connected (transport: stdio) in 5ms", sessao="outra")
    _linha(pasta, "Tool 'x' completed successfully")
    _linha(pasta, {"objeto": "no lugar do texto"}, chave="error")
    with (pasta / "a.jsonl").open("a") as arquivo:
        arquivo.write('linha quebrada onnect{\n["onnect"]\n')
    assert le() is None
    _linha(pasta, "Successfully connected (transport: stdio) in 5ms", quando=envio - 3000)
    assert le() == "ligado"
    _linha(pasta, "STDIO connection dropped after 9s uptime", quando=envio - 2000)
    assert le() == "sem_confirmacao"
    _linha(pasta, "Connection failed (invalid): token=segredo", chave="error", quando=envio + 1)
    assert le() == "falhou"
    # Encerrar o processo que já tinha falhado não apaga a falha.
    _linha(pasta, "Sending SIGINT to MCP server process", quando=envio + 1.5)
    assert le() == "falhou"
    _linha(pasta, "Successfully connected (transport: stdio) in 9ms", quando=envio + 2)
    assert le() == "voltou"
    assert mcp_recarga.estado_no_log(tmp_path / "nao-existe", "viva", envio) is None


def test_processo_vivo_e_achado_pelo_carimbo_do_log_mesmo_depois_do_clear(tmp_path):
    cwd = mcp_recarga.Path("/home/x/agente")
    inicio = mcp_recarga.time.time() - 3600
    nome = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H-%M-%S-000Z.jsonl")  # noqa: E731
    pasta = mcp_recarga.pasta_do_servidor(cwd, {"kind": "user_scope", "nome": "x"})
    pasta.mkdir(parents=True)
    for quando in (inicio - 900, inicio + 3, inicio + 900):
        (pasta / nome(quando)).touch()
    vivo = mcp_recarga.arquivo_do_processo(cwd, int(inicio * 1000))
    assert vivo == nome(inicio + 3)
    (pasta / vivo).write_text(json.dumps({
        "debug": "Successfully connected (transport: stdio) in 1ms", "sessionId": "antes-do-clear",
        "timestamp": datetime.fromtimestamp(inicio + 4, timezone.utc).isoformat(),
    }) + "\n")
    assert mcp_recarga.estado_no_log(pasta, "depois-do-clear", inicio + 3600, vivo) == "ligado"
    assert mcp_recarga.arquivo_do_processo(cwd, None) is None


def test_nome_da_pasta_segue_o_claude_code(tmp_path):
    cwd = mcp_recarga.Path("/home/x/ze_claude/daniel")
    plugin = {"kind": "plugin", "id": "telegram@claude-plugins-official", "nome": "telegram"}
    pasta = mcp_recarga.pasta_do_servidor(cwd, plugin)
    assert pasta.parent.name == "-home-x-ze-claude-daniel"
    assert pasta.name == "mcp-logs-plugin-telegram-telegram"
    local = {"kind": "user_scope", "id": "context7_global", "nome": "context7_global"}
    assert mcp_recarga.pasta_do_servidor(cwd, local).name == "mcp-logs-context7-global"


def _sessao_real(tmp_path, monkeypatch, *, antes=(), na_recarga=(), no_reconnect=(), resultado):
    """Recarga numa tela e num log falsos. Cada evento é `(servidor, linha)`."""
    request, claude_home, _, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(workspace / ".mcp.json", {"mcpServers": {n: {"command": "x"} for n in ("bom", "ruim", "mudo")}})
    _write_json(workspace / ".claude" / "settings.json", {"enableAllProjectMcpServers": True})
    plugin = tmp_path / "plugin"
    _write_json(plugin / ".mcp.json", {"mcpServers": {"a": {"command": "x"}, "b": {"command": "x"}}})
    _write_json(claude_home / "plugins" / "installed_plugins.json",
                {"plugins": [{"id": "duplo@loja", "name": "duplo", "installPath": str(plugin)}]})

    def grava(eventos, **kwargs):
        for nome, texto in eventos:
            kind = "plugin" if nome in ("a", "b") else "mcp_json"
            servidor = {"kind": kind, "id": "duplo@loja", "nome": nome}
            _linha(mcp_recarga.pasta_do_servidor(workspace, servidor), texto, **kwargs)

    grava(antes, quando=mcp_recarga.time.time() - 600)

    async def sessao(_agent):
        return claude_runtime.ClaudeRuntime("viva", "idle")

    monkeypatch.setattr(claude_runtime, "runtime_for_agent", sessao)
    tela = ["❯ "]

    async def enviar(_sessao, texto):
        tela.append(f"❯ {texto}")
        if texto.startswith("/reload"):
            grava(na_recarga)
            tela.append("  ⎿  Reloaded: 8 plugins")
        else:
            grava(no_reconnect)
            if resultado:
                tela.append(f"  ⎿  {resultado}")
        return tmux_driver.DELIVERED

    async def tudo():
        await agents_router.reload_agent_mcp("daniel", request)
        await asyncio.gather(*agents_router._recargas_mcp)
        return await agents_router.get_agent_mcp_reload("daniel", request)

    with (
        patch.object(tmux_driver, "capture_pane_excerpt", side_effect=lambda *_, **__: "\n".join(tela)),
        patch.object(tmux_driver, "send_message", side_effect=enviar),
        patch("routers.agents.asyncio.sleep"),
    ):
        fim = _run(tudo())
    assert "segredo" not in fim.model_dump_json()
    return fim, {s.nome: s.estado for s in fim.servidores}


OK = "Successfully connected (transport: stdio) in 1ms"
FALHA = "Connection failed (401): Bearer segredo"


def test_saudavel_sem_linha_nova_sai_como_conectado(tmp_path, monkeypatch):
    """Medido no 2.1.357: o reconnect só tenta quem está fora."""
    fim, estados = _sessao_real(
        tmp_path, monkeypatch, antes=[("bom", OK), ("a", OK), ("b", OK)],
        na_recarga=[("ruim", FALHA)], no_reconnect=[("ruim", FALHA)],
        resultado="Reconnected 0 of 1 MCP server (1 still not connected · run /mcp to check)",
    )
    assert estados == {"bom": "ligado", "a": "ligado", "ruim": "falhou", "mudo": "sem_confirmacao"}
    assert fim.fase == "concluida" and "falha" in fim.detail


def test_sucesso_da_recarga_nao_vale_por_cima_da_falha_no_reconnect(tmp_path, monkeypatch):
    fim, estados = _sessao_real(
        tmp_path, monkeypatch, na_recarga=[("bom", OK), ("ruim", OK)],
        no_reconnect=[("ruim", FALHA)], resultado="qualquer frase",
    )
    assert estados["ruim"] == "falhou" and estados["bom"] == "ligado"
    assert "falha" in fim.detail


def test_reconnect_que_conta_mais_gente_fora_do_que_os_logs_avisa(tmp_path, monkeypatch):
    fim, estados = _sessao_real(
        tmp_path, monkeypatch, antes=[("bom", OK)],
        resultado="Reconnected 0 of 2 MCP servers (2 still not connected)",
    )
    assert "2 servidor(es) fora" in fim.detail
    assert estados["mudo"] == "sem_confirmacao"


def test_plugin_com_dois_servidores_mostra_o_pior(tmp_path, monkeypatch):
    _, estados = _sessao_real(
        tmp_path, monkeypatch, na_recarga=[("a", OK), ("b", FALHA)], resultado="Reconnected",
    )
    assert estados["a"] == "falhou"  # a linha do plugin leva o nome do primeiro


def test_sem_resultado_na_tela_o_teto_encerra_e_o_resumo_nao_canta_vitoria(tmp_path, monkeypatch):
    fim, _ = _sessao_real(tmp_path, monkeypatch, antes=[("bom", OK)], resultado=None)
    assert fim.fase == "concluida" and "não respondeu" in fim.detail


def test_segunda_recarga_devolve_a_que_esta_em_curso_e_segura_as_outras_portas(tmp_path, monkeypatch):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)

    async def tudo():
        solta = asyncio.Event()

        async def enviar(_sessao, _texto):
            await solta.wait()
            return tmux_driver.DELIVERED

        with patch.object(tmux_driver, "send_message", side_effect=enviar) as envio:
            primeira = await agents_router.reload_agent_mcp("daniel", request)
            segunda = await agents_router.reload_agent_mcp("daniel", request)
            assert "daniel" in operacao_conversa.recarregando_mcp
            for porta in (
                conversas_router.post_nova(request, "daniel"),
                agents_router.post_agent_relaunch(
                    "daniel", agents_router.RelaunchRequest(confirm=True), request),
            ):
                with pytest.raises(agents_router.HTTPException) as erro:
                    await porta
                assert erro.value.detail == operacao_conversa.AVISO_RECARGA_MCP
            solta.set()
            await asyncio.gather(*agents_router._recargas_mcp)
        assert segunda.id == primeira.id and segunda.ja_em_curso and not primeira.ja_em_curso
        assert envio.await_count == 2
        assert "daniel" not in operacao_conversa.recarregando_mcp

    monkeypatch.setattr(conversas_router, "_eh_cc", lambda _: True)

    async def vivas():
        return {"daniel"}

    with (
        patch.object(tmux_driver, "capture_pane_excerpt", return_value="❯ "),
        patch.object(tmux_driver, "list_session_names", side_effect=vivas),
        patch.object(agents_router, "_relanca_com_resume", return_value=True),
        patch("routers.agents.asyncio.sleep"),
    ):
        _run(tudo())


@pytest.mark.parametrize("trava", ["nova", "relaunch", "troca"])
def test_recarga_nao_entra_por_cima_de_outra_operacao(tmp_path, monkeypatch, trava):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    if trava == "nova":
        operacao_conversa.comecar("daniel")
    elif trava == "relaunch":
        operacao_conversa.relancando.add("daniel")
    else:
        request.app.state.db.troca = {"estado": "andando"}
    try:
        with (
            patch.object(tmux_driver, "capture_pane_excerpt", return_value="❯ "),
            patch.object(tmux_driver, "send_message") as envio,
            pytest.raises(agents_router.HTTPException) as erro,
        ):
            _run(agents_router.reload_agent_mcp("daniel", request))
    finally:
        operacao_conversa.relancando.discard("daniel")
        operacao_conversa.esquecer("daniel")
    assert erro.value.status_code == 409
    envio.assert_not_called()
    assert "daniel" not in operacao_conversa.recarregando_mcp
    assert mcp_recarga.em_curso("daniel") is None


ROTAS_QUE_ESCREVEM = [
    ("post", "clear"), ("post", "model"), ("patch", "effort"), ("patch", "motor-familia"),
    ("post", "aplicar-motor"), ("post", "quotas/refresh"), ("post", "desligar"), ("post", "ligar"),
    ("post", "confirmacao-motor"), ("post", "destrava"), ("post", "voice"), ("post", "image"),
    ("post", "file"),
]


def _cliente(request):
    app = FastAPI()
    app.state.db = request.app.state.db
    app.state.agents_config = request.app.state.agents_config
    app.include_router(agents_router.router, prefix="/api/agents")
    return TestClient(app)


@pytest.mark.parametrize("metodo,rota", ROTAS_QUE_ESCREVEM)
def test_durante_a_recarga_nada_escreve_na_sessao_nem_a_derruba(tmp_path, monkeypatch, metodo, rota):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    operacao_conversa.recarregando_mcp.add("daniel")
    with (
        patch.object(tmux_driver, "send_message") as envio,
        patch.object(tmux_driver, "shutdown_agent") as desliga,
        patch.object(tmux_driver, "boot_agent") as liga,
        _cliente(request) as client,
    ):
        resposta = getattr(client, metodo)(f"/api/agents/daniel/{rota}")
    assert (resposta.status_code, resposta.json()["detail"]) == (409, operacao_conversa.AVISO_RECARGA_MCP)
    for chamada in (envio, desliga, liga):
        chamada.assert_not_called()


def test_mensagem_durante_a_recarga_volta_como_recusa_que_se_reenvia(tmp_path, monkeypatch):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)

    async def ultimo():
        return 7

    request.app.state.db.max_event_id = ultimo
    operacao_conversa.recarregando_mcp.add("daniel")
    with patch.object(tmux_driver, "send_message") as envio, pytest.raises(agents_router.HTTPException) as erro:
        _run(agents_router._entregar_input("daniel", agents_router.InputRequest(text="oi", idempotency_key="k1"), request))
    assert erro.value.detail["reason"] == "recarga_mcp_em_curso"
    assert erro.value.detail["safe_to_resend"] is True
    envio.assert_not_called()


def test_interromper_continua_livre_durante_a_recarga():
    rota = next(r for r in agents_router.router.routes if r.path.endswith("/interromper"))
    assert not rota.dependencies


def test_troca_esperando_o_banco_ja_segura_a_recarga(tmp_path, monkeypatch):
    """A leitura da recarga não espera o INSERT da troca: a reserva é em memória."""
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    monkeypatch.setattr(agents_router.motor_catalog, "escolher", lambda *_: SimpleNamespace(modelo="opus"))

    async def tudo():
        grava = asyncio.Event()

        async def lento(*_):
            await grava.wait()
            return None

        request.app.state.db.criar_troca_motor = lento
        pedido = agents_router.TrocaDeMotorRequest(familia="anthropic", modelo="opus", esforco="medium")
        troca = asyncio.create_task(agents_router.post_troca_de_motor("daniel", pedido, request))
        while "daniel" not in operacao_conversa.trocando_motor:
            await asyncio.sleep(0)
        with patch.object(tmux_driver, "send_message") as envio, pytest.raises(agents_router.HTTPException) as erro:
            await agents_router.reload_agent_mcp("daniel", request)
        assert erro.value.detail == "troca_de_motor_em_curso"
        envio.assert_not_called()
        grava.set()
        with pytest.raises(agents_router.HTTPException):
            await troca
        assert not operacao_conversa.trocando_motor

    with patch.object(tmux_driver, "capture_pane_excerpt", return_value="❯ "):
        _run(tudo())
