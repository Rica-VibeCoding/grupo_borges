"""DS-2 / SubB — testes do endpoint `POST /api/agents/{slug}/input`."""
from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch
from uuid import UUID

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi import FastAPI
from fastapi.testclient import TestClient

from db.store import GrupoBorgesDB
from routers import agents as agents_router
from services import claude_runtime, tmux_driver

_RECUSADO = tmux_driver.DeliveryResult(outcome="refused", reason="sessao_ausente")
_INCERTO = tmux_driver.DeliveryResult(
    outcome="uncertain", reason="envio_nao_confirmado"
)
#: Guardada no import porque `_scope_do_turno_fora` troca o nome no módulo.


DANIEL = {
    "slug": "daniel",
    "name": "Daniel Singh",
    "role": "reviewer",
    "emoji": "DS",
    "tmux_session": "daniel",
    "workspace_path": "/tmp/daniel",
    "cli_default": "claude_code",
    "model_default": "opus",
    "capabilities": [],
    "can_review": [],
}


TARA = {
    "slug": "tara",
    "name": "Tara Kaur",
    "role": "executor",
    "emoji": "TK",
    "tmux_session": "tara",
    "workspace_path": "/tmp/tara",
    "cli_default": "claude_code",
    "model_default": "gpt-5.6-sol[1m]",
    "model_family": "codex-proxy",
    "capabilities": [],
    "can_review": [],
}


CANARIO = {
    "slug": "canarinho",
    "name": "Canário",
    "role": "dev",
    "emoji": "CN",
    "tmux_session": "canarinho",
    "workspace_path": "/tmp/canarinho",
    "cli_default": "claude_code",
    "model_default": "deepseek-v4-flash",
    "model_family": "opencode",
    "capabilities": [],
    "can_review": [],
}


def _build_app(
    tmp_path: Path,
    *,
    extra_agents: list[dict] | None = None,
) -> FastAPI:
    agents = [DANIEL, TARA, CANARIO, *(extra_agents or [])]
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents(agents)
    app = FastAPI()
    app.state.db = db
    app.state.agents_config = {"agents": agents}
    app.include_router(agents_router.router, prefix="/api/agents")
    return app


def test_input_validates_max_length(tmp_path: Path) -> None:
    """`text` > 65536 chars → 422 (Pydantic, antes da impl real)."""
    app = _build_app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/agents/daniel/input",
            json={"text": "x" * 65537, "idempotency_key": "k1"},
        )
        assert response.status_code == 422


def test_input_aceita_um_log_colado(tmp_path: Path) -> None:
    """O tamanho que o limite antigo recusava calado tem que passar.

    8192 era o valor do stub e barrava colar um log; o teto real do caminho é o
    `MAX_ARG_STRLEN` do kernel, 128 KiB. Este teste é a régua do que o Rica faz
    de verdade — colar um trecho grande — e falha se alguém reduzir o limite sem
    medir o caminho de entrega de novo.
    """
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ):
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "x" * 20000, "idempotency_key": "k-log"},
            )
        assert response.status_code != 422


def test_input_rejects_empty_text(tmp_path: Path) -> None:
    """`text` vazio (min_length=1) → 422 já no stub."""
    app = _build_app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/agents/daniel/input",
            json={"text": "", "idempotency_key": "k1"},
        )
        assert response.status_code == 422


def test_input_requires_idempotency_key(tmp_path: Path) -> None:
    """Falta `idempotency_key` → 422 (Pydantic obriga o campo)."""
    app = _build_app(tmp_path)
    with TestClient(app) as client:
        response = client.post(
            "/api/agents/daniel/input",
            json={"text": "oi"},
        )
        assert response.status_code == 422


@pytest.mark.parametrize("resultado,status", [(tmux_driver.DELIVERED, 200), (_INCERTO, 409), (RuntimeError(), 500)])
def test_input_mesma_chave_entrega_uma_vez(tmp_path: Path, resultado, status: int) -> None:
    app = _build_app(tmp_path)
    pedido = {"text": "oi", "idempotency_key": "mesma"}
    with patch.object(tmux_driver, "send_message", side_effect=[resultado] * 3) as enviar, TestClient(app) as client:
        primeira = client.post("/api/agents/daniel/input", json=pedido)
        segunda = client.post("/api/agents/daniel/input", json=pedido)
        assert primeira.status_code == segunda.status_code == status
        assert enviar.await_count == 1
        assert segunda.json() == primeira.json()
        client.post("/api/agents/tara/input", json=pedido)
        client.post("/api/agents/daniel/input", json={**pedido, "idempotency_key": "nova"})
        assert enviar.await_count == 3


def test_input_recusa_segura_permite_retentativa(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    pedido = {"text": "oi", "idempotency_key": "recusa"}
    with patch.object(tmux_driver, "send_message", side_effect=[_RECUSADO, tmux_driver.DELIVERED]) as enviar:
        with TestClient(app) as client:
            assert client.post("/api/agents/daniel/input", json=pedido).json()["detail"]["safe_to_resend"]
            assert client.post("/api/agents/daniel/input", json=pedido).status_code == 200
            assert client.post("/api/agents/daniel/input", json=pedido).status_code == 200
            assert enviar.await_count == 2


@pytest.mark.parametrize("desconectar", [False, True])
def test_input_mesma_chave_em_curso(tmp_path: Path, desconectar: bool) -> None:
    request = SimpleNamespace(app=_build_app(tmp_path))
    pedido = agents_router.InputRequest(text="oi", idempotency_key="concorrente")

    async def concorrer():
        inicio = asyncio.Event()
        liberar = asyncio.Event()

        async def entregar(*args, **kwargs):
            inicio.set()
            await liberar.wait()
            return tmux_driver.DELIVERED

        async def postar():
            return await agents_router.send_agent_input("daniel", pedido, request)

        with patch.object(tmux_driver, "send_message", side_effect=entregar) as enviar:
            primeira = asyncio.create_task(postar())
            await asyncio.wait_for(inicio.wait(), 5)
            segunda = asyncio.create_task(postar())
            await asyncio.sleep(0)
            if desconectar:
                primeira.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await primeira
            liberar.set()
            resposta = await segunda
            assert enviar.await_count == 1
            assert resposta == (await postar() if desconectar else await primeira)
            assert enviar.await_count == 1

    asyncio.run(concorrer())


def test_input_stt_preserves_voice_origin_without_exposing_marker_in_draft(
    tmp_path: Path,
) -> None:
    app = _build_app(tmp_path)
    with patch.object(
        app.state.db,
        "create_message_origin",
        new=AsyncMock(return_value="origin-stt"),
    ) as create_origin, patch(
        "routers.agents.tmux_driver.send_message",
        return_value=tmux_driver.DELIVERED,
    ) as send_message:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={
                    "text": "texto revisado",
                    "idempotency_key": "stt-revisado",
                    "origin": "stt",
                },
            )

    assert response.status_code == 200, response.text
    send_message.assert_awaited_once_with("daniel", "🎙 texto revisado")
    create_origin.assert_awaited_once_with(
        agent_slug="daniel",
        executor_kind="tmux",
        expected_text="🎙 texto revisado",
        meta={"kind": "stt", "raw_text": "🎙 texto revisado", "delivery_id": ANY},
    )


def test_input_voz_chega_com_marca_propria_da_tela_de_voz(tmp_path: Path) -> None:
    """A tela de voz entrega com `🗣`, não `🎙`: é por ela que o hook do agente carrega a skill falada."""
    app = _build_app(tmp_path)
    with patch.object(
        app.state.db,
        "create_message_origin",
        new=AsyncMock(return_value="origin-voz"),
    ) as create_origin, patch(
        "routers.agents.tmux_driver.send_message",
        return_value=tmux_driver.DELIVERED,
    ) as send_message:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "como está o deploy", "idempotency_key": "voz-1", "origin": "voz"},
            )

    assert response.status_code == 200, response.text
    send_message.assert_awaited_once_with("daniel", "🗣 como está o deploy")
    create_origin.assert_awaited_once_with(
        agent_slug="daniel",
        executor_kind="tmux",
        expected_text="🗣 como está o deploy",
        meta={"kind": "stt", "raw_text": "🗣 como está o deploy", "delivery_id": ANY},
    )


def test_input_returns_additive_event_boundary_before_tmux_send(tmp_path: Path) -> None:
    """A fronteira é lida antes da operação que pode gerar o eco do envio."""
    app = _build_app(tmp_path)
    order: list[str] = []

    async def max_event_id() -> int:
        order.append("boundary")
        return 37

    async def send_message(_session: str, _text: str) -> tmux_driver.DeliveryResult:
        order.append("send")
        return tmux_driver.DELIVERED

    app.state.db.max_event_id = max_event_id
    with patch(
        "routers.agents.tmux_driver.send_message",
        new=AsyncMock(side_effect=send_message),
    ):
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi Daniel", "idempotency_key": "boundary-claude"},
            )

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "tmux_delivered": True,
        "sent_at": body["sent_at"],
        "event_boundary_id": 37,
        "delivery_id": ANY,
    }
    assert isinstance(body["sent_at"], int)
    assert order == ["boundary", "send"]


@pytest.mark.parametrize("fase", ["estacionando", "religando"])
def test_input_recusa_durante_troca_sem_criar_origem_ou_tocar_tmux(
    tmp_path: Path, banco_fora_da_frota: Path, fase: str,
) -> None:
    app = _build_app(tmp_path)
    app.state.db.max_event_id = AsyncMock(return_value=37)
    with patch(
        "routers.agents.operacao_conversa.estado",
        return_value=SimpleNamespace(fase=fase),
    ), patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED,
    ) as send_message, patch.object(
        app.state.db, "create_message_origin", new=AsyncMock(),
    ) as create_origin, patch.object(agents_router, "uuid") as uuid_module:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi", "idempotency_key": "durante-troca"},
            )

    assert response.status_code == 409, response.text
    assert response.json()["detail"] == {
        "code": "agent_pane_unavailable",
        "delivery_outcome": "refused",
        "reason": "troca_de_conversa_em_curso",
        "safe_to_resend": True,
        "event_boundary_id": 37,
    }
    send_message.assert_not_called()
    create_origin.assert_not_called()
    uuid_module.uuid4.assert_not_called()
    with GrupoBorgesDB(str(banco_fora_da_frota))._connect() as conn:
        rows = conn.execute("SELECT session_name, outcome, reason FROM delivery_attempts").fetchall()
    assert [tuple(row) for row in rows] == [
        ("daniel", "recusado", "troca_de_conversa_em_curso"),
    ]


@pytest.mark.parametrize("fase", ["pronta", "erro", None])
def test_input_segue_normal_sem_troca_em_curso(tmp_path: Path, fase: str | None) -> None:
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.operacao_conversa.estado",
        return_value=SimpleNamespace(fase=fase) if fase is not None else None,
    ), patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED,
    ) as send_message:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi", "idempotency_key": "apos-troca"},
            )

    assert response.status_code == 200, response.text
    assert response.json()["tmux_delivered"] is True
    send_message.assert_awaited_once_with("daniel", "oi")


@pytest.mark.parametrize(
    ("resultado", "desfecho", "motivo", "seguro_reenviar"),
    [
        (_RECUSADO, "refused", "sessao_ausente", True),
        (_INCERTO, "uncertain", "envio_nao_confirmado", False),
        (tmux_driver.DeliveryResult(outcome="uncertain", reason="envio_incerto"),
         "uncertain", "envio_incerto", False),
    ],
)
def test_input_returns_structured_409_when_delivery_fails(
    tmp_path: Path,
    resultado: tmux_driver.DeliveryResult,
    desfecho: str,
    motivo: str,
    seguro_reenviar: bool,
) -> None:
    app = _build_app(tmp_path)
    with patch("routers.agents.tmux_driver.send_message", return_value=resultado):
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi", "idempotency_key": "k1"},
            )
            assert response.status_code == 409
            assert response.json()["detail"] == {
                "code": "agent_pane_unavailable",
                "delivery_outcome": desfecho,
                "reason": motivo,
                "safe_to_resend": seguro_reenviar,
                "delivery_id": ANY,
                "event_boundary_id": ANY,
            }


def test_input_returns_tmux_delivered_true(tmp_path: Path) -> None:
    """Caminho feliz: send_message=True → 200 + `tmux_delivered: True` + `sent_at` int."""
    app = _build_app(tmp_path)
    with patch("routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED):
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi", "idempotency_key": "k1"},
            )
            assert response.status_code == 200
            body = response.json()
            assert body["tmux_delivered"] is True
            assert isinstance(body["sent_at"], int)


def test_input_de_compact_com_turno_em_voo_so_entra_na_fila(tmp_path: Path) -> None:
    # Como no terminal: o `/compact` espera o turno acabar; nenhuma tecla o apressa.
    app = _build_app(tmp_path)
    fila = ["❯ Press up to edit queued messages", "  esc to interrupt"]
    pane = Mock()
    pane.capture_pane.return_value = fila
    server = Mock()
    server.has_session.return_value = True
    server.sessions.get.return_value.active_pane = pane
    with (
        patch.object(tmux_driver, "send_message", return_value=tmux_driver.DELIVERED) as send_message,
        patch.object(tmux_driver, "_server_for", return_value=server),
        TestClient(app) as client,
    ):
        response = client.post(
            "/api/agents/daniel/input",
            json={"text": "/compact", "idempotency_key": "compact", "limpar_campo": True},
        )
        time.sleep(0.5)

    assert response.status_code == 200, response.text
    send_message.assert_awaited_once_with("daniel", "/compact", limpar_campo=True)
    pane.cmd.assert_not_called()


@pytest.mark.parametrize("resultado", [tmux_driver.DELIVERED, _INCERTO,
    tmux_driver.DeliveryResult(outcome="uncertain", reason="envio_incerto"), _RECUSADO])
@pytest.mark.parametrize("origem,prefixo", [("text", ""), ("stt", "🎙 "), ("voz", "🗣 ")])
def test_input_records_origin_before_send_and_keeps_uncertain(
    tmp_path: Path, resultado: tmux_driver.DeliveryResult, origem: str, prefixo: str,
) -> None:
    app = _build_app(tmp_path)
    recorded = []

    async def send_message(_session: str, _text: str):
        with app.state.db._connect() as conn:
            recorded.extend(dict(row) for row in conn.execute("SELECT * FROM message_origins"))
        return resultado

    with patch("routers.agents.tmux_driver.send_message", side_effect=send_message):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/input", json={
                "text": "olá\r\nlinha\x00\x1b", "idempotency_key": "origem", "origin": origem,
            })

    assert response.status_code == (200 if resultado.delivered else 409)
    assert len(recorded) == 1, "a origem precisa existir antes de o JSONL poder chegar"
    row = recorded[0]
    assert row["expected_text"] == prefixo + "olá\nlinha"
    meta = json.loads(row["meta_json"])
    UUID(meta["delivery_id"])
    body = response.json() if resultado.delivered else response.json()["detail"]
    assert body["delivery_id"] == meta["delivery_id"]
    assert isinstance(body["event_boundary_id"], int)
    with app.state.db._connect() as conn:
        remaining = conn.execute("SELECT count(*) FROM message_origins").fetchone()[0]
    assert remaining == (0 if resultado.outcome == "refused" else 1)


def test_input_origin_matches_expanded_encerrar(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    with patch("routers.agents.expandir_encerrar", return_value="ritual\r\nexpandido\x00"), patch(
        "routers.agents.tmux_driver.send_message", return_value=_INCERTO,
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/input", json={
                "text": "/encerrar", "idempotency_key": "encerrar",
            })
    assert response.status_code == 409
    with app.state.db._connect() as conn:
        row = conn.execute("SELECT expected_text FROM message_origins").fetchone()
    assert row is not None
    assert row["expected_text"] == "ritual\nexpandido"


def test_input_clear_arma_rename_apos_clear_em_background(tmp_path: Path) -> None:
    """`/clear` literal arma `_rename_apos_clear` sem esperar a sessão nova nascer.

    Pedido do Rica (14/08): o `/clear` cria sessão nova no CC e o `/rename` de
    antes fica órfão — quer que a sessão reapareça já com o nome do agente,
    sozinho, sem campo pra digitar.
    """
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ) as send_message, patch(
        "routers.agents._rename_apos_clear", new=AsyncMock()
    ) as rename_apos_clear:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "/clear", "idempotency_key": "k-clear"},
            )

    assert response.status_code == 200
    send_message.assert_called_once_with("daniel", "/clear")
    rename_apos_clear.assert_called_once_with(app.state.db, ANY, "Daniel Singh", None, None)


def test_input_clear_com_titulo_renomeia_a_nova_com_o_nome_do_agente(tmp_path: Path) -> None:
    """`/clear <título>`: o CC grava o título na conversa que SAI (F1 das conversas);
    a nova recebe o nome do agente, que é o que o rodapé do card mostra."""
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ) as send_message, patch(
        "routers.agents._rename_apos_clear", new=AsyncMock()
    ) as rename_apos_clear:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "/clear revisão do deploy", "idempotency_key": "k-clear-nome"},
            )

    assert response.status_code == 200
    send_message.assert_called_once_with("daniel", "/clear revisão do deploy")
    rename_apos_clear.assert_called_once_with(
        app.state.db, ANY, "Daniel Singh", None, None,
    )


def test_list_agent_commands_varre_project_user_e_plugin(tmp_path: Path, monkeypatch) -> None:
    """O composer recebe os comandos efetivos do workspace, usuário e plugins."""
    workspace = tmp_path / "workspace"
    project_commands = workspace / ".claude" / "commands"
    user_claude = tmp_path / "claude-user"
    user_commands = user_claude / "commands"
    plugin_commands = user_claude / "plugins" / "meu-plugin" / "commands"
    for commands_dir in (project_commands, user_commands, plugin_commands):
        commands_dir.mkdir(parents=True)

    (project_commands / "deploy.md").write_text(
        "---\ndescription: Sobe a produção\n---\n# Deploy\n",
        encoding="utf-8",
    )
    (project_commands / "lead.md").write_text(
        "---\ndescription: Enriquece um lead\ncockpit: true\n---\n# Lead\n",
        encoding="utf-8",
    )
    (user_commands / "revisar.md").write_text(
        "---\ndescription: Revisa o diff atual\n---\n# Revisar\n",
        encoding="utf-8",
    )
    (plugin_commands / "release.md").write_text(
        "---\ndescription: |\n  Prepara uma release\n---\n# Release\n",
        encoding="utf-8",
    )
    # A varredura de plugin só entra pelo que está em `installed_plugins.json`
    # (mesmo filtro do `list_agent_mcp`) — sem esta entrada o `/release` não
    # aparece, porque não existe plugin "instalado" nenhum no fixture.
    plugins_dir = user_claude / "plugins"
    plugins_dir.mkdir(parents=True, exist_ok=True)
    (plugins_dir / "installed_plugins.json").write_text(
        json.dumps(
            {
                "version": 2,
                "plugins": {
                    "meu-plugin@local": [
                        {"scope": "user", "installPath": str(plugin_commands.parent)}
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(agents_router, "_CLAUDE_HOME", user_claude)
    app = _build_app(
        tmp_path,
        extra_agents=[{**DANIEL, "slug": "comandos", "workspace_path": str(workspace)}],
    )

    with TestClient(app) as client:
        response = client.get("/api/agents/comandos/commands")

    assert response.status_code == 200
    comandos = {(item["comando"], item["origem"]): item for item in response.json()}
    assert not any(origem == "native" for _, origem in comandos)
    assert all((comando, "native") not in comandos for comando in ("/clear", "/compact", "/context", "/help", "/model", "/rename"))
    assert comandos[("/deploy", "project")]["descricao"] == "Sobe a produção"
    assert comandos[("/revisar", "user")]["descricao"] == "Revisa o diff atual"
    assert comandos[("/release", "plugin")]["descricao"] == "Prepara uma release"
    # Só o comando marcado `cockpit: true` entra no menu da barra do card.
    assert comandos[("/lead", "project")]["cockpit"] is True
    assert comandos[("/deploy", "project")]["cockpit"] is False


def test_list_agent_commands_ignora_plugin_nao_instalado_e_desabilitado(
    tmp_path: Path, monkeypatch
) -> None:
    """Clone de marketplace e plugin desligado não viram comando na bolha.

    `_CONFIRMED` pela auditoria de 15/08: varrer `~/.claude/plugins/**` cru
    listava clone de catálogo nunca instalado e duplicava plugin cacheado em
    vários escopos — o filtro passa a exigir presença em
    `installed_plugins.json` e `enabledPlugins` != false.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    user_claude = tmp_path / "claude-user"
    instalado_commands = user_claude / "plugins" / "cache" / "instalado" / "commands"
    orfao_commands = user_claude / "plugins" / "marketplaces" / "catalogo" / "orfao" / "commands"
    desligado_commands = user_claude / "plugins" / "cache" / "desligado" / "commands"
    for commands_dir in (instalado_commands, orfao_commands, desligado_commands):
        commands_dir.mkdir(parents=True)
        (commands_dir / "cmd.md").write_text(
            "---\ndescription: teste\n---\n# Cmd\n", encoding="utf-8"
        )

    (user_claude / "plugins" / "installed_plugins.json").write_text(
        json.dumps(
            {
                "plugins": {
                    "instalado@local": [
                        {"scope": "user", "installPath": str(instalado_commands.parent)}
                    ],
                    "desligado@local": [
                        {"scope": "user", "installPath": str(desligado_commands.parent)}
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    (user_claude / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"desligado@local": False}}), encoding="utf-8"
    )
    monkeypatch.setattr(agents_router, "_CLAUDE_HOME", user_claude)
    app = _build_app(
        tmp_path,
        extra_agents=[{**DANIEL, "slug": "comandos", "workspace_path": str(workspace)}],
    )

    with TestClient(app) as client:
        response = client.get("/api/agents/comandos/commands")

    assert response.status_code == 200
    comandos_plugin = [item for item in response.json() if item["origem"] == "plugin"]
    assert len(comandos_plugin) == 1
    assert comandos_plugin[0]["comando"] == "/cmd"


def test_input_texto_comum_nao_arma_rename_apos_clear(tmp_path: Path) -> None:
    """Só o `/clear` literal dispara o rename automático — texto comum não."""
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ), patch("routers.agents._rename_apos_clear", new=AsyncMock()) as rename_apos_clear:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi Daniel", "idempotency_key": "k-oi"},
            )

    assert response.status_code == 200
    rename_apos_clear.assert_not_called()


def test_rename_apos_clear_manda_rename_quando_sessao_nova_aparece(monkeypatch) -> None:
    """Espera o `sessionId` mudar e só então manda `/rename <nome do agente>`."""
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_POLL_S", 0.01)
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_TIMEOUT_S", 1.0)
    ids = ["antigo", "antigo", "novo-id"]
    monkeypatch.setattr(
        claude_runtime, "read_runtime",
        AsyncMock(side_effect=[claude_runtime.ClaudeRuntime(sid, None) for sid in ids]),
    )
    with patch(
        "routers.agents.tmux_driver.send_message", new=AsyncMock(return_value=tmux_driver.DELIVERED)
    ) as send_message:
        asyncio.run(
            agents_router._rename_apos_clear(None, DANIEL, "Daniel Singh", "antigo", "antigo")
        )

    send_message.assert_called_once_with("daniel", "/rename Daniel Singh")


async def test_rename_apos_clear_usa_banco_quando_registro_ilegivel(monkeypatch) -> None:
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_POLL_S", 0)
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_TIMEOUT_S", 1)
    monkeypatch.setattr(
        claude_runtime, "read_runtime",
        AsyncMock(return_value=claude_runtime.ClaudeRuntime(None, None)),
    )
    banco = AsyncMock(side_effect=["atrasado", "novo"])
    db = SimpleNamespace(latest_jsonl_session_id=banco)

    with patch.object(tmux_driver, "send_message", AsyncMock()) as send:
        await agents_router._rename_apos_clear(db, DANIEL, "Daniel Singh", "antigo", "atrasado")

    assert banco.await_count == 2
    send.assert_awaited_once_with("daniel", "/rename Daniel Singh")


def test_rename_apos_clear_desiste_apos_timeout_sem_sessao_nova(monkeypatch) -> None:
    """Sessão nunca troca de id (pane travado, `/clear` não pegou) → desiste sem mandar nada."""
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_POLL_S", 0.01)
    monkeypatch.setattr(agents_router, "_CLEAR_RENAME_TIMEOUT_S", 0.05)
    monkeypatch.setattr(
        claude_runtime, "read_runtime",
        AsyncMock(return_value=claude_runtime.ClaudeRuntime("antigo", None)),
    )
    with patch("routers.agents.tmux_driver.send_message", new=AsyncMock()) as send_message:
        asyncio.run(
            agents_router._rename_apos_clear(None, DANIEL, "Daniel Singh", "antigo", "antigo")
        )

    send_message.assert_not_called()


@pytest.mark.parametrize(
    ("driver_result", "expected_delivered"),
    [
        ({"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"}, True),
        ({"tmux_delivered": True, "degrau": 3, "acao": "enter"}, True),
        ({"tmux_delivered": True, "degrau": 4, "acao": "recolar_enter"}, True),
        (
            {
                "tmux_delivered": False,
                "degrau": 5,
                "acao": "submissao_nao_confirmada",
            },
            False,
        ),
    ],
)
def test_destrava_reports_the_step_that_resolved_or_failed(
    tmp_path: Path,
    driver_result: dict[str, bool | int | str],
    expected_delivered: bool,
) -> None:
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.recover_input",
        new=AsyncMock(return_value=driver_result),
    ) as recover:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/destrava")

    assert response.status_code == 200
    body = response.json()
    assert body["tmux_delivered"] is expected_delivered
    assert body["degrau"] == driver_result["degrau"]
    assert body["acao"] == driver_result["acao"]
    assert isinstance(body["sent_at"], int)
    recover.assert_awaited_once_with("daniel")


@pytest.mark.parametrize(
    ("driver_result", "expect_cleared"),
    [
        ({"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"}, True),
        ({"tmux_delivered": True, "degrau": 3, "acao": "enter"}, True),
        ({"tmux_delivered": True, "degrau": 4, "acao": "recolar_enter"}, True),
        (
            {"tmux_delivered": False, "degrau": 5, "acao": "submissao_nao_confirmada"},
            False,
        ),
    ],
)
def test_destrava_limpa_lifecycle_preso_so_quando_confirmado(
    tmp_path: Path,
    driver_result: dict[str, bool | int | str],
    expect_cleared: bool,
) -> None:
    """Achado de 16/08 (Maestro): o pane pode ser recuperado com o card ainda
    preso em `trabalhando` — `lifecycle_status` não expira sozinho. Falha do
    degrau preserva o estado: não afirmar que o agente está livre quando o
    pane não confirmou."""
    app = _build_app(tmp_path)
    app.state.db._update_agent_lifecycle(
        "daniel", status="trabalhando", detail="mensagem do usuário", event="jsonl:user"
    )
    with patch(
        "routers.agents.tmux_driver.recover_input",
        new=AsyncMock(return_value=driver_result),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/destrava")

    assert response.status_code == 200
    with app.state.db._connect() as conn:
        row = conn.execute(
            "SELECT lifecycle_status FROM agent_state WHERE slug = 'daniel'"
        ).fetchone()
    assert (row["lifecycle_status"] is None) is expect_cleared


def test_relaunch_requires_explicit_confirmation(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    with TestClient(app) as client:
        missing = client.post("/api/agents/daniel/relaunch", json={})
        denied = client.post("/api/agents/daniel/relaunch", json={"confirm": False})
        coerced = client.post("/api/agents/daniel/relaunch", json={"confirm": "true"})

    assert missing.status_code == 422
    assert denied.status_code == 400
    assert denied.json()["detail"] == "confirmacao_explicita_obrigatoria"
    assert coerced.status_code == 422


def test_relaunch_fails_without_resumable_conversation(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value=None)

    with TestClient(app) as client:
        response = client.post("/api/agents/daniel/relaunch", json={"confirm": True})

    assert response.status_code == 409
    assert response.json()["detail"] == "resume_session_not_found"


def test_relaunch_rejects_non_native_model_backend_before_lookup(tmp_path: Path) -> None:
    """`model_family` fora de {None, anthropic, opencode} — família hipotética
    sem mecanismo de preservação de env conhecido — segue barrada antes do lookup."""
    gpt_agent = {**CANARIO, "slug": "gpt-agent", "model_family": "gpt"}
    app = _build_app(tmp_path, extra_agents=[gpt_agent])
    app.state.db.latest_jsonl_session_id = AsyncMock()
    with patch(
        "routers.agents.tmux_driver.restart_claude_with_resume",
        new=AsyncMock(),
    ) as restart:
        with TestClient(app) as client:
            response = client.post("/api/agents/gpt-agent/relaunch", json={"confirm": True})

    assert response.status_code == 409
    assert response.json()["detail"] == "relaunch_requer_backend_anthropic_nativo"
    app.state.db.latest_jsonl_session_id.assert_not_awaited()
    restart.assert_not_awaited()


def test_relaunch_allows_opencode_model_family_past_the_guard(tmp_path: Path) -> None:
    """Canário (`model_family: opencode`) não é barrado aqui — as 7 `ANTHROPIC_*`
    viajam como env preservada (ver `_PRESERVED_ENV_VARS` no tmux_driver),
    então o guard só precisa proteger famílias sem esse mecanismo."""
    app = _build_app(tmp_path)
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value="019e9077-ccf1-7ee1-b8bb-25202f1ed3e2")
    with patch(
        "routers.agents.tmux_driver.restart_claude_with_resume",
        new=AsyncMock(return_value={"confirmed": True, "attempted": True}),
    ) as restart, patch.object(
        claude_runtime, "read_runtime",
        new=AsyncMock(return_value=None),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/canarinho/relaunch", json={"confirm": True})

    assert response.status_code == 200
    assert response.json()["tmux_delivered"] is True
    app.state.db.latest_jsonl_session_id.assert_awaited_once_with("canarinho")
    restart.assert_awaited_once()


def test_input_reports_busy_tmux_session_honestly(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.send_message",
        new=AsyncMock(side_effect=agents_router.tmux_driver.TmuxSessionBusyError("busy")),
    ):
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/input",
                json={"text": "oi", "idempotency_key": "busy-1"},
            )

    assert response.status_code == 409
    assert response.json()["detail"] == "agent_tmux_busy"


def test_relaunch_resumes_exact_session_and_reports_confirmation(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value=session_id)
    with patch.object(claude_runtime, "read_runtime", return_value=None), patch(
        "routers.agents.tmux_driver.restart_claude_with_resume",
        new=AsyncMock(return_value={"attempted": True, "confirmed": True}),
    ) as restart:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/relaunch", json={"confirm": True})

    assert response.status_code == 200
    body = response.json()
    assert body["tmux_delivered"] is True
    assert body["attempted"] is True
    assert body["session_id"] == session_id
    restart.assert_awaited_once_with(
        "daniel",
        "/tmp/daniel",
        "opus",
        session_id,
    )


def test_relaunch_de_cliente_velho_com_resume_false_preserva_a_conversa(
    tmp_path: Path,
) -> None:
    """O Restart saiu em 10/08 e com ele o campo `resume`.

    Uma aba antiga do cockpit ainda manda `resume: false` no corpo. O campo
    deixou de existir no modelo, então o valor é ignorado e a requisição cai no
    caminho ÚNICO — que retoma a conversa. Falha para o lado seguro: preserva em
    vez de apagar, e nunca chama `delete_jsonl_events`.
    """
    app = _build_app(tmp_path)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value=session_id)
    app.state.db.delete_jsonl_events = AsyncMock()
    with patch.object(claude_runtime, "read_runtime", return_value=None), patch(
        "routers.agents.tmux_driver.restart_claude_with_resume",
        new=AsyncMock(return_value={"attempted": True, "confirmed": True}),
    ) as restart:
        with TestClient(app) as client:
            response = client.post(
                "/api/agents/daniel/relaunch",
                json={"confirm": True, "resume": False},
            )

    assert response.status_code == 200
    assert response.json()["session_id"] == session_id
    restart.assert_awaited_once_with("daniel", "/tmp/daniel", "opus", session_id)
    app.state.db.delete_jsonl_events.assert_not_awaited()


def test_relaunch_resume_defaults_to_true_when_field_omitted(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value=session_id)
    with patch.object(claude_runtime, "read_runtime", return_value=None), patch(
        "routers.agents.tmux_driver.restart_claude_with_resume",
        new=AsyncMock(return_value={"attempted": True, "confirmed": True}),
    ) as restart:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/relaunch", json={"confirm": True})

    assert response.status_code == 200
    restart.assert_awaited_once()


# ---------------------------------------------------------------------------
# Desligar / Ligar — o ciclo de vida do agente (10/08)
# ---------------------------------------------------------------------------


def _inventario(sessoes: set[str], claudes: set[str]):
    """Patch do inventário do tmux, que o `/painel` lê pra reportar `vida`."""
    return patch(
        "routers.agents.tmux_driver.list_session_inventory",
        new=AsyncMock(return_value=tmux_driver.TmuxSessionInventory(sessoes, claudes)),
    )


def test_desligar_para_os_scopes_antes_de_encerrar_a_sessao(tmp_path: Path) -> None:
    """O valor do botão está no que ele mata ALÉM da sessão tmux.

    Em 09/08 dois `bun server.ts` do plugin telegram, órfãos de sessão já morta,
    queimavam 34% de CPU cada há nove horas. O endpoint precisa reportar os
    cgroups parados — é a prova de que o `kill-session` não foi tudo o que houve.
    """
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.shutdown_agent",
        new=AsyncMock(
            return_value={
                "attempted": True,
                "sessao_encerrada": True,
                "scopes_parados": ["run-rd7d84c.scope"],
                "scopes_resistiram": [],
            }
        ),
    ) as desliga:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/desligar", json={"confirm": True})

    assert response.status_code == 200
    body = response.json()
    assert body["tmux_delivered"] is True
    assert body["sessao_encerrada"] is True
    assert body["scopes_parados"] == ["run-rd7d84c.scope"]
    desliga.assert_awaited_once_with("daniel")


def test_desligar_de_agente_ja_fora_do_ar_e_sucesso_idempotente(tmp_path: Path) -> None:
    """`attempted:false` (não havia sessão) NÃO é falha: o estado final é o pedido."""
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.shutdown_agent",
        new=AsyncMock(
            return_value={
                "attempted": False,
                "sessao_encerrada": False,
                "scopes_parados": [],
            }
        ),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/desligar", json={"confirm": True})

    assert response.status_code == 200
    body = response.json()
    assert body["attempted"] is False
    assert body["tmux_delivered"] is True


def test_desligar_avisa_quando_um_scope_resiste(tmp_path: Path) -> None:
    """Cgroup que sobreviveu ao `stop` é CPU queimando que ninguém vê."""
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.shutdown_agent",
        new=AsyncMock(
            return_value={
                "attempted": True,
                "sessao_encerrada": True,
                "scopes_parados": [],
                "scopes_resistiram": ["run-rteimoso.scope"],
            }
        ),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/desligar", json={"confirm": True})

    assert response.status_code == 200
    assert response.json()["tmux_delivered"] is False


def test_desligar_exige_confirmacao_explicita(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    with patch("routers.agents.tmux_driver.shutdown_agent", new=AsyncMock()) as desliga:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/desligar", json={"confirm": False})

    assert response.status_code == 400
    assert response.json()["detail"] == "confirmacao_explicita_obrigatoria"
    desliga.assert_not_awaited()


def test_ligar_nao_exige_confirmacao(tmp_path: Path) -> None:
    """Ligar não destrói nada — é toque simples, como o destrava."""
    app = _build_app(tmp_path)
    with _desligado(), patch(
        "routers.agents.tmux_driver.boot_agent",
        new=AsyncMock(return_value={"attempted": True, "confirmed": True}),
    ) as liga:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/ligar")

    assert response.status_code == 200
    assert response.json()["tmux_delivered"] is True
    # O modelo do card viaja no Ligar: sem ele a conversa volta no modelo antigo.
    liga.assert_awaited_once_with("daniel", model="opus")


def test_ligar_com_o_cli_de_pe_nao_derruba_o_agente(tmp_path: Path) -> None:
    """Caseiro, 21/12: o segundo toque no Ligar, com o CLI vivo, matou o processo
    e as duas mensagens do Rica que estavam na fila dele."""
    app = _build_app(tmp_path)
    vivo = agents_router.tmux_driver.TmuxSessionInventory({"daniel"}, {"daniel"})
    with patch(
        "routers.agents.tmux_driver.list_session_inventory", new=AsyncMock(return_value=vivo),
    ), patch("routers.agents.tmux_driver.boot_agent", new=AsyncMock()) as liga:
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/ligar")

    assert response.status_code == 200
    assert response.json()["tmux_delivered"] is True
    assert response.json()["ja_ligado"] is True
    liga.assert_not_awaited()


def test_ligar_com_boot_ja_em_curso_devolve_409(tmp_path: Path) -> None:
    """A unit nomeada do `systemd-run` é o trava-duplo: o segundo clique não
    pode subir uma segunda sessão do mesmo agente."""
    app = _build_app(tmp_path)
    with _desligado(), patch(
        "routers.agents.tmux_driver.boot_agent",
        new=AsyncMock(side_effect=agents_router.tmux_driver.TmuxSessionBusyError("já em curso")),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/ligar")

    assert response.status_code == 409
    assert "ligar_em_curso" in response.json()["detail"]


def test_painel_separa_desligado_de_casca_morta(tmp_path: Path) -> None:
    """O `AgentStatus` só tem `offline` pra tudo; o painel precisa das DUAS
    metades porque elas divergem — e é a segunda (sessão viva, CLI morto) que
    fazia Destravar e Resume falharem em silêncio."""
    app = _build_app(tmp_path)

    with _inventario(set(), set()):
        with TestClient(app) as client:
            desligado = client.get("/api/agents/daniel/painel").json()

    with _inventario({"daniel"}, set()):
        with TestClient(app) as client:
            casca_morta = client.get("/api/agents/daniel/painel").json()

    with _inventario({"daniel"}, {"daniel"}):
        with TestClient(app) as client:
            vivo = client.get("/api/agents/daniel/painel").json()

    assert desligado["vida"] == {"sessao": False, "processo": False}
    assert casca_morta["vida"] == {"sessao": True, "processo": False}
    assert vivo["vida"] == {"sessao": True, "processo": True}


def test_painel_com_tmux_ilegivel_preserva_os_controles(tmp_path: Path) -> None:
    """Falha de observação não pode virar "desligado".

    Um `list-panes` que não rodou trocaria os botões do Rica pelo Ligar no meio
    de um agente vivo — o mesmo motivo pelo qual o `list_session_inventory`
    propaga erro em vez de devolver conjunto vazio.
    """
    app = _build_app(tmp_path)
    with patch(
        "routers.agents.tmux_driver.list_session_inventory",
        new=AsyncMock(side_effect=agents_router.libtmux_exc.LibTmuxException("sem server")),
    ):
        with TestClient(app) as client:
            response = client.get("/api/agents/daniel/painel")

    assert response.status_code == 200
    assert response.json()["vida"] == {"sessao": True, "processo": True}



def _grava_linha_do_jsonl(db: GrupoBorgesDB, sessao: str) -> None:
    db._insert_task_event(
        "jsonl:user",
        None,
        "daniel",
        None,
        {
            "type": "user",
            "uuid": "u-pedido",
            "sessionId": sessao,
            "message": {"role": "user", "content": "qual o status?"},
        },
        None,
    )


def _eventos_de_interrupcao(db: GrupoBorgesDB) -> list[dict]:
    with db._connect() as conn:
        rows = conn.execute(
            "SELECT payload FROM task_events WHERE agent_slug = 'daniel' AND kind = 'jsonl:user'"
        ).fetchall()
    payloads = [json.loads(row["payload"]) for row in rows]
    return [p for p in payloads if p["message"]["content"] == "[Request interrupted by user]"]


@pytest.mark.parametrize("pedido_limpo", [True, False])
def test_interromper_que_limpou_o_pedido_fecha_o_turno_no_stream(
    tmp_path: Path, pedido_limpo: bool
) -> None:
    """Escape antes da primeira linha: o Claude Code não grava fim de turno no JSONL,
    e o stream seguiria "em voo" até outro turno terminar (página nova dizia "ocupado").
    Quando o freio limpou o pedido, o servidor grava a mesma marca que o CC grava numa
    interrupção comum — e o card sai de `trabalhando`."""
    app = _build_app(tmp_path)
    db = app.state.db
    _grava_linha_do_jsonl(db, "sessao-1")
    db._update_agent_lifecycle("daniel", status="trabalhando", detail="mensagem", event="jsonl:user")
    with patch(
        "routers.agents.tmux_driver.interrupt",
        new=AsyncMock(return_value={"parado": True, "pedido_limpo": pedido_limpo}),
    ):
        with TestClient(app) as client:
            response = client.post("/api/agents/daniel/interromper")

    assert response.status_code == 200
    assert response.json() == {"motor": "claude_code", "parado": True, "pedido_limpo": pedido_limpo}
    marcas = _eventos_de_interrupcao(db)
    assert len(marcas) == (1 if pedido_limpo else 0)
    if pedido_limpo:
        assert marcas[0]["sessionId"] == "sessao-1"
        assert marcas[0]["uuid"]
    with db._connect() as conn:
        row = conn.execute("SELECT lifecycle_status FROM agent_state WHERE slug = 'daniel'").fetchone()
    assert (row["lifecycle_status"] is None) is pedido_limpo


@pytest.mark.parametrize("registro", [True, False])
def test_relaunch_apos_resume_exige_registro_do_pid_atual(tmp_path, monkeypatch, registro):
    app = _build_app(tmp_path)
    viva = "bb7f4169-1111-4111-8111-111111111111"
    parada = "e9f0e1f6-1111-4111-8111-111111111111"
    app.state.db.latest_jsonl_session_id = AsyncMock(return_value=parada)
    pasta = tmp_path / ".claude/sessions"
    pasta.mkdir(parents=True)
    if registro:
        (pasta / "321.json").write_text(json.dumps({
            "pid": 321, "kind": "interactive", "cwd": "/tmp/daniel", "sessionId": viva,
        }))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(claude_runtime, "_pane_cache", {"daniel": ("daniel", time.monotonic() + 1.5, ())})
    with (
        patch.object(claude_runtime, "_find_pane_claudes", return_value=(321,)),
        patch.object(Path, "read_bytes", return_value=b""),
        patch.object(tmux_driver, "restart_claude_with_resume",
                     return_value={"attempted": True, "confirmed": True}) as restart,
        TestClient(app) as client,
    ):
        response = client.post("/api/agents/daniel/relaunch", json={"confirm": True})
    if registro:
        assert response.json()["session_id"] == viva
        restart.assert_awaited_once_with("daniel", "/tmp/daniel", "opus", viva)
    else:
        assert response.status_code == 409
        restart.assert_not_awaited()
    app.state.db.latest_jsonl_session_id.assert_not_awaited()


@pytest.mark.parametrize("fase", ["estacionando", "religando"])
def test_relaunch_recusa_troca_em_curso(tmp_path, fase):
    app = _build_app(tmp_path)
    with patch("routers.agents.operacao_conversa.estado", return_value=SimpleNamespace(fase=fase)), \
         patch("routers.agents.claude_runtime.current_session_id", return_value=None) as ler, \
         TestClient(app) as client:
        r = client.post("/api/agents/daniel/relaunch", json={"confirm": True})
    assert r.status_code == 409 and r.json()["detail"] == "operacao_em_curso"
    ler.assert_not_awaited()


def test_relaunch_reserva_agente_ate_confirmacao(tmp_path):
    op = agents_router.operacao_conversa

    bloqueado = False

    async def ler(*args, **kwargs):
        nonlocal bloqueado
        try:
            op.comecar("daniel")
        except op.OperacaoEmCurso:
            bloqueado = True
        return None

    with patch("routers.agents.claude_runtime.current_session_id", ler), TestClient(_build_app(tmp_path)) as client:
        try:
            r = client.post("/api/agents/daniel/relaunch", json={"confirm": True})
            assert bloqueado and r.json()["detail"] == "resume_session_not_found"
            op.comecar("daniel")
        finally:
            op.esquecer("daniel")


def _desligado():
    """O Ligar consulta o tmux real antes do boot; aqui o agente está fora do ar."""
    from unittest.mock import AsyncMock

    from services.tmux_driver import TmuxSessionInventory

    return patch(
        "routers.agents.tmux_driver.list_session_inventory",
        new=AsyncMock(return_value=TmuxSessionInventory(set(), set())),
    )
