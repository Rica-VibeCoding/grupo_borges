"""JP-25 — endpoints MCP por agente."""
from __future__ import annotations

import json
import sys
import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from routers import agents as agents_router
from services import claude_runtime, mcp_recarga, operacao_conversa
from services import tmux_driver
from services import agent_mcp_config


DANIEL = {
    "slug": "daniel",
    "name": "Daniel Singh",
    "role": "reviewer",
    "emoji": "DS",
    "tmux_session": "daniel",
    "workspace_path": "",
    "cli_default": "claude_code",
    "model_default": "opus",
    "capabilities": [],
    "can_review": [],
}


@pytest.fixture(autouse=True)
def _recargas_limpas(monkeypatch, tmp_path):
    mcp_recarga.esquecer_tudo()
    operacao_conversa.recarregando_mcp.clear()
    monkeypatch.setattr(mcp_recarga, "PASTA_DE_CACHE", tmp_path / "cache")

    async def sem_sessao(_agent):
        return None

    monkeypatch.setattr(claude_runtime, "runtime_for_agent", sem_sessao)


class FakeDB:
    def __init__(self, agent: dict) -> None:
        self.agent = agent
        self.troca: dict | None = None

    async def troca_motor_atual(self, slug: str) -> dict | None:
        return self.troca

    async def get_agent(self, slug: str) -> dict | None:
        if slug == self.agent["slug"]:
            return self.agent
        return None


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")


def _run(coro):
    return asyncio.run(coro)


def _recarrega(request):
    """POST da recarga e a condução em segundo plano até o fim."""
    async def tudo():
        aceita = await agents_router.reload_agent_mcp("daniel", request)
        await asyncio.gather(*agents_router._recargas_mcp)
        return aceita, await agents_router.get_agent_mcp_reload("daniel", request)

    return _run(tudo())


def _build_request(tmp_path: Path, monkeypatch) -> tuple[SimpleNamespace, Path, Path, Path]:
    claude_home = tmp_path / "home" / ".claude"
    claude_json = tmp_path / "home" / ".claude.json"
    workspace = tmp_path / "workspace"
    workspace.mkdir(parents=True)

    monkeypatch.setattr(agents_router, "_CLAUDE_HOME", claude_home)
    monkeypatch.setattr(agents_router, "_CLAUDE_JSON", claude_json)
    monkeypatch.setattr(agent_mcp_config, "live_command", lambda _: None)
    monkeypatch.setenv("COCKPIT_MAQUINA_AGENTES", str(tmp_path / "agentes.json"))

    agent = {**DANIEL, "workspace_path": str(workspace)}

    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(
                db=FakeDB(agent),
                agents_config={"agents": [agent]},
            )
        )
    )
    return request, claude_home, claude_json, workspace


def _servers_by_key(body: dict) -> dict[tuple[str, str], dict]:
    return {(server["kind"], server["id"]): server for server in body["servers"]}


def test_get_mcp_lists_plugin_and_project_servers_redacted(tmp_path: Path, monkeypatch) -> None:
    request, claude_home, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    plugin_dir = tmp_path / "plugin"
    _write_json(
        plugin_dir / ".mcp.json",
        {
            "mcpServers": {
                "telegram": {
                    "transport": "stdio",
                    "command": "node",
                    "args": ["server.js", "--access-token", "plugin-secret"],
                    "description": "Telegram channel",
                    "env": {"API_TOKEN": "env-secret"},
                }
            }
        },
    )
    _write_json(
        claude_home / "settings.json",
        {"enabledPlugins": {"telegram@claude-plugins-official": True}},
    )
    _write_json(
        claude_home / "plugins" / "installed_plugins.json",
        {
            "plugins": [
                {
                    "id": "telegram@claude-plugins-official",
                    "name": "telegram",
                    "installPath": str(plugin_dir),
                }
            ]
        },
    )
    _write_json(
        workspace / ".mcp.json",
        {
            "supabase-ze": {
                "command": "npx",
                "args": ["-y", "@supabase/mcp-server@latest", "--password=db-password"],
                "headers": {"Authorization": "Bearer live-token"},
            }
        },
    )
    _write_json(
        claude_json,
        {
            "projects": {
                str(workspace): {
                    "enabledMcpjsonServers": ["supabase-ze"],
                    "disabledMcpjsonServers": [],
                }
            }
        },
    )

    body = _run(agents_router.list_agent_mcp("daniel", request))
    assert body["servers"] == [
        {
            "kind": "plugin",
            "id": "telegram@claude-plugins-official",
            "name": "telegram",
            "enabled": True,
            "transport": "stdio",
            "description": "Telegram channel",
            "toggleable": "enable_only",
            "command_redacted": "node server.js --access-token <redacted>",
            "provides": ["mcp"],
            "origin": str(claude_home / "settings.json"),
        },
        {
            "kind": "mcp_json",
            "id": "supabase-ze",
            "name": "supabase-ze",
            "enabled": True,
            "transport": "stdio",
            "command_redacted": "npx -y @supabase/mcp-server@latest --password=<redacted>",
            "provides": ["mcp"],
            "origin": str(workspace / ".mcp.json"),
        },
    ]
    serialized = json.dumps(body)
    assert "plugin-secret" not in serialized
    assert "env-secret" not in serialized
    assert "db-password" not in serialized
    assert "live-token" not in serialized


def test_get_mcp_includes_claude_ai_remote_from_ever_connected(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(
        claude_json,
        {
            "claudeAiMcpEverConnected": ["claude.ai Supabase", "claude.ai Gmail"],
            "projects": {str(workspace): {"disabledMcpServers": []}},
        },
    )

    servers = _servers_by_key(_run(agents_router.list_agent_mcp("daniel", request)))
    assert servers[("remote", "claude.ai Supabase")] == {
        "kind": "remote",
        "id": "claude.ai Supabase",
        "name": "claude.ai Supabase",
        "enabled": True,
        "transport": "remote",
    }
    assert servers[("remote", "claude.ai Gmail")]["enabled"] is True


def test_get_mcp_marks_workspace_disabled_mcp_as_disabled(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(
        claude_json,
        {
            "claudeAiMcpEverConnected": ["claude.ai Supabase"],
            "projects": {
                str(workspace): {
                    "disabledMcpServers": ["claude.ai Supabase", "context7_global"],
                }
            },
        },
    )

    servers = _servers_by_key(_run(agents_router.list_agent_mcp("daniel", request)))
    assert servers[("remote", "claude.ai Supabase")]["enabled"] is False
    assert servers[("user_scope", "context7_global")] == {
        "kind": "user_scope",
        "id": "context7_global",
        "name": "context7_global",
        "enabled": False,
        "transport": "unknown",
    }


def test_patch_mcp_plugin_writes_workspace_override(tmp_path: Path, monkeypatch) -> None:
    request, claude_home, _, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(claude_home / "settings.json", {"enabledPlugins": {"outro@claude-plugins-official": True}})
    target = workspace / ".claude" / "settings.local.json"
    _write_json(target, {"env": {"KEEP": "yes"}, "enabledPlugins": {"other": True}})

    response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "plugin",
            "outro@claude-plugins-official",
            agents_router.McpToggleRequest(enabled=False),
            request,
        )
    )

    assert response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    assert json.loads(target.read_text()) == {
        "env": {"KEEP": "yes"},
        "enabledPlugins": {"other": True, "outro@claude-plugins-official": False},
    }
    assert json.loads((claude_home / "settings.json").read_text())["enabledPlugins"]["outro@claude-plugins-official"] is True


def test_patch_mcp_json_moves_between_enabled_and_disabled_lists(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(
        claude_json,
        {
            "projects": {
                str(workspace): {
                    "enabledMcpjsonServers": None,
                    "disabledMcpjsonServers": ["supabase-ze"],
                }
            }
        },
    )

    response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "mcp_json",
            "supabase-ze",
            agents_router.McpToggleRequest(enabled=True),
            request,
        )
    )

    assert response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    state = json.loads(claude_json.read_text(encoding="utf-8"))
    project = state["projects"][str(workspace)]
    assert project["enabledMcpjsonServers"] == ["supabase-ze"]
    assert project["disabledMcpjsonServers"] == []


def test_patch_mcp_remote_disabled_adds_to_disabled_mcp_servers(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(claude_json, {"projects": {str(workspace): {"disabledMcpServers": None}}})

    response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "remote",
            "claude.ai Supabase",
            agents_router.McpToggleRequest(enabled=False),
            request,
        )
    )

    assert response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    state = json.loads(claude_json.read_text(encoding="utf-8"))
    assert state["projects"][str(workspace)]["disabledMcpServers"] == ["claude.ai Supabase"]


def test_patch_mcp_remote_enabled_removes_from_disabled_mcp_servers(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(
        claude_json,
        {"projects": {str(workspace): {"disabledMcpServers": ["claude.ai Supabase", "context7_global"]}}},
    )

    response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "remote",
            "claude.ai Supabase",
            agents_router.McpToggleRequest(enabled=True),
            request,
        )
    )

    assert response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    state = json.loads(claude_json.read_text(encoding="utf-8"))
    assert state["projects"][str(workspace)]["disabledMcpServers"] == ["context7_global"]


def test_patch_mcp_user_scope_updates_disabled_mcp_servers(tmp_path: Path, monkeypatch) -> None:
    request, _, claude_json, workspace = _build_request(tmp_path, monkeypatch)
    _write_json(claude_json, {"projects": {str(workspace): {"disabledMcpServers": []}}})

    disable_response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "user_scope",
            "context7_global",
            agents_router.McpToggleRequest(enabled=False),
            request,
        )
    )
    enable_response = _run(
        agents_router.patch_agent_mcp(
            "daniel",
            "user_scope",
            "context7_global",
            agents_router.McpToggleRequest(enabled=True),
            request,
        )
    )

    assert disable_response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    assert enable_response == agents_router.McpToggleResponse(applied=True, requires_reload=True)
    state = json.loads(claude_json.read_text(encoding="utf-8"))
    assert state["projects"][str(workspace)]["disabledMcpServers"] == []


def test_mcp_includes_plugin_without_mcp_json(tmp_path: Path, monkeypatch) -> None:
    """Plugin sem `.mcp.json` mas com `agents/*.md` aparece com provides=["subagent"].

    Hoje plugins skill-only / subagent-only ficam invisíveis no painel /mcp.
    Esse teste fixa o comportamento novo: cada plugin instalado vira entry,
    `provides` declara o que ele expõe.
    """
    request, claude_home, _, _ = _build_request(tmp_path, monkeypatch)
    plugin_dir = tmp_path / "subagent-only-plugin"
    (plugin_dir / "agents").mkdir(parents=True)
    (plugin_dir / "agents" / "reviewer.md").write_text("# stub", encoding="utf-8")
    _write_json(
        claude_home / "plugins" / "installed_plugins.json",
        {
            "plugins": [
                {
                    "id": "code-review@anthropic",
                    "name": "code-review",
                    "installPath": str(plugin_dir),
                }
            ]
        },
    )

    servers = _servers_by_key(_run(agents_router.list_agent_mcp("daniel", request)))
    entry = servers[("plugin", "code-review@anthropic")]
    assert entry["name"] == "code-review"
    assert entry["enabled"] is True
    assert entry["provides"] == ["subagent"]
    # Sem .mcp.json => transport unknown, sem command_redacted.
    assert entry["transport"] == "unknown"
    assert "command_redacted" not in entry


def test_mcp_includes_user_agents(tmp_path: Path, monkeypatch) -> None:
    """`~/.claude/agents/*.md` vira entry com kind=agent_user e provides=[subagent].

    Frontmatter `name:` quando presente vira o name visível; senão usa o stem.
    """
    request, claude_home, _, _ = _build_request(tmp_path, monkeypatch)
    agents_dir = claude_home / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "explore-paralelo.md").write_text(
        "---\nname: Explore Paralelo\ndescription: stub\n---\nbody\n",
        encoding="utf-8",
    )
    (agents_dir / "sem-frontmatter.md").write_text("# só body, sem yaml\n", encoding="utf-8")

    servers = _servers_by_key(_run(agents_router.list_agent_mcp("daniel", request)))
    with_fm = servers[("agent_user", "explore-paralelo")]
    assert with_fm["name"] == "Explore Paralelo"
    assert with_fm["enabled"] is True
    assert with_fm["provides"] == ["subagent"]
    no_fm = servers[("agent_user", "sem-frontmatter")]
    assert no_fm["name"] == "sem-frontmatter"
    assert no_fm["provides"] == ["subagent"]


def test_patch_agent_user_returns_422(tmp_path: Path, monkeypatch) -> None:
    """PATCH em kind=agent_user retorna 422 — toggle não suportado."""
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    try:
        _run(
            agents_router.patch_agent_mcp(
                "daniel",
                "agent_user",
                "explore-paralelo",
                agents_router.McpToggleRequest(enabled=False),
                request,
            )
        )
    except agents_router.HTTPException as exc:
        assert exc.status_code == 422
        assert "user-level" in exc.detail
    else:
        raise AssertionError("esperava HTTPException 422 pra agent_user")


def test_reload_mcp_sends_reload_plugins_to_tmux(tmp_path: Path, monkeypatch) -> None:
    request, _, _, _ = _build_request(tmp_path, monkeypatch)

    with (
        patch("routers.agents.tmux_driver.capture_pane_excerpt", return_value="❯ "),
        patch("routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED) as send_message,
        patch("routers.agents.tmux_driver.press_enter") as press_enter,
    ):
        aceita, fim = _recarrega(request)

    assert aceita.tmux_delivered and aceita.fase == "enviando" and aceita.id == fim.id
    assert fim.fase == "concluida"
    assert send_message.await_args_list == [
        call("daniel", "/reload-plugins --force"), call("daniel", "/mcp reconnect all"),
    ]
    press_enter.assert_not_called()
    assert "/mcp" in aceita.detail


def test_reload_mcp_nao_confirma_reconexao_recusada(tmp_path, monkeypatch):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    with (
        patch.object(tmux_driver, "capture_pane_excerpt", return_value="❯ "),
        patch.object(tmux_driver, "send_message", side_effect=[
            tmux_driver.DELIVERED, tmux_driver.DeliveryResult(outcome="refused"),
        ]),
        patch.object(tmux_driver, "press_enter"),
    ):
        _, fim = _recarrega(request)
    assert fim.fase == "falhou" and not fim.tmux_delivered
    assert "Reconnect" in fim.detail


@pytest.mark.parametrize("abre_depois_do_envio", [False, True])
def test_reload_mcp_recusa_pergunta_motor_aberta(tmp_path: Path, monkeypatch, abre_depois_do_envio) -> None:
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    tela = (Path(__file__).parent / "fixtures" / "pergunta_motor" / "modelo-ocioso.txt").read_text(
        encoding="utf-8",
    )
    aberta = not abre_depois_do_envio

    def abrir_pergunta(_):
        nonlocal aberta
        aberta = True

    with (
        patch(
            "routers.agents.tmux_driver.capture_pane_excerpt",
            side_effect=lambda *_, **__: tela if aberta else "❯ ",
        ) as capture,
        patch("routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED) as send_message,
        patch("routers.agents.asyncio.sleep", side_effect=abrir_pergunta),
        patch("routers.agents.tmux_driver.press_enter") as press_enter,
    ):
        if abre_depois_do_envio:
            _, fim = _recarrega(request)
        else:
            with pytest.raises(agents_router.HTTPException) as erro:
                _recarrega(request)

    pergunta = {"tipo": "modelo", "destino": "Haiku 4.5", "opcao_em_foco": "sim"}
    if abre_depois_do_envio:
        assert fim.fase == "falhou"
        assert fim.pergunta.model_dump() == pergunta
        assert capture.await_count >= 2
        send_message.assert_awaited_once_with("daniel", "/reload-plugins --force")
    else:
        assert erro.value.status_code == 409
        assert erro.value.detail == {"code": "pergunta_motor_aberta", "pergunta": pergunta}
        assert mcp_recarga.atual("daniel") is None
        capture.assert_awaited_once_with("daniel")
        send_message.assert_not_called()
    press_enter.assert_not_called()


@pytest.mark.parametrize("falha", ['MCP server "all" not found', '✘ failed — recent failure cached; retries in 15 min'])
def test_reload_mcp_informa_falha_visivel_apos_reconectar(tmp_path, monkeypatch, falha):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    with (
        patch.object(tmux_driver, "capture_pane_excerpt", side_effect=[
            "❯ ", "❯ ", "❯ /reload-plugins --force\nReloaded: 8\n❯ ", "Reloaded: 8\n❯ ",
            f"Reloaded: 8\n❯ /mcp reconnect all\n{falha}",
        ]),
        patch.object(tmux_driver, "send_message", return_value=tmux_driver.DELIVERED),
        patch("routers.agents.asyncio.sleep"),
    ):
        _, fim = _recarrega(request)
    assert fim.fase == "falhou"
    assert "/mcp" in fim.detail and "Reconnect" in fim.detail


def test_reload_aceito_nao_confirma_conexao_nem_reusa_erro_antigo(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    app = FastAPI()
    app.state.db = request.app.state.db
    app.include_router(agents_router.router, prefix="/api/agents")
    antiga = "❯ /mcp reconnect all\n✘ failed — recent failure cached"
    with (
        patch.object(tmux_driver, "capture_pane_excerpt", side_effect=[
            antiga, antiga, antiga + "\n❯ /reload-plugins --force\nReloaded: 8",
            antiga + "\n❯ /reload-plugins --force\nReloaded: 8",
            antiga + "\n❯ /reload-plugins --force\nReloaded: 8\n❯ /mcp reconnect all",
        ]),
        patch.object(tmux_driver, "send_message", return_value=tmux_driver.DELIVERED),
        patch("routers.agents.asyncio.sleep"),
        TestClient(app) as client,
    ):
        response = client.post("/api/agents/daniel/mcp/reload")
        for _ in range(200):
            fim = client.get("/api/agents/daniel/mcp/reload/atual").json()
            if fim["fase"] in mcp_recarga.FINAIS:
                break
    assert response.status_code == 202
    assert response.json()["tmux_delivered"]
    # O erro antigo no histórico não vira falha, e sem log não há sucesso.
    assert fim["fase"] == "concluida"
    assert not fim["servidores"] and "voltaram" not in fim["detail"]


def test_reload_mcp_espera_a_recarga_antes_do_reconnect(tmp_path, monkeypatch):
    """O /mcp enviado com a recarga em curso sumia sem rastro (Arsenal, 17/12)."""
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    eventos: list[str] = []
    pronta = "❯ /reload-plugins --force\n⎿  Reloaded: 8 plugins\n❯ "
    # A primeira tela ainda é a da recarga anterior, com o reconnect dela embaixo.
    telas = iter(["❯ ", pronta.replace("8", "7") + "/mcp reconnect all",
                  "❯ /reload-plugins --force", pronta])

    def capturar(_sessao, **_):
        tela = next(telas, pronta)
        eventos.append("Reloaded" if "8 plugins" in tela else "captura")
        return tela

    async def enviar(_sessao, texto):
        eventos.append(texto)
        return tmux_driver.DELIVERED

    with (
        patch.object(tmux_driver, "capture_pane_excerpt", side_effect=capturar),
        patch.object(tmux_driver, "send_message", side_effect=enviar),
        patch("routers.agents.asyncio.sleep", return_value=None),
    ):
        _recarrega(request)
    assert eventos.index("/mcp reconnect all") > eventos.index("Reloaded")


@pytest.mark.parametrize("anterior", ["manual_visivel", "sai_do_recorte"])
def test_reload_mcp_so_aceita_o_reloaded_de_um_eco_novo(tmp_path, monkeypatch, anterior):
    request, _, _, _ = _build_request(tmp_path, monkeypatch)
    bloco = ["❯ /reload-plugins --force", "⎿  Reloaded: 8 plugins"]
    # Recarga anterior sem /mcp embaixo; com enchimento, fora das 12 linhas do recorte curto.
    historico = bloco + (["linha"] * 9 if anterior == "sai_do_recorte" else []) + ["❯ "]
    enviados: list[str] = []
    capturas = 0
    visto_no_mcp: list[int] = []

    def capturar(_sessao, *, line_limit=12, max_chars=1200):
        nonlocal capturas
        if enviados:
            capturas += 1
            # O eco novo demora duas leituras; o "Reloaded:" dele, mais uma.
            if capturas == 3:
                historico.append(bloco[0])
            elif capturas == 4:
                historico.append(bloco[1])
        return "\n".join(historico[-line_limit:])[-max_chars:]

    async def enviar(_sessao, texto):
        if texto.startswith("/mcp"):
            visto_no_mcp.append(capturas)
        enviados.append(texto)
        return tmux_driver.DELIVERED

    with (
        patch.object(tmux_driver, "capture_pane_excerpt", side_effect=capturar),
        patch.object(tmux_driver, "send_message", side_effect=enviar),
        patch("routers.agents.asyncio.sleep"),
    ):
        _recarrega(request)
    # Quatro leituras do laço e a checagem de pergunta antes do /mcp.
    assert visto_no_mcp == [5]
