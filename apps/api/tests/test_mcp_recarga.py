"""Recarga de MCPs em segundo plano: uma por agente, guardas e confirmação por log."""
from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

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


def test_o_log_so_vale_da_sessao_viva_e_depois_do_envio(tmp_path):
    pasta = tmp_path / "mcp-logs-x"
    envio = mcp_recarga.time.time()
    _linha(pasta, "Successfully connected (transport: stdio) in 5ms", quando=envio - 30)
    _linha(pasta, "Successfully connected (transport: stdio) in 5ms", sessao="outra")
    _linha(pasta, "Tool 'x' completed successfully")
    _linha(pasta, {"objeto": "no lugar do texto"}, chave="error")
    with (pasta / "a.jsonl").open("a") as arquivo:
        arquivo.write("linha quebrada{\n[]\n")
    assert mcp_recarga.estado_no_log(pasta, "viva", envio) is None
    _linha(pasta, "Connection failed (invalid): token=segredo", chave="error", quando=envio + 1)
    assert mcp_recarga.estado_no_log(pasta, "viva", envio) == "falhou"
    _linha(pasta, "Successfully connected (transport: stdio) in 9ms", quando=envio + 2)
    assert mcp_recarga.estado_no_log(pasta, "viva", envio) == "voltou"
    assert mcp_recarga.estado_no_log(tmp_path / "nao-existe", "viva", envio) is None


def test_nome_da_pasta_segue_o_claude_code(tmp_path):
    cwd = mcp_recarga.Path("/home/x/ze_claude/daniel")
    plugin = {"kind": "plugin", "id": "telegram@claude-plugins-official", "nome": "telegram"}
    pasta = mcp_recarga.pasta_do_servidor(cwd, plugin)
    assert pasta.parent.name == "-home-x-ze-claude-daniel"
    assert pasta.name == "mcp-logs-plugin-telegram-telegram"
    local = {"kind": "user_scope", "id": "context7_global", "nome": "context7_global"}
    assert mcp_recarga.pasta_do_servidor(cwd, local).name == "mcp-logs-context7-global"


def test_cada_servidor_sai_voltou_falhou_ou_sem_confirmacao_sem_texto_cru(tmp_path, monkeypatch):
    request, _, _, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(workspace / ".mcp.json", {"mcpServers": {
        n: {"command": "x"} for n in ("bom", "ruim", "mudo")
    }})
    _write_json(workspace / ".claude" / "settings.json", {"enableAllProjectMcpServers": True})

    async def sessao(_agent):
        return claude_runtime.ClaudeRuntime("viva", "idle")

    monkeypatch.setattr(claude_runtime, "runtime_for_agent", sessao)

    async def enviar(_sessao, texto):
        if texto.startswith("/mcp"):
            for nome, linha in (("bom", "Successfully connected (transport: stdio) in 1ms"),
                                ("ruim", "Connection failed (401): Bearer segredo")):
                pasta = mcp_recarga.pasta_do_servidor(workspace, {"kind": "mcp_json", "nome": nome})
                _linha(pasta, linha)
        return tmux_driver.DELIVERED

    async def tudo():
        await agents_router.reload_agent_mcp("daniel", request)
        await asyncio.gather(*agents_router._recargas_mcp)
        return await agents_router.get_agent_mcp_reload("daniel", request)

    with (
        patch.object(tmux_driver, "capture_pane_excerpt", return_value="❯ "),
        patch.object(tmux_driver, "send_message", side_effect=enviar),
        patch("routers.agents.asyncio.sleep"),
    ):
        fim = _run(tudo())

    assert {s.nome: s.estado for s in fim.servidores} == {
        "bom": "voltou", "ruim": "falhou", "mudo": "sem_confirmacao",
    }
    assert fim.fase == "concluida" and "falha" in fim.detail
    assert "segredo" not in fim.model_dump_json()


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
