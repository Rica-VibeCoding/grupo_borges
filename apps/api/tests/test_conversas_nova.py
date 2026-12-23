# ruff: noqa: F811 — `bancada` vem importada da F2 e entra como parâmetro
"""F5 de `docs/conversas/PLANO.md` — estacionar, Nova conversa e `/operacao`.

Mesma bancada da F2, com dois falsos:

- **tmux falso**: um agente de mentira que recebe os envios. Ao ler o pedido
  de estacionar, ele fica ocupado, chama o `POST /estacionar` de verdade (pela
  mesma app, no mesmo loop) e fica ocioso. O `/clear` troca a conversa atual.
- **relógio falso**: `operacao.relogio`/`dormir` andam sozinhos — o prazo de
  60 s do estacionar passa em menos de um segundo.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import httpx
import pytest
from test_conversas_lista import (  # noqa: F401 — `bancada` é fixture
    ID_CUSTOM,
    ID_NOME,
    bancada,
)

from routers import conversas as conversas_router
from services import claude_runtime, tmux_driver, troca_claude
from services import conversas as conversas_service
from services import operacao_conversa as operacao

ID_NOVA = "77777777-7777-4777-8777-777777777777"
ID_TERCEIRA = "88888888-8888-4888-8888-888888888888"


class AgenteFalso:
    """O pane do Pavan: guarda o que recebeu e reage como o CC reagiria."""

    def __init__(self, bancada, cliente: httpx.AsyncClient) -> None:
        self.bancada = bancada
        self.cliente = cliente
        self.enviados: list[str] = []
        self.limpar_campo: list[bool] = []
        self.ocupado = False
        self.interrupcoes = 0
        #: `None` = não responde ao pedido de estacionar (agente mudo).
        self.resposta: dict | None = {"titulo": "Feed enxuto", "nota": "parou no teste"}
        #: Passos do relógio que o agente leva até chamar a rota.
        self.demora = 3
        self.conversa_ao_estacionar: str | None = None
        #: Fica ocupado depois de estacionar (turno que não acaba).
        self.preso = False
        self.recusa: str | None = None
        #: Prefixo cujo envio volta `uncertain` — mas chega ao agente.
        self.incerto: str | None = None
        self.motivo_incerto = "envio_nao_confirmado"
        #: O `/clear` cria o JSONL da conversa nova.
        self.clear_pega = True
        self.passos: list[str] = []
        #: O processo vivo diz qual é a sessão? Sem isso o cockpit pede a nota a ela.
        self.confirma = True

    async def send_message(self, sessao: str, texto: str, *, limpar_campo: bool = False):
        assert sessao == "pavan"
        self.limpar_campo.append(limpar_campo)
        if self.recusa and texto.startswith(self.recusa):
            return tmux_driver.DeliveryResult(outcome="refused", reason="pane_incompativel")
        self.enviados.append(texto)
        if texto.startswith("[cockpit]"):
            self.passos.append(f"pedido:{operacao.estado('pavan').fase}")
            asyncio.get_running_loop().create_task(self._estacionar())
        elif texto.startswith("/clear"):
            assert not self.ocupado, "/clear mandado com o agente no meio do turno"
            self.passos.append(f"clear:{operacao.estado('pavan').fase}")
            if self.clear_pega:
                self.conversa_no_pane(ID_NOVA)
                (self.bancada.pasta / f"{ID_NOVA}.jsonl").write_text("")
        if self.incerto and texto.startswith(self.incerto):
            return tmux_driver.DeliveryResult(outcome="uncertain", reason=self.motivo_incerto)
        return tmux_driver.DELIVERED

    async def _estacionar(self) -> None:
        self.ocupado = True
        if self.resposta is None:
            return  # ocupado e calado: o cockpit vai ter de interromper
        for _ in range(self.demora):
            await operacao.dormir(operacao.PASSO_S)
        if self.conversa_ao_estacionar is not None:
            self.conversa_no_pane(self.conversa_ao_estacionar)
        r = await self.cliente.post("/api/agents/pavan/conversas/estacionar", json=self.resposta)
        assert r.status_code == 200, r.text
        await operacao.dormir(operacao.PASSO_S)
        self.ocupado = self.preso

    def conversa_no_pane(self, sid: str | None) -> None:
        if not self.confirma:
            self.bancada.atuais["pavan"] = sid
            sid = None
        self.bancada.processos["pavan"] = claude_runtime.ClaudeRuntime(sid, None)

    async def interrupt(self, sessao: str) -> dict:
        self.interrupcoes += 1
        self.ocupado = False
        return {"parado": True, "pedido_limpo": False}


@pytest.fixture
async def palco(bancada, monkeypatch):
    operacao.esquecer("pavan")
    monkeypatch.setattr(troca_claude, "create_subprocess_exec", AsyncMock(side_effect=FileNotFoundError))
    relogio = SimpleNamespace(t=0.0)

    async def dormir(segundos: float) -> None:
        # Um tiquinho de tempo real por passo: a chamada HTTP do agente falso
        # atravessa a app no mesmo loop e precisa de várias voltas dele.
        relogio.t += segundos
        await asyncio.sleep(0.005)

    monkeypatch.setattr(operacao, "relogio", lambda: relogio.t)
    monkeypatch.setattr(operacao, "dormir", dormir)
    bancada.atuais["pavan"] = ID_CUSTOM

    transporte = httpx.ASGITransport(app=bancada.app)
    async with httpx.AsyncClient(transport=transporte, base_url="http://cockpit") as cliente:
        agente = AgenteFalso(bancada, cliente)
        agente.conversa_no_pane(ID_CUSTOM)
        monkeypatch.setattr(tmux_driver, "send_message", agente.send_message)
        monkeypatch.setattr(tmux_driver, "interrupt", agente.interrupt)
        monkeypatch.setattr(conversas_router, "_esta_ocupado", lambda _a: agente.ocupado)
        yield SimpleNamespace(cliente=cliente, agente=agente, relogio=relogio, bancada=bancada)
    operacao.esquecer("pavan")


@pytest.fixture
def sem_confirmacao(palco):
    palco.agente.confirma = False
    palco.agente.conversa_no_pane(ID_CUSTOM)


def _meta(bancada, session_id: str) -> tuple | None:
    with sqlite3.connect(bancada.db.db_path) as conn:
        return conn.execute(
            "SELECT titulo, nota, estacionada_em IS NOT NULL FROM conversa_meta "
            "WHERE slug = 'pavan' AND session_id = ?",
            (session_id,),
        ).fetchone()


# ---------- POST /estacionar ----------


async def test_estacionar_grava_na_conversa_atual_e_preserva_a_estrela(palco) -> None:
    c = palco.cliente
    await c.post(f"/api/agents/pavan/conversas/{ID_CUSTOM}/estrela", json={"valor": True})
    r = await c.post(
        "/api/agents/pavan/conversas/estacionar",
        json={"titulo": "  Feed\nenxuto ", "nota": "parou no teste;\nfalta o build"},
    )
    assert r.status_code == 200
    assert r.json() == {"id": ID_CUSTOM, "titulo": "Feed enxuto",
                        "nota": "parou no teste; falta o build"}
    assert _meta(palco.bancada, ID_CUSTOM) == ("Feed enxuto", "parou no teste; falta o build", 1)
    item = next(
        i for i in (await c.get("/api/agents/pavan/conversas")).json()["conversas"]
        if i["id"] == ID_CUSTOM
    )
    assert (item["titulo"], item["titulo_origem"], item["estrela"]) == (
        "Feed enxuto", "estacionada", True,
    )


async def test_estacionar_sem_conversa_atual_e_409(palco) -> None:
    palco.agente.conversa_no_pane(None)
    palco.bancada.atuais["pavan"] = None
    r = await palco.cliente.post(
        "/api/agents/pavan/conversas/estacionar", json={"titulo": "x", "nota": "y"}
    )
    assert r.status_code == 409


async def test_estacionar_titulo_so_de_espaco_e_422(palco) -> None:
    r = await palco.cliente.post(
        "/api/agents/pavan/conversas/estacionar", json={"titulo": " \n\t "}
    )
    assert r.status_code == 422


# ---------- POST /nova ----------


@pytest.mark.usefixtures("sem_confirmacao")
async def test_nova_com_agente_ocioso_estaciona_limpa_e_renomeia(palco) -> None:
    c, agente = palco.cliente, palco.agente
    assert (await c.get("/api/agents/pavan/conversas/operacao")).json()["fase"] is None

    r = await c.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    corpo = r.json()
    assert (corpo["fase"], corpo["titulo"], corpo["nota"]) == ("pronta", "Feed enxuto", True)

    pedido, clear, rename = agente.enviados
    assert agente.limpar_campo == [True, True, True]
    assert pedido.startswith("[cockpit]")
    assert "GB_API_URL=http://127.0.0.1:" in pedido and "scripts/estacionar.sh pavan " in pedido
    assert "\n" not in pedido
    # `/clear` puro: com o título, o CC o grava na conversa nova e o agente o
    # lê como pedido (F11). A nova recebe o nome do agente.
    assert clear == "/clear"
    assert rename == "/rename José Pavan"
    assert agente.passos == ["pedido:estacionando", "clear:religando"]
    assert agente.interrupcoes == 0
    assert _meta(palco.bancada, ID_CUSTOM)[:2] == ("Feed enxuto", "parou no teste")

    op = (await c.get("/api/agents/pavan/conversas/operacao")).json()
    assert op["fase"] == "pronta" and isinstance(op["desde"], int)


async def test_conversas_nova_funciona_com_registro_ilegivel_antes_e_depois_do_clear(
    palco, monkeypatch,
) -> None:
    monkeypatch.setattr(palco.agente, "conversa_no_pane", lambda _: None)
    palco.bancada.processos["pavan"] = claude_runtime.ClaudeRuntime(None, None)

    resposta = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})

    assert resposta.status_code == 200, resposta.text
    assert resposta.json()["fase"] == "pronta"
    assert palco.agente.enviados[-2:] == ["/clear", "/rename José Pavan"]
    assert operacao.corrigir_atual("pavan", ID_CUSTOM) == ID_NOVA


@pytest.mark.usefixtures("sem_confirmacao")
async def test_nova_com_atual_corrigida_ao_estacionar_nao_espera_o_prazo(palco) -> None:
    palco.agente.conversa_no_pane(ID_NOME)
    palco.agente.conversa_ao_estacionar = ID_CUSTOM

    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})

    assert r.status_code == 200, r.text
    assert _meta(palco.bancada, ID_CUSTOM) == ("Feed enxuto", "parou no teste", 1)
    assert _meta(palco.bancada, ID_NOME) is None
    assert palco.relogio.t < operacao.PRAZO_ESTACIONAR_S
    assert (r.json()["fase"], r.json()["nota"]) == ("pronta", True)
    assert operacao.estado("pavan").aguardando is None
    assert operacao.deixadas("pavan") == {ID_CUSTOM}
    assert await palco.bancada.db.anterior_do_agente("pavan") == ID_CUSTOM
    troca, = operacao.trocas_desde("pavan", 0)[0]
    assert (troca["de"], troca["session_id"], troca["de_titulo"]) == (
        ID_CUSTOM, ID_NOVA, "Feed enxuto",
    )


async def test_nova_com_agente_ocupado_e_409_sem_mandar_nada(palco) -> None:
    palco.agente.ocupado = True
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={"forcar": False})
    assert (r.status_code, r.json()["detail"]) == (409, "ocupado")
    assert palco.agente.enviados == []
    assert operacao.estado("pavan") is None


async def test_nova_forcar_interrompe_e_segue_sem_nota_com_titulo_de_queda(palco) -> None:
    palco.agente.ocupado = True
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={"forcar": True})
    assert r.status_code == 200, r.text
    assert (r.json()["nota"], r.json()["titulo"]) == (False, "sonda-titulo")
    assert palco.agente.interrupcoes == 1
    # Nada de pedido de estacionar: direto ao /clear; o título de queda só na resposta.
    assert palco.agente.enviados == ["/clear", "/rename José Pavan"]
    assert _meta(palco.bancada, ID_CUSTOM) is None


@pytest.mark.usefixtures("sem_confirmacao")
async def test_nova_agente_que_nao_responde_segue_com_titulo_de_queda(palco) -> None:
    palco.agente.resposta = None
    palco.agente.conversa_no_pane(ID_NOME)  # custom-title = nome do agente → cai para o ai-title
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    assert (r.json()["nota"], r.json()["titulo"]) == (False, "Palavra-senha da sonda")
    # Esperou o prazo inteiro do estacionar, no relógio falso.
    assert palco.relogio.t >= operacao.PRAZO_ESTACIONAR_S
    # Ficou ocupado com o pedido e calado: interrompido antes do /clear.
    assert palco.agente.interrupcoes == 1
    assert palco.agente.enviados[1:] == ["/clear", "/rename José Pavan"]


@pytest.mark.usefixtures("sem_confirmacao")
async def test_nova_turno_que_nao_fecha_depois_de_estacionar_e_interrompido(palco) -> None:
    palco.agente.preso = True
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200 and r.json()["nota"] is True
    assert palco.agente.interrupcoes == 1
    assert palco.agente.enviados[1] == "/clear"


@pytest.mark.usefixtures("sem_confirmacao")
@pytest.mark.parametrize(
    ("titulo", "esperado"),
    [
        ('Deploy "verde" do feed', 'Deploy "verde" do feed'),
        ("Revisão da gaveta — ação", "Revisão da gaveta — ação"),
        ("linha um\nlinha dois\r\n", "linha um linha dois"),
        ("tab\tno\x1b[31mmeio", "tab no [31mmeio"),
    ],
)
async def test_titulo_fica_numa_linha_so_e_nao_vai_no_clear(
    palco, titulo: str, esperado: str
) -> None:
    palco.agente.resposta = {"titulo": titulo, "nota": "n"}
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    assert palco.agente.enviados[1] == "/clear"
    assert _meta(palco.bancada, ID_CUSTOM)[0] == esperado


@pytest.mark.usefixtures("sem_confirmacao")
async def test_segunda_operacao_com_uma_em_curso_e_409(palco) -> None:
    palco.agente.demora = 20
    c = palco.cliente
    primeira = asyncio.create_task(c.post("/api/agents/pavan/conversas/nova", json={}))
    while not palco.agente.enviados:  # noqa: ASYNC110 — o falso não tem evento
        await asyncio.sleep(0)
    op = (await c.get("/api/agents/pavan/conversas/operacao")).json()
    assert op["fase"] == "estacionando"
    segunda = await c.post("/api/agents/pavan/conversas/nova", json={"forcar": True})
    assert (segunda.status_code, segunda.json()["detail"]) == (409, "operacao_em_curso")
    assert (await primeira).status_code == 200
    # Terminada a primeira, a próxima entra.
    palco.agente.conversa_no_pane(ID_CUSTOM)
    (palco.bancada.pasta / f"{ID_NOVA}.jsonl").unlink()
    assert (await c.post("/api/agents/pavan/conversas/nova", json={})).status_code == 200


async def test_clear_recusado_vira_fase_erro_legivel(palco) -> None:
    palco.agente.recusa = "/clear"
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 502
    assert r.json()["fase"] == "erro" and "/clear não chegou" in r.json()["detalhe"]
    op = (await palco.cliente.get("/api/agents/pavan/conversas/operacao")).json()
    assert op["fase"] == "erro"
    # Erro não prende: a próxima tentativa entra.
    palco.agente.recusa = None
    palco.agente.conversa_no_pane(ID_CUSTOM)
    (palco.bancada.pasta / f"{ID_NOVA}.jsonl").unlink(missing_ok=True)
    de_novo = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert de_novo.status_code == 200


@pytest.mark.usefixtures("sem_confirmacao")
@pytest.mark.parametrize("motivo", ["envio_nao_confirmado", "envio_incerto"])
async def test_clear_incerto_com_conversa_nova_no_disco_segue_pronta(palco, motivo) -> None:
    """F11: o CC limpa a tela no Enter e a prova some; a troca tinha acontecido."""
    palco.agente.incerto = "/clear"
    palco.agente.motivo_incerto = motivo
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    assert r.json()["fase"] == "pronta"
    assert palco.agente.enviados[1:] == ["/clear", "/rename José Pavan"]


@pytest.mark.parametrize("motivo", ["envio_nao_confirmado", "envio_incerto"])
async def test_clear_incerto_sem_conversa_nova_e_erro_de_entrega(palco, motivo) -> None:
    palco.agente.incerto = "/clear"
    palco.agente.motivo_incerto = motivo
    palco.agente.clear_pega = False
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 502
    assert "/clear não chegou" in r.json()["detalhe"]
    assert not any(t.startswith("/rename") for t in palco.agente.enviados)


async def test_rename_com_envio_incerto_vira_so_registro(palco, caplog) -> None:
    palco.agente.incerto = "/rename"
    palco.agente.motivo_incerto = "envio_incerto"
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    assert r.json()["fase"] == "pronta"
    assert "/rename em pavan não confirmado" in caplog.text


async def test_conversa_nova_que_nao_aparece_e_erro_sem_rename(palco) -> None:
    palco.agente.clear_pega = False
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 502
    assert "conversa nova não apareceu" in r.json()["detalhe"]
    assert not any(t.startswith("/rename") for t in palco.agente.enviados)


async def test_nova_com_agente_desligado_e_409(palco) -> None:
    palco.bancada.vivas.discard("pavan")
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "desligado")


async def test_motor_nao_cc_nao_tem_nova(palco) -> None:
    r = await palco.cliente.post("/api/agents/hiro/conversas/nova", json={})
    assert (r.status_code, r.json()["detail"]) == (409, "motor_sem_conversas")


# ---------- aquecimento ----------


async def test_aquecimento_persiste_catalogo(palco) -> None:
    catalogo = palco.bancada.app.state.conversas_catalogo
    await catalogo.reconciliar("pavan", palco.bancada.pasta)
    assert not catalogo.indexando("pavan", palco.bancada.pasta)
    with catalogo.db._connect() as conn:
        assert conn.execute("SELECT count(*) FROM conversa_catalogo WHERE slug='pavan' AND pronto=1").fetchone()[0] == 6


@pytest.mark.parametrize("invalida", [False, True])
async def test_nota_rapida_sai_depois_da_troca(palco, monkeypatch, invalida):
    caminho = palco.bancada.pasta / f"{ID_CUSTOM}.jsonl"
    caminho.write_text("\n".join(json.dumps(m) for m in [
        {"type": "user", "message": {"content": "antigo" + "x" * 31000 + "pedido recente"}},
        {"type": "user", "message": {"content": (
            'Confira Bearer segredo1 sk-segredo2 sb_segredo3 ghp_segredo4 xoxb-segredo5 '
            'senha="meu segredo6" password=segredo7 token = segredo8 secret: segredo9 '
            'API_KEY=segredo10 eyJhbGciOiJIUzI1NiJ9.eyJzZWdyZWRvIjoxfQ.segredo11'
        )}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "segredo"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "thinking", "thinking": "segredo"}, {"type": "text", "text": "fim recente"},
        ]}},
    ]))
    nota = {"titulo": "Correção do feed", "nota": "Corrigido. Falta testar."}
    saida = json.dumps({"result": "não é JSON" if invalida else json.dumps(nota)}).encode()
    processo = SimpleNamespace(returncode=0, communicate=AsyncMock(return_value=(saida, None)))
    criar = AsyncMock(return_value=processo)
    monkeypatch.setattr(troca_claude, "create_subprocess_exec", criar)
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert r.status_code == 200, r.text
    await _notas_prontas()
    assert criar.await_count == (2 if invalida else 1)
    args = criar.await_args.args
    assert args[:3] == ("claude", "-p", "--model")
    for flag, valor in [("--model", "haiku"), ("--setting-sources", ""), ("--tools", ""),
                        ("--output-format", "json"), ("--mcp-config", '{"mcpServers":{}}')]:
        assert args[args.index(flag) + 1] == valor
    assert {"--strict-mcp-config", "--safe-mode", "--no-session-persistence"} <= set(args)
    prompt = processo.communicate.await_args.args[0].decode()
    assert "pedido recente" in prompt and "fim recente" in prompt
    assert "segredo" not in prompt and "antigo" not in prompt
    assert palco.agente.enviados[0] == "/clear"
    if invalida:
        # Fica a marca sem nota, sem pedir nada ao agente.
        assert _meta(palco.bancada, ID_CUSTOM) == (None, None, 1)
    else:
        assert _meta(palco.bancada, ID_CUSTOM) == (nota["titulo"], nota["nota"], 1)


async def test_nota_lenta_encerra_haiku_e_fica_o_provisorio(palco, monkeypatch):
    async def travou(_entrada):
        await asyncio.Event().wait()

    matar = Mock()
    monkeypatch.setattr(troca_claude.os, "killpg", matar)
    processo = SimpleNamespace(pid=123, returncode=None, communicate=travou, kill=Mock(),
                               wait=AsyncMock(side_effect=asyncio.Event().wait))
    assert troca_claude.PRAZO_NOTA_S == 20
    monkeypatch.setattr(troca_claude, "PRAZO_NOTA_S", 0.1)
    criar = AsyncMock(return_value=processo)
    monkeypatch.setattr(troca_claude, "create_subprocess_exec", criar)
    async with asyncio.timeout(5):
        r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
        await _notas_prontas()
    assert r.status_code == 200, r.text
    assert criar.await_args.kwargs["start_new_session"]
    # Uma nova tentativa, e cada Haiku travado é morto.
    assert matar.call_args_list == [call(123, troca_claude.signal.SIGKILL)] * 2
    assert operacao.estado("pavan").fase == "pronta"
    assert processo.wait.await_count == 2
    assert palco.agente.enviados[0] == "/clear"
    assert _meta(palco.bancada, ID_CUSTOM) == (None, None, 1)


async def test_nova_publica_a_troca_antes_de_mandar_o_rename(palco, monkeypatch) -> None:
    publicadas_no_rename: list[int] = []
    enviar = palco.agente.send_message

    async def espiar(sessao: str, texto: str, **kwargs):
        if texto.startswith("/rename"):
            publicadas_no_rename.append(len(operacao.trocas_desde("pavan", 0)[0]))
        return await enviar(sessao, texto, **kwargs)

    monkeypatch.setattr(tmux_driver, "send_message", espiar)
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})

    assert r.status_code == 200, r.text
    assert publicadas_no_rename == [1]


async def test_espera_confere_a_cada_200_ms(palco) -> None:
    conferencias = 0

    async def na_segunda() -> bool:
        nonlocal conferencias
        conferencias += 1
        return conferencias == 2

    assert await operacao.esperar(na_segunda, 5)
    assert palco.relogio.t == pytest.approx(0.2)


async def _notas_prontas() -> None:
    await asyncio.gather(*conversas_router._tarefas)


async def test_troca_conclui_com_o_haiku_pendente_e_respeita_o_nome_dado(
    palco, monkeypatch,
) -> None:
    solta = asyncio.Event()

    async def lenta(_pasta, _sid):
        await solta.wait()
        return "Título do Haiku", "nota do Haiku"

    monkeypatch.setattr(troca_claude, "nota_rapida", lenta)
    async with asyncio.timeout(2):
        r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert (r.status_code, r.json()["fase"], r.json()["nota"]) == (200, "pronta", False)
    assert palco.agente.enviados == ["/clear", "/rename José Pavan"]
    assert _meta(palco.bancada, ID_CUSTOM) == (None, None, 1)

    await palco.bancada.db.renomear_conversa("pavan", ID_CUSTOM, "Nome do Rica")
    solta.set()
    await _notas_prontas()
    meta = (await palco.bancada.db.conversa_meta_do_agente("pavan"))[ID_CUSTOM]
    assert (meta["renomeada"], meta["titulo"], meta["nota"]) == (
        "Nome do Rica", "Título do Haiku", "nota do Haiku",
    )
    assert ID_NOVA not in await palco.bancada.db.conversa_meta_do_agente("pavan")


async def test_falha_do_haiku_fica_o_provisorio_e_registra(palco, monkeypatch, caplog) -> None:
    monkeypatch.setattr(troca_claude, "nota_rapida", AsyncMock(return_value=None))
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    await _notas_prontas()

    assert r.status_code == 200, r.text
    assert _meta(palco.bancada, ID_CUSTOM) == (None, None, 1)
    assert "ficou sem nota do Haiku" in caplog.text
    assert not any(t.startswith("[cockpit]") for t in palco.agente.enviados)


async def test_duas_trocas_seguidas_nao_misturam_as_notas(palco, monkeypatch) -> None:
    soltar = {ID_CUSTOM: asyncio.Event(), ID_NOVA: asyncio.Event()}

    async def por_conversa(_pasta, sid):
        await soltar[sid].wait()
        return f"título {sid[:4]}", f"nota {sid[:4]}"

    monkeypatch.setattr(troca_claude, "nota_rapida", por_conversa)
    assert (await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})).status_code == 200
    # A segunda Nova sai da conversa que a primeira abriu.
    enviar = palco.agente.send_message

    async def abre_outra(sessao: str, texto: str, **kwargs):
        resultado = await enviar(sessao, texto, **kwargs)
        if texto == "/clear":
            palco.agente.conversa_no_pane(ID_TERCEIRA)
            (palco.bancada.pasta / f"{ID_TERCEIRA}.jsonl").write_text("")
        return resultado

    (palco.bancada.pasta / f"{ID_NOVA}.jsonl").write_text(
        json.dumps({"type": "user", "message": {"content": "segunda conversa"}}) + "\n"
    )
    palco.agente.clear_pega = False
    monkeypatch.setattr(tmux_driver, "send_message", abre_outra)
    assert (await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})).status_code == 200
    # A segunda nota chega antes da primeira.
    soltar[ID_NOVA].set()
    await asyncio.sleep(0.05)
    soltar[ID_CUSTOM].set()
    await _notas_prontas()

    for sid in (ID_CUSTOM, ID_NOVA):
        assert _meta(palco.bancada, sid) == (f"título {sid[:4]}", f"nota {sid[:4]}", 1)
    assert _meta(palco.bancada, ID_TERCEIRA) is None


async def test_nome_lento_nao_segura_a_fase_nem_a_proxima_troca(palco, monkeypatch) -> None:
    solta = asyncio.Event()
    no_rename = asyncio.Event()
    enviar = palco.agente.send_message

    async def lento(sessao: str, texto: str, **kwargs):
        if texto.startswith("/rename") and not no_rename.is_set():
            no_rename.set()
            await solta.wait()
        return await enviar(sessao, texto, **kwargs)

    monkeypatch.setattr(tmux_driver, "send_message", lento)
    primeira = asyncio.create_task(
        palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    )
    async with asyncio.timeout(2):
        await no_rename.wait()
    assert (await palco.cliente.get("/api/agents/pavan/conversas/operacao")).json()["fase"] == "pronta"
    palco.agente.conversa_no_pane(ID_CUSTOM)
    (palco.bancada.pasta / f"{ID_NOVA}.jsonl").unlink()
    segunda = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    assert segunda.status_code == 200, segunda.text
    solta.set()
    assert (await primeira).status_code == 200


async def _estacionada_antes(palco) -> None:
    await palco.bancada.db.estacionar_conversa("pavan", ID_CUSTOM, "Deploy do feed", "falta testar", 1)


@pytest.mark.parametrize("duplicada", [False, True])
async def test_deteccao_que_falha_nao_some_com_a_que_saiu(palco, monkeypatch, duplicada) -> None:
    rapida = AsyncMock(return_value=None)
    monkeypatch.setattr(troca_claude, "nota_rapida", rapida)
    enviar = palco.agente.send_message

    async def sem_deteccao(sessao: str, texto: str, **kwargs):
        # Já está marcada quando o /clear sai.
        assert _meta(palco.bancada, ID_CUSTOM) == ("Deploy do feed", None, 1)
        resultado = await enviar(sessao, texto, **kwargs)
        if duplicada:
            palco.agente.conversa_no_pane(None)
            for sid in (ID_NOVA, ID_TERCEIRA):
                (palco.bancada.pasta / f"{sid}.jsonl").write_text("")
        return resultado

    await _estacionada_antes(palco)
    palco.agente.clear_pega = False
    monkeypatch.setattr(tmux_driver, "send_message", sem_deteccao)
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    await _notas_prontas()

    assert r.status_code == 502
    assert _meta(palco.bancada, ID_CUSTOM) == ("Deploy do feed", None, 1)
    rapida.assert_awaited_once()


@pytest.mark.parametrize("entrega", ["recusada", "pane_ocupado", "incerta"])
async def test_clear_sem_entrega_desfaz_e_incerto_nao_pede_nota(palco, monkeypatch, entrega) -> None:
    rapida = AsyncMock()
    monkeypatch.setattr(troca_claude, "nota_rapida", rapida)
    await _estacionada_antes(palco)
    palco.agente.clear_pega = False
    if entrega == "recusada":
        palco.agente.recusa = "/clear"
    elif entrega == "incerta":
        palco.agente.incerto = "/clear"
    else:
        monkeypatch.setattr(
            tmux_driver, "send_message", AsyncMock(side_effect=tmux_driver.TmuxSessionBusyError()),
        )
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    await _notas_prontas()

    assert r.status_code == 502
    esperado = (
        ("Deploy do feed", None, 1) if entrega == "incerta"
        else ("Deploy do feed", "falta testar", 1)
    )
    assert _meta(palco.bancada, ID_CUSTOM) == esperado
    rapida.assert_not_awaited()


async def test_conversa_curta_com_fala_fica_e_o_titulo_nao_e_congelado(palco, monkeypatch) -> None:
    monkeypatch.setattr(troca_claude, "nota_rapida", AsyncMock(return_value=None))
    caminho = palco.bancada.pasta / f"{ID_CUSTOM}.jsonl"
    caminho.write_text(json.dumps({"type": "user", "message": {"content": "só uma fala"}}) + "\n")
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    await _notas_prontas()
    assert r.status_code == 200, r.text
    assert _meta(palco.bancada, ID_CUSTOM) == (None, None, 1)
    with caminho.open("a") as arquivo:
        # Compacto, como o CC grava: o leitor casa o começo da linha.
        arquivo.write('{"type":"ai-title","aiTitle":"Título do CC"}\n')
    meta = (await palco.bancada.db.conversa_meta_do_agente("pavan"))[ID_CUSTOM]
    assert conversas_service._guardada(meta)
    assert conversas_service.titulo_de(
        palco.bancada.pasta, ID_CUSTOM, nomes=set(), meta=meta
    ) == "Título do CC"


async def test_conversa_vazia_nao_e_marcada_nem_pede_nota(palco, monkeypatch) -> None:
    rapida = AsyncMock()
    monkeypatch.setattr(troca_claude, "nota_rapida", rapida)
    (palco.bancada.pasta / f"{ID_CUSTOM}.jsonl").write_text("")
    r = await palco.cliente.post("/api/agents/pavan/conversas/nova", json={})
    await _notas_prontas()
    assert r.status_code == 200, r.text
    assert _meta(palco.bancada, ID_CUSTOM) is None
    rapida.assert_not_awaited()


def _haiku(*respostas):
    processos = [
        SimpleNamespace(returncode=codigo, communicate=AsyncMock(return_value=(saida, None)))
        for codigo, saida in respostas
    ]
    return AsyncMock(side_effect=processos)


async def test_haiku_acima_do_limite_e_encurtado_sem_cortar_palavra(palco, monkeypatch) -> None:
    resposta = {"titulo": "um dois três quatro cinco seis sete", "nota": "palavra " * 30}
    criar = _haiku((0, json.dumps({"result": json.dumps(resposta)}).encode()))
    monkeypatch.setattr(troca_claude, "create_subprocess_exec", criar)
    titulo, nota = await troca_claude.nota_rapida(palco.bancada.pasta, ID_CUSTOM)
    assert titulo == "um dois três quatro cinco seis"
    assert len(nota) <= 200 and nota.endswith("palavra…")
    assert criar.await_count == 1


async def test_haiku_que_falha_ganha_uma_nova_tentativa(palco, monkeypatch) -> None:
    boa = json.dumps({"result": json.dumps({"titulo": "Feed", "nota": "parou"})}).encode()
    criar = _haiku((1, b""), (0, boa))
    monkeypatch.setattr(troca_claude, "create_subprocess_exec", criar)
    assert await troca_claude.nota_rapida(palco.bancada.pasta, ID_CUSTOM) == ("Feed", "parou")
    assert criar.await_count == 2
