"""A Tara no harness do Claude Code com backend Codex via proxy (06/09/2026).

Ela deixou de ser `cli_default: codex` e virou `model_family: codex-proxy`. O que
muda de comportamento — e por isso está coberto aqui:

- o carimbo `executor_kind` que sobrava no banco tinha de sair, senão o painel
  continuava tratando a Tara como Codex CLI mesmo com o yaml já mudado;
- a cota da assinatura ChatGPT passa a entrar por fora (`scripts/codex-cota`),
  porque o proxy descarta o frame `codex.rate_limits` antes do cliente;
- o `/relaunch` pode delegar ao lançador local, que monta o ambiente do motor.
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.store import GrupoBorgesDB
from routers import agents as agents_router
from services import codex_reader, tmux_driver


TARA_PROXY = {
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

# Corpo real de `GET chatgpt.com/backend-api/wham/usage`, medido em 06/09/2026.
# `email`/`user_id` ficam aqui de propósito: o teste que importa é o que prova
# que eles NÃO atravessam pro banco.
WHAM_USAGE_VIVO = {
    "user_id": "user-exemplo",
    "account_id": "",
    "email": "conta@exemplo.com",
    "plan_type": "prolite",
    "rate_limit": {
        "allowed": True,
        "limit_reached": False,
        "primary_window": {
            "used_percent": 39,
            "limit_window_seconds": 604800,
            "reset_after_seconds": 555195,
            "reset_at": 1789262742,
        },
        "secondary_window": None,
    },
    "code_review_rate_limit": None,
    "additional_rate_limits": [],
}


def _build_app(tmp_path: Path) -> FastAPI:
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([DANIEL, TARA_PROXY])
    app = FastAPI()
    app.state.db = db
    app.state.agents_config = {"agents": [DANIEL, TARA_PROXY]}
    app.include_router(agents_router.router, prefix="/api/agents")
    return app


def _insert_session_event(db: GrupoBorgesDB, session_id: str, agent_slug: str = "tara") -> None:
    db._insert_task_event(
        "jsonl:assistant",
        task_id=None,
        agent_slug=agent_slug,
        instance_id=None,
        payload={"uuid": f"uuid-{session_id}", "sessionId": session_id},
        raw_jsonl=None,
    )


# --------------------------------------------------------------------------
# normalize_wham_usage_payload
# --------------------------------------------------------------------------


def test_wham_usage_vira_o_formato_que_o_painel_ja_lia() -> None:
    """Três nomes mudam entre as pontas — e são só esses três."""
    saida = codex_reader.normalize_wham_usage_payload(WHAM_USAGE_VIVO, observed_at=1788710000)

    assert saida is not None
    assert saida["source"] == "codex.event_msg.token_count"
    assert saida["observed_at"] == 1788710000
    assert saida["rate_limits"]["primary"] == {
        "used_percent": 39,
        # 604800s / 60 — é por `window_minutes` que o painel separa 5h de 7 dias.
        "window_minutes": 10080,
        # `reset_at` no endpoint, `resets_at` no painel.
        "resets_at": 1789262742,
    }


def test_wham_usage_nao_carrega_email_nem_user_id() -> None:
    """O que sai daqui vai pro banco do cockpit — dado de conta não vai junto."""
    saida = codex_reader.normalize_wham_usage_payload(WHAM_USAGE_VIVO, observed_at=1)

    serializado = json.dumps(saida)
    assert "conta@exemplo.com" not in serializado
    assert "user-exemplo" not in serializado
    assert "prolite" not in serializado


def test_wham_usage_sem_rate_limit_devolve_none() -> None:
    """Resposta de erro do endpoint (HTML, 403 travestido) não vira cota vazia."""
    assert codex_reader.normalize_wham_usage_payload({"detail": "erro"}, observed_at=1) is None
    assert codex_reader.normalize_wham_usage_payload(
        {"rate_limit": {"primary_window": None, "secondary_window": None}}, observed_at=1
    ) is None


def test_wham_usage_recusa_used_percent_que_nao_e_numero() -> None:
    """Era o único campo copiado cru — os outros dois já passavam por `_int_or_none`.

    Com `extra="allow"` no corpo do POST e sem limite de tamanho, um
    `used_percent` de 10 MB de texto era serializado inteiro pro
    `agent_state.token_usage_json` e voltava em todo `/painel`. Na leitura o
    painel rejeitava e mostrava "sem leitura" — honesto —, mas o banco já tinha
    engordado. O gatilho realista não é ataque: é o `wham/usage` mudar de forma.
    """
    entulho = {
        "rate_limit": {
            "primary_window": {
                "used_percent": "x" * 10_000,
                "limit_window_seconds": 604800,
            },
            "secondary_window": None,
        }
    }

    assert codex_reader.normalize_wham_usage_payload(entulho, observed_at=1) is None


def test_wham_usage_aceita_percentual_fracionado() -> None:
    """Recusar o que não é número não pode recusar número legítimo: o endpoint
    já devolveu inteiro, mas nada promete que seguirá assim."""
    saida = codex_reader.normalize_wham_usage_payload(
        {
            "rate_limit": {
                "primary_window": {"used_percent": 39.5, "limit_window_seconds": 604800},
                "secondary_window": None,
            }
        },
        observed_at=1,
    )

    assert saida is not None
    assert saida["rate_limits"]["primary"]["used_percent"] == 39.5


def test_quota_snapshot_nao_engorda_o_banco_com_used_percent_de_texto(tmp_path: Path) -> None:
    """A porta recusa antes de gravar — o banco não vê o entulho."""
    app = _build_app(tmp_path)
    client = TestClient(app)

    resposta = client.post(
        "/api/agents/tara/quota-snapshot",
        json={
            "rate_limit": {
                "primary_window": {
                    "used_percent": "y" * 10_000,
                    "limit_window_seconds": 604800,
                },
                "secondary_window": None,
            }
        },
    )

    assert resposta.status_code == 422
    assert app.state.db._get_agent("tara")["token_usage_json"] is None


# --------------------------------------------------------------------------
# executor_kind: o yaml é a fonte
# --------------------------------------------------------------------------


def test_quota_snapshot_chega_ao_painel_com_o_residuo_limpo(tmp_path: Path) -> None:
    """O caminho inteiro: yaml migrado, snapshot publicado, painel mostrando."""
    app = _build_app(tmp_path)
    client = TestClient(app)
    client.post("/api/agents/tara/quota-snapshot", json=WHAM_USAGE_VIVO)

    quotas = client.get("/api/agents/tara/painel").json()["quotas"]

    assert quotas["status"] == "available"
    assert quotas["seven_day"]["used_percentage"] == 39


# --------------------------------------------------------------------------
# POST /quota-snapshot
# --------------------------------------------------------------------------


def test_quota_snapshot_grava_e_o_painel_mostra(tmp_path: Path) -> None:
    app = _build_app(tmp_path)
    client = TestClient(app)

    resposta = client.post("/api/agents/tara/quota-snapshot", json=WHAM_USAGE_VIVO)
    assert resposta.status_code == 200
    assert resposta.json()["slug"] == "tara"

    gravado = json.loads(app.state.db._get_agent("tara")["token_usage_json"])
    assert gravado["rate_limits"]["primary"]["used_percent"] == 39
    assert "conta@exemplo.com" not in json.dumps(gravado)


def test_quota_snapshot_recusa_agente_de_outra_familia(tmp_path: Path) -> None:
    """Cota errada no painel é pior que cota ausente: seria a conta de outrem."""
    client = TestClient(_build_app(tmp_path))

    resposta = client.post("/api/agents/daniel/quota-snapshot", json=WHAM_USAGE_VIVO)

    assert resposta.status_code == 409
    assert resposta.json()["detail"] == "quota_snapshot_somente_codex_proxy"


def test_quota_snapshot_recusa_corpo_sem_rate_limit(tmp_path: Path) -> None:
    client = TestClient(_build_app(tmp_path))

    resposta = client.post("/api/agents/tara/quota-snapshot", json={"detail": "nope"})

    assert resposta.status_code == 422
    assert resposta.json()["detail"] == "quota_snapshot_sem_rate_limit"


# --------------------------------------------------------------------------
# /relaunch
# --------------------------------------------------------------------------


def test_relaunch_recusa_codex_proxy(tmp_path: Path) -> None:
    """O relaunch remonta o comando DENTRO da API — e o env da Tara não cabe lá.

    Eu tinha aberto este guard achando que ela era "uma sessão CC comum". Não é:
    `_swap_window_and_launch` abre window nova e repõe só `_PRESERVED_ENV_VARS`.
    Fora dessa lista ficam o `ANTHROPIC_AUTH_TOKEN`, o teto de 272k da assinatura
    ChatGPT e — pior — as credenciais dos 6 MCPs, que no boot vêm de um
    `set -a; . $envf` no shell do pane e não sobrevivem à troca de window.

    Quem sabe montar esse ambiente é o `subir-frota.sh`, e o docstring do
    `/ligar` já diz por que ele é a fonte única. Então o caminho da Tara é
    Desligar + Ligar, que passa por lá; o `--resume` fica para quem o env cabe
    em quatro variáveis.
    """
    client = TestClient(_build_app(tmp_path))

    resposta = client.post("/api/agents/tara/relaunch", json={"confirm": True})

    assert resposta.status_code == 409
    assert resposta.json()["detail"] == "relaunch_requer_backend_anthropic_nativo"


def test_painel_da_tara_nao_manda_o_botao_relancar(tmp_path: Path) -> None:
    """A recusa acima só chegava DEPOIS do clique — e o clique é o que mata o pane.

    Nenhuma pista do payload distinguia a Tara de um agente Anthropic: ela É
    Claude Code, então `codex_native` vem ausente e `sandbox` também, que são
    as duas coisas em que o front se apoiava para esconder o botão.
    """
    client = TestClient(_build_app(tmp_path))

    corpo = client.get("/api/agents/tara/painel").json()

    assert corpo["relaunch_suportado"] is False


def test_painel_de_agente_anthropic_mantem_o_botao_relancar(tmp_path: Path) -> None:
    """A trava é de família, não faxina geral — quem o relaunch atende segue com ele."""
    client = TestClient(_build_app(tmp_path))

    corpo = client.get("/api/agents/daniel/painel").json()

    assert corpo["relaunch_suportado"] is True


@pytest.mark.parametrize(("familia", "modelo"), [
    ("codex-proxy", "gpt-5.6-sol[1m]"),
    ("opencode", "deepseek-v4.1-flash[1m]"),
])
def test_relaunch_local_usa_o_card_do_lancador(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, catalogo_fixo: None,
    familia: str, modelo: str,
) -> None:
    monkeypatch.setenv("COCKPIT_LANCADOR", "/bin/true")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(tmux_driver, "_REPOS_ROOT", tmp_path)
    workspace = tmp_path / "tara"
    app = _build_app(tmp_path)
    app.state.db._sync_agents([DANIEL, {
        **TARA_PROXY, "workspace_path": str(workspace), "model_family": familia, "model_default": modelo,
    }])
    client = TestClient(app)
    assert client.get("/api/agents/tara/painel").json()["relaunch_suportado"] is True

    session_id = "11111111-1111-4111-8111-111111111111"
    resume_jsonl = tmux_driver._claude_resume_jsonl_path(workspace, session_id)
    with (
        patch("services.claude_runtime.read_runtime", return_value=None),
        patch.object(app.state.db, "latest_jsonl_session_id", return_value=session_id),
        patch.object(tmux_driver, "_local_launch_sync", return_value={"attempted": True, "confirmed": True}) as launch,
    ):
        resposta = client.post("/api/agents/tara/relaunch", json={"confirm": True})
        assert resposta.status_code == 409
        assert "não pertence ao workspace atual" in resposta.json()["detail"]
        launch.assert_not_called()

        resume_jsonl.parent.mkdir(parents=True)
        resume_jsonl.write_text('{"type":"user","message":{"content":"texto da conversa que será retomada"}}\n')
        resposta = client.post("/api/agents/tara/relaunch", json={"confirm": True})

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["session_id"] == session_id
    assert resposta.json()["tmux_delivered"] is True
    launch.assert_called_once_with("tara", "relancar", session_id)


@pytest.mark.parametrize(("workspace", "session_id", "erro"), [
    ("../fora", "11111111-1111-4111-8111-111111111111", "workspace_path fora de"),
    ("tara", "../conversa", "session_id inválido"),
])
def test_relaunch_local_valida_workspace_e_id(tmp_path, monkeypatch, workspace, session_id, erro) -> None:
    monkeypatch.setenv("COCKPIT_LANCADOR", "/bin/true")
    monkeypatch.setattr(tmux_driver, "_REPOS_ROOT", tmp_path)
    with patch.object(tmux_driver, "_local_launch_sync") as launch, pytest.raises(ValueError, match=erro):
        tmux_driver._restart_claude_with_resume_sync("tara", str(tmp_path / workspace), "gpt-5.6-sol[1m]", session_id)
    launch.assert_not_called()


def test_sync_limpa_state_model_de_quem_virou_codex_proxy(tmp_path: Path) -> None:
    """Terceiro resíduo do Codex CLI no `agent_state`, irmão dos dois de cima.

    O slug persistido era `codex-gpt-5-6-sol` — id do catálogo do CLI, escrito
    pelo `POST /model` de quando ela era Codex. Enquanto ficava,
    `_build_painel_contexto` caía nele sempre que a statusline do CC faltasse, e
    o `/api/fleet` publicava o slug morto no card. Sai o resíduo, não o campo:
    a régua é o formato do rail.
    """
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([TARA_PROXY])
    with db._connect() as conn, conn:
        conn.execute(
            "UPDATE agent_state SET model = ? WHERE slug = ?",
            ("codex-gpt-5-6-sol", "tara"),
        )
    assert db._get_agent("tara")["state_model"] == "codex-gpt-5-6-sol"

    db._sync_agents([TARA_PROXY])

    assert db._get_agent("tara")["state_model"] is None


def test_sync_preserva_a_escolha_feita_no_painel(tmp_path: Path) -> None:
    """Id do rail é escolha viva do Rica — o sync do yaml não pode desfazê-la.

    Sem esta metade, cada `_sync_agents` (roda no boot da API) devolvia a Tara
    ao `model_default` e o painel esquecia a troca sem dizer nada.
    """
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([TARA_PROXY])
    with db._connect() as conn, conn:
        conn.execute(
            "UPDATE agent_state SET model = ? WHERE slug = ?",
            ("gpt-5.6-terra[1m]", "tara"),
        )

    db._sync_agents([TARA_PROXY])

    assert db._get_agent("tara")["state_model"] == "gpt-5.6-terra[1m]"


def test_sync_nao_mexe_no_state_model_de_familia_anthropic(tmp_path: Path) -> None:
    """O `/model` do painel é legítimo fora do `codex-proxy` — não é faxina geral."""
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents([DANIEL])
    with db._connect() as conn, conn:
        conn.execute("UPDATE agent_state SET model = ? WHERE slug = ?", ("sonnet", "daniel"))

    db._sync_agents([DANIEL])

    assert db._get_agent("daniel")["state_model"] == "sonnet"


# --------------------------------------------------------------------------
# /model: oferece o catálogo, grava, e NÃO fala com a sessão viva
# --------------------------------------------------------------------------

CATALOGO = ("gpt-5.6-sol[1m]", "gpt-5.6-terra[1m]", "gpt-5.6-luna-fast[1m]")


@pytest.fixture
def catalogo_fixo(monkeypatch: pytest.MonkeyPatch) -> None:
    """O catálogo real sai de um subprocess; aqui o que importa é o contrato."""
    monkeypatch.setattr(agents_router.proxy_catalog, "listar_modelos", lambda **_: CATALOGO)


def test_painel_oferece_o_catalogo_do_rail(tmp_path: Path, catalogo_fixo: None) -> None:
    """O seletor volta — o que a medição de 06/09 condena é o `/model`, não a lista.

    `runtime_switch=False` é o que separa os dois: a pele lê esse campo para não
    ler `tmux_delivered: false` como falha de entrega.
    """
    client = TestClient(_build_app(tmp_path))

    corpo = client.get("/api/agents/tara/painel").json()

    assert corpo["model"]["allowed"] == list(CATALOGO)
    assert corpo["model"]["value"] == "gpt-5.6-sol[1m]"
    assert corpo["model"]["source"] == "agent.model_default"
    assert corpo["model"]["runtime_switch"] is False


def test_painel_com_lancador_local_oferece_as_tres_familias(
    tmp_path: Path, catalogo_fixo: None, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COCKPIT_LANCADOR", "/bin/true")
    client = TestClient(_build_app(tmp_path))

    corpo = client.get("/api/agents/tara/painel").json()

    assert set(corpo["catalogo"]) == {"anthropic", "opencode", "codex-proxy"}


def test_painel_sem_catalogo_nao_promete_seletor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sem catálogo, nem a seleção nem as opções podem ser comprovadas."""
    monkeypatch.setattr(agents_router.proxy_catalog, "listar_modelos", lambda **_: ())
    client = TestClient(_build_app(tmp_path))

    corpo = client.get("/api/agents/tara/painel").json()

    assert corpo["model"]["allowed"] == []
    assert corpo["model"]["value"] is None
    assert corpo["model"]["session_may_diverge"] is True


def test_post_model_grava_sem_tocar_na_sessao(tmp_path: Path, catalogo_fixo: None) -> None:
    """A escolha vale no próximo boot: quem exporta `ANTHROPIC_MODEL` é o script.

    Medido em 06/09: um `/model` na sessão viva grava o campo `model` no
    `~/.claude/settings.json` GLOBAL e trocaria o padrão da frota inteira. Por
    isso `tmux_delivered` é False aqui — não houve tmux, e isso não é falha.
    """
    app = _build_app(tmp_path)
    client = TestClient(app)

    resposta = client.post("/api/agents/tara/model", json={"model": "gpt-5.6-terra[1m]"})

    assert resposta.status_code == 200
    assert resposta.json() == {
        "tmux_delivered": False,
        "state_persisted": True,
        "confirmed": False,
        "runtime_switch": False,
        "model": "gpt-5.6-terra[1m]",
    }
    assert app.state.db._get_agent("tara")["state_model"] == "gpt-5.6-terra[1m]"


def test_post_model_recusa_id_fora_do_catalogo(tmp_path: Path, catalogo_fixo: None) -> None:
    """`opus` é alias que o rail aceita e mapeia pro backend Codex.

    Deixar passar faria o painel anunciar "Opus 5" sobre um motor GPT — e o
    boot exportaria um `ANTHROPIC_MODEL` que não é o que o cartão diz.
    """
    client = TestClient(_build_app(tmp_path))

    resposta = client.post("/api/agents/tara/model", json={"model": "opus"})

    assert resposta.status_code == 422
    assert resposta.json()["detail"] == "model_not_allowed_for_codex_proxy"


def test_patch_effort_da_tara_persiste_para_o_proximo_boot(tmp_path: Path) -> None:
    """O `/effort` vivo não sobrevive ao restart — quem o repõe é o boot.

    O `subir-frota.sh` lê `codex_reasoning_effort` do `GET /api/agents/tara` e
    só então exporta `CLAUDE_CODE_EFFORT_LEVEL`. A coluna existia na tabela
    desde o tempo do Codex CLI, mas nenhum caminho a escrevia e o SELECT do
    endpoint não a devolvia: o boot lia vazio, logava "effort do cockpit
    indisponível" e a sessão nascia no `effortLevel` global da frota.

    Medido em 07/09: troquei a Tara pra `max`, o painel confirmou ao vivo, ela
    reiniciou pelo modelo — e voltou no esforço de antes.

    E é persist-only, sem tocar no tmux, por escolha do Rica no mesmo dia
    ("mantenha o máximo no boot"). Os dois mecanismos são exclusivos: com a env
    exportada, o CC recusa o slash ("CLAUDE_CODE_EFFORT_LEVEL=xhigh overrides
    effort this session"), e `max` nunca fica salvo por conta própria. Mandar o
    slash mesmo assim só produzia um `confirmed: false` que o painel pollava por
    60s sem nunca convergir.
    """
    app = _build_app(tmp_path)

    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ) as send, patch("routers.agents.tmux_driver.press_enter", return_value=True):
        with TestClient(app) as client:
            resposta = client.patch("/api/agents/tara/effort", json={"effort": "max"})

    assert resposta.status_code == 200
    corpo = resposta.json()
    assert corpo["source"] == "agent_state.codex_reasoning_effort"
    assert corpo["written"] is True
    assert corpo["session_may_diverge"] is True
    # Contrato enxuto: sem estes campos o `motor.ts` já
    # classifica como "aplicado" e fecha o menu, sem poll de convergência.
    assert "tmux_delivered" not in corpo
    assert "confirmed" not in corpo
    send.assert_not_called()
    # A ponta que o boot lê — e é o `GET /api/agents/{slug}`, não a coluna crua:
    # o campo faltava no SELECT, então gravar sem devolver não consertaria nada.
    assert app.state.db._get_agent("tara")["codex_reasoning_effort"] == "max"


def test_painel_da_tara_mostra_o_vivo_com_o_pedido_ao_lado(tmp_path: Path) -> None:
    """Servir o pedido esconderia o boot que nasceu no default — e servir só o
    vivo faria a escolha do Rica parecer que não pegou.

    Desenho do `requested`, pela razão de sempre: aqui o esforço
    entra por `CLAUDE_CODE_EFFORT_LEVEL` no boot, então entre a escolha e o
    próximo restart os dois valores são legitimamente diferentes.
    """
    app = _build_app(tmp_path)
    session_id = f"tara-effort-painel-{int(time.time())}"
    _insert_session_event(app.state.db, session_id)
    status_path = Path(f"/tmp/cc-status-{session_id}.json")
    status_path.write_text(
        json.dumps({
            "updated_at": int(time.time()),
            "model": {"id": "gpt-6-astra[1m]"},
            "effort": {"level": "xhigh"},
        }),
        encoding="utf-8",
    )

    try:
        with TestClient(app) as client:
            client.patch("/api/agents/tara/effort", json={"effort": "max"})
            painel = client.get("/api/agents/tara/painel").json()
    finally:
        status_path.unlink(missing_ok=True)

    assert painel["effort"]["value"] == "xhigh"
    assert painel["effort"]["requested"] == "max"


def test_patch_effort_fora_do_codex_proxy_nao_grava_campo_do_codex(tmp_path: Path) -> None:
    """Agente Anthropic não tem boot que leia isso — gravar seria dado inerte."""
    app = _build_app(tmp_path)

    with patch(
        "routers.agents.tmux_driver.send_message", return_value=tmux_driver.DELIVERED
    ), patch("routers.agents.tmux_driver.press_enter", return_value=True):
        with TestClient(app) as client:
            resposta = client.patch("/api/agents/daniel/effort", json={"effort": "max"})

    assert resposta.status_code == 200
    assert app.state.db._get_agent("daniel")["codex_reasoning_effort"] is None
