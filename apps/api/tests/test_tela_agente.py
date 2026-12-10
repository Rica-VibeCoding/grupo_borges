"""CDP dublado; locks em processos reais, sem navegar na frota."""

import asyncio
import base64
import io
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from PIL import Image

from routers import tela_agente as router
from services import tela_agente as tela


@pytest.fixture
async def bancada(monkeypatch):
    cdp = AsyncMock()
    cdp.alvo = "aba-1"
    cdp.eventos = asyncio.Queue(maxsize=1)
    cdp.reader = asyncio.create_task(asyncio.sleep(999))
    cdp.cmd.return_value = {"cssVisualViewport": {"clientWidth": 1920, "clientHeight": 1080}}
    cdp.viewport_css = {"clientWidth": 1920, "clientHeight": 1080}
    cdp.abas.return_value = [{"id": "aba-1", "titulo": "Prova", "url": "https://example.org"}]
    monkeypatch.setattr(tela.CDP, "abrir", AsyncMock(return_value=cdp))
    pedidos = tela.PedidosHumanos()
    monkeypatch.setattr(tela, "pedidos", pedidos)
    monkeypatch.setattr(tela, "avisar", AsyncMock(return_value=True))
    monkeypatch.setattr(tela, "processo", AsyncMock(return_value="1"))
    servico = tela.ServicoTela()
    monkeypatch.setattr(tela, "servico", servico)
    app = FastAPI()
    app.include_router(router.router, prefix="/api/tela-agente")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c, servico, cdp
    await servico.shutdown()
    await pedidos.shutdown()
    cdp.reader.cancel()


async def nova(bancada):
    c, svc, cdp = bancada
    r = await c.post("/api/tela-agente/chromes/campanha-arsenal/sessoes")
    assert r.status_code == 201
    return svc.sessoes[r.json()["id"]]


async def test_ver_sem_assumir_e_exclusao(bancada):
    c, svc, cdp = bancada
    s = await nova(bancada)
    r = await c.post("/api/tela-agente/chromes/campanha-arsenal/sessoes")
    assert r.status_code == 409
    assert (
        await c.post(
            f"/api/tela-agente/sessoes/{s.id}/entrada", json={"tipo": "texto", "texto": "x"}
        )
    ).status_code == 403
    assert (await c.post(f"/api/tela-agente/sessoes/{s.id}/assumir")).status_code == 409
    with pytest.raises(HTTPException) as exc:
        svc.obter(s.id, "outra-pessoa")
    assert exc.value.status_code == 403
    await c.delete(f"/api/tela-agente/sessoes/{s.id}")
    assert (await c.get(f"/api/tela-agente/sessoes/{s.id}/abas")).status_code == 410


async def test_posse_espera_e_libera_sem_frota(monkeypatch, tmp_path):
    # A fronteira shell é dublada: pytest não faz SSH nem trava Chrome da frota.
    lock = tmp_path / "harness.lock"
    bh = tmp_path / "bh.sh"
    bh.write_text(f"exec flock -w 0 '{lock}' sh -c 'echo locked; read -r release'\n")
    monkeypatch.setattr(tela, "BH", bh)
    posse = await tela.Posse.abrir("teste")
    try:
        p = await asyncio.create_subprocess_exec("flock", "-w", "3", str(lock), "true")
        await asyncio.sleep(0.1)
        assert p.returncode is None
    finally:
        await posse.fechar()
    assert await p.wait() == 0


async def assumir_fake(s, monkeypatch):
    posse = AsyncMock()
    posse.p.returncode = None
    monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=posse))
    s.fluxo = True
    token = await tela.servico.assumir(s)
    return posse, {"X-Tela-Controle": token}


@pytest.mark.parametrize(
    "largura, page_y, y0, altura_trecho, escala",
    [
        (1200, 300, 0, 3100, 800 / 1200),
        (1200, 8000, 5900, 4900, 800 / 1200),
        (600, 14200, 12100, 2900, 1),
    ],
)
async def test_pagina_exige_controle_e_retorna_trecho_e_vista(
    bancada, monkeypatch, largura, page_y, y0, altura_trecho, escala
):
    c, _, cdp = bancada
    s = await nova(bancada)
    _, headers = await assumir_fake(s, monkeypatch)
    url = f"/api/tela-agente/sessoes/{s.id}/pagina"
    cdp.cmd.reset_mock()
    assert (await c.get(url)).status_code == 403
    cdp.cmd.assert_not_awaited()

    cdp.cmd.side_effect = [
        {
            "cssContentSize": {"width": largura, "height": 15000},
            "cssVisualViewport": {"pageX": 20, "pageY": page_y, "clientWidth": 390, "clientHeight": 700},
        },
        {},
        {"data": "anBlZw=="},
    ]
    cdp.viewport = (390, 700)
    atividade = s.atividade
    r = await c.get(url, headers=headers)
    assert r.status_code == 200
    assert r.json() == {
        "jpeg": "anBlZw==",
        "pagina": {"largura": largura, "altura": 15000},
        "trecho": {"y": y0, "altura": altura_trecho},
        "vista": {"x": 20, "y": page_y, "largura": 390, "altura": 700},
    }
    assert cdp.cmd.await_args_list == [
        call("Page.getLayoutMetrics"),
        call("Page.stopScreencast"),
        call("Page.captureScreenshot", {
            "format": "jpeg", "quality": 50, "captureBeyondViewport": True,
            "clip": {"x": 0, "y": y0, "width": largura, "height": altura_trecho, "scale": escala},
        }),
    ]
    # A captura além da vista muda o tamanho por um instante: o do Rica volta e o fluxo recomeça.
    cdp._aplicar_viewport.assert_awaited_once()
    cdp.iniciar_quadros.assert_awaited_once()
    assert s.atividade > atividade


async def test_entrada_ir_centraliza_e_atualiza_quadro(bancada, monkeypatch):
    c, _, cdp = bancada
    s = await nova(bancada)
    _, headers = await assumir_fake(s, monkeypatch)
    s.quadros["velho"] = (time.monotonic(), "aba-1", 1920, 1080)
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/entrada", headers=headers,
                     json={"tipo": "ir", "x": 0, "y": 1})
    assert r.status_code == 200
    metodo, params = cdp.cmd.await_args.args
    assert metodo == "Runtime.evaluate"
    assert "window.scrollTo" in params["expression"]
    assert "0.0 * document.scrollingElement.scrollWidth - innerWidth / 2" in params["expression"]
    assert "1.0 * document.scrollingElement.scrollHeight - innerHeight / 2" in params["expression"]
    assert not s.quadros
    cdp.recomecar_quadros.assert_awaited_once()


async def test_entrada_escala_teclas_scroll_e_aba(bancada, monkeypatch):
    c, svc, cdp = bancada
    s = await nova(bancada)
    posse, headers = await assumir_fake(s, monkeypatch)
    s.quadros["7"] = (time.monotonic(), "aba-1", 1920, 1080)
    base = f"/api/tela-agente/sessoes/{s.id}"
    for body in [
        {"tipo": "clique", "quadro": "7", "x": 0.25, "y": 0.5},
        {"tipo": "rolagem", "quadro": "7", "x": 0.25, "y": 0.5, "delta_y": 300},
        {"tipo": "texto", "texto": "olá"},
        *[{"tipo": "tecla", "tecla": t} for t in ("Enter", "Tab", "Backspace")],
        {"tipo": "aba", "aba": "aba-2"},
    ]:
        r = await c.post(base + "/entrada", json=body, headers=headers)
        assert r.status_code == 200, r.text
    cdp.cmd.assert_any_await(
        "Input.dispatchMouseEvent",
        {
            "type": "mousePressed",
            "x": 480,
            "y": 540,
            "button": "left",
            "buttons": 1,
            "clickCount": 1,
        },
        (
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": 480, "y": 540, "button": "left", "buttons": 0, "clickCount": 1},
        ),
    )
    cdp.cmd.assert_any_await("Input.insertText", {"text": "olá"})
    cdp.selecionar.assert_any_await("aba-2", assumir=True)
    assert not s.quadros
    assert (await c.post(base + "/devolver", headers=headers)).status_code == 200
    posse.fechar.assert_awaited_once()
    assert (
        await c.post(base + "/entrada", json={"tipo": "texto", "texto": "x"}, headers=headers)
    ).status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        {"tipo": "clique", "quadro": "x", "x": 1.1, "y": 0},
        {"tipo": "arrasto", "fase": "cancelar", "quadro": "x", "x": 0, "y": 0},
        {"tipo": "arrasto", "fase": "inicio", "quadro": "x", "x": 1, "y": 0},
        {"tipo": "arrasto", "fase": "meio", "quadro": "x", "x": 0, "y": -0.1},
        {"tipo": "texto", "texto": ""},
        {"tipo": "texto", "texto": "x", "script": "alert(1)"},
        {"tipo": "tecla", "tecla": "Delete"},
        {"tipo": "rolagem", "quadro": "x", "x": 0, "y": 0, "delta_y": "inf"},
        {"tipo": "ir", "x": -0.01, "y": 0},
        {"tipo": "ir", "x": 1, "y": 1.01},
    ],
)
async def test_entrada_invalida(bancada, body):
    c, _, _ = bancada
    s = await nova(bancada)
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/entrada",
        content=json.dumps(body),
        headers={"content-type": "application/json"},
    )
    assert r.status_code == 422


@pytest.mark.parametrize("entrada", [{"tipo": "clique"}, {"tipo": "arrasto", "fase": "inicio"}])
async def test_quadro_velho_recusa_sem_cdp(bancada, monkeypatch, entrada):
    c, _, cdp = bancada
    s = await nova(bancada)
    _, headers = await assumir_fake(s, monkeypatch)
    s.quadros["1"] = (time.monotonic() - 11, s.cdp.alvo, 100, 100)
    cdp.cmd.reset_mock()
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/entrada",
        headers=headers,
        json={**entrada, "quadro": "1", "x": 0.1, "y": 0.2},
    )
    assert r.status_code == 409
    cdp.cmd.assert_not_awaited()


@pytest.mark.parametrize("saida", ["devolver", "fechar"])
async def test_arrasto_aberto_solto_no_ultimo_ponto_antes_da_posse(bancada, monkeypatch, saida):
    c, _, cdp = bancada
    s = await nova(bancada)
    posse, headers = await assumir_fake(s, monkeypatch)
    s.quadros["1"] = (time.monotonic(), s.cdp.alvo, 1920, 1080)
    base = f"/api/tela-agente/sessoes/{s.id}"
    for fase, x, y in [("inicio", 0.25, 0.5), ("meio", 0.5, 0.75)]:
        r = await c.post(
            base + "/entrada", headers=headers,
            json={"tipo": "arrasto", "fase": fase, "quadro": "1", "x": x, "y": y},
        )
        assert r.status_code == 200, r.text
    cdp.cmd.reset_mock()

    async def soltar():
        cdp.cmd.assert_awaited_once_with(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": 960, "y": 810, "button": "left", "buttons": 0, "clickCount": 1},
        )
        cdp.fechar.assert_not_awaited()
        assert s.arrasto is None

    posse.fechar.side_effect = soltar
    if saida == "devolver":
        r = await c.post(base + "/devolver", headers=headers)
    else:
        r = await c.delete(base)
    assert r.status_code == 200, r.text
    posse.fechar.assert_awaited_once()


async def test_leitor_novo_substitui_o_anterior_pela_rota(bancada):
    _, svc, _ = bancada
    s = await nova(bancada)
    request = SimpleNamespace(state=SimpleNamespace())
    anterior = (await router.quadros(s.id, request)).body_iterator
    try:
        assert (await anext(anterior))["event"] == "estado"
        assert s.lendo and s.leitor == 1
        atual = (await router.quadros(s.id, request)).body_iterator
        try:
            assert (await anext(atual))["event"] == "estado"
            with pytest.raises(StopAsyncIteration):
                await anext(anterior)
            assert s.lendo and s.leitor == 2 and not s.fechada
        finally:
            await atual.aclose()
    finally:
        await anterior.aclose()
    assert not s.lendo and s.fechada and s.id not in svc.sessoes


async def test_queda_com_posse_preserva_sessao_e_trava(bancada, monkeypatch):
    _, svc, cdp = bancada
    s = await nova(bancada)
    posse = AsyncMock()
    posse.p.returncode = None
    monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=posse))
    out = io.BytesIO()
    Image.new("RGB", (960, 540)).save(out, format="JPEG")
    await cdp.eventos.put({"data": base64.b64encode(out.getvalue()).decode()})
    gen = svc.eventos(s)
    try:
        assert (await anext(gen))["event"] == "estado"
        token = await svc.assumir(s)
        e = await anext(gen)
        assert e["event"] == "quadro"
        q = json.loads(e["data"])
        assert q["largura"] == 960 and q["viewport"]["largura"] == 1920
    finally:
        await gen.aclose()
    assert not s.lendo and not s.fechada and svc.sessoes[s.id] is s
    assert s.posse is posse and s.token == token
    posse.fechar.assert_not_awaited()
    cdp.fechar.assert_not_awaited()


async def test_abrir_substitui_sessao_solta_apenas_do_mesmo_dono(bancada, monkeypatch):
    c, svc, _ = bancada
    antiga = await nova(bancada)
    posse, _ = await assumir_fake(antiga, monkeypatch)
    url = f"/api/tela-agente/chromes/{antiga.chrome}/sessoes"
    gen = svc.eventos(antiga)
    try:
        assert (await anext(gen))["event"] == "estado"
        assert (await c.post(url)).status_code == 409
    finally:
        await gen.aclose()
    with pytest.raises(HTTPException) as exc:
        await svc.abrir(antiga.chrome, "outra-pessoa")
    assert exc.value.status_code == 409
    assert svc.sessoes[antiga.id] is antiga
    posse.fechar.assert_not_awaited()

    nova_sessao = await nova(bancada)
    assert nova_sessao.id != antiga.id and nova_sessao.dono == antiga.dono
    assert antiga.fechada and antiga.id not in svc.sessoes
    posse.fechar.assert_awaited_once()


async def test_delete_aguarda_limpeza_em_curso_e_libera_nova_sessao(bancada, monkeypatch):
    c, svc, cdp = bancada
    s = await nova(bancada)
    posse, _ = await assumir_fake(s, monkeypatch)
    liberando, liberar = asyncio.Event(), asyncio.Event()

    async def soltar():
        liberando.set()
        await liberar.wait()

    posse.fechar.side_effect = soltar
    gen = svc.eventos(s)
    assert (await anext(gen))["event"] == "estado"
    await gen.aclose()
    limpeza = asyncio.create_task(svc.fechar(s))
    await asyncio.wait_for(liberando.wait(), 1)
    assert s.fechada and s.id in svc.sessoes
    base = f"/api/tela-agente/sessoes/{s.id}"
    removendo = asyncio.create_task(c.delete(base))
    try:
        await asyncio.sleep(0.01)
        assert not removendo.done()
        # Enquanto limpa, a sessão impede outra conexão ao mesmo Chrome.
        assert (await c.post("/api/tela-agente/chromes/campanha-arsenal/sessoes")).status_code == 409
        with pytest.raises(HTTPException) as exc:
            await svc.encerrar(s.id, "outra-pessoa")
        assert exc.value.status_code == 403
    finally:
        liberar.set()
        await asyncio.wait_for(limpeza, 1)
    r = await asyncio.wait_for(removendo, 1)
    assert r.status_code == 200 and r.json() == {"encerrada": True}
    posse.fechar.assert_awaited_once()
    cdp.fechar.assert_awaited_once()
    assert s.id not in svc.sessoes
    assert (await c.delete(base)).status_code == 200
    # Retorno do DELETE é a barreira de limpeza: reabrir logo em seguida funciona.
    assert (await c.post("/api/tela-agente/chromes/campanha-arsenal/sessoes")).status_code == 201


async def test_delete_preserva_identidade_e_e_idempotente(bancada):
    c, svc, _ = bancada
    s = await nova(bancada)
    s.dono = "outra-pessoa"
    base = f"/api/tela-agente/sessoes/{s.id}"
    assert (await c.delete(base)).status_code == 403
    assert not s.fechada
    s.dono = "dev-loopback"
    for _ in range(2):
        assert (await c.delete(base)).status_code == 200
    assert (await c.delete("/api/tela-agente/sessoes/inexistente")).status_code == 200


async def test_limpeza_remove_reserva_mesmo_se_fechar_cdp_falhar(bancada):
    c, svc, cdp = bancada
    s = await nova(bancada)
    cdp.fechar.side_effect = RuntimeError("CDP já desconectado")
    with pytest.raises(RuntimeError):
        await svc.fechar(s)
    assert s.id not in svc.sessoes
    assert (await c.delete(f"/api/tela-agente/sessoes/{s.id}")).status_code == 200


@pytest.mark.parametrize("motivo", ["inatividade", "cdp"])
async def test_vigia_libera_sem_depender_do_fluxo(bancada, monkeypatch, motivo):
    _, svc, cdp = bancada
    s = await nova(bancada)
    posse, _ = await assumir_fake(s, monkeypatch)
    if motivo == "inatividade":
        s.atividade -= tela.INATIVIDADE + 1
    if motivo == "cdp":
        cdp.reader.cancel()
        await asyncio.sleep(0)
    await asyncio.wait_for(s.vigia, 2)
    assert s.fechada
    posse.fechar.assert_awaited_once()


@pytest.mark.parametrize("com_posse, limite", [(True, 60), (False, 20)])
async def test_vigia_aplica_limite_sem_fluxo(bancada, monkeypatch, com_posse, limite):
    _, _, cdp = bancada
    s = await nova(bancada)
    if com_posse:
        posse, _ = await assumir_fake(s, monkeypatch)
    s.fluxo_em = s.atividade = 0
    agora = limite
    consultou = asyncio.Event()

    def monotonic():
        consultou.set()
        return agora

    monkeypatch.setattr(tela, "time", SimpleNamespace(monotonic=monotonic))
    await asyncio.wait_for(consultou.wait(), 2)
    assert not s.fechada
    agora += 1
    await asyncio.wait_for(s.vigia, 2)
    assert s.fechada
    cdp.fechar.assert_awaited_once()
    if com_posse:
        posse.fechar.assert_awaited_once()


async def test_quadro_estatico_continua_clicavel(bancada, monkeypatch):
    c, svc, cdp = bancada
    s = await nova(bancada)
    _, headers = await assumir_fake(s, monkeypatch)
    s.sequencia = 1
    s.quadros["1"] = (time.monotonic() - 30, s.cdp.alvo, 1920, 1080)
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/entrada",
        headers=headers,
        json={"tipo": "clique", "quadro": "1", "x": 0.1, "y": 0.2},
    )
    assert r.status_code == 200


class Wire:
    def __init__(self):
        self.queue = asyncio.Queue()
        self.sent = []
        self.tamanho = (1920, 1080)
        self.escala = 1

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self.queue.get()
        if item is None:
            raise StopAsyncIteration
        return json.dumps(item)

    async def send(self, raw):
        msg = json.loads(raw)
        self.sent.append(msg)
        result = {}
        if msg["method"] == "Target.getTargets":
            result = {
                "targetInfos": [
                    {
                        "type": "page",
                        "targetId": "t1",
                        "title": "Teste",
                        "url": "https://example.org",
                    }
                ]
            }
        if msg["method"] == "Target.attachToTarget":
            result = {"sessionId": "sid1"}
        if msg["method"] == "Runtime.evaluate":
            result = {"result": {"value": "visible"}}
        if msg["method"] == "Page.getLayoutMetrics":
            result = {"cssVisualViewport": {"clientWidth": 1920, "clientHeight": 1080}}
        if msg["method"] == "Page.captureScreenshot":
            out = io.BytesIO()
            Image.new("RGB", self.tamanho_captura()).save(out, format="JPEG")
            result = {"data": base64.b64encode(out.getvalue()).decode()}
        await self.queue.put({"id": msg["id"], "result": result})

    async def close(self):
        pass

    def tamanho_captura(self):
        largura, altura = self.tamanho
        return largura * self.escala, altura * self.escala

    def acks(self):
        return [
            (m["sessionId"], m["params"]["sessionId"])
            for m in self.sent
            if m["method"] == "Page.screencastFrameAck"
        ]

    def quadro(self, id_quadro, data, sid="sid1"):
        self.queue.put_nowait({
            "method": "Page.screencastFrame",
            "sessionId": sid,
            "params": {"sessionId": id_quadro, "data": data},
        })


async def test_cdp_ack_descarta_sem_acumular_e_ver_nao_ativa():
    wire = Wire()
    cdp = tela.CDP(wire)
    try:
        await cdp.selecionar()
        assert not any(x["method"] == "Page.bringToFront" for x in wire.sent)
        fluxo = next(x["params"] for x in wire.sent if x["method"] == "Page.startScreencast")
        assert fluxo["maxFramesInFlight"] == 1
        for i in range(20):
            wire.quadro(i, str(i))
        wire.quadro(20, "antigo", sid="sid-antigo")
        await cdp.abas()  # A resposta vem depois dos quadros no fio.
        assert cdp.eventos.qsize() == 1
        assert wire.acks() == [("sid1", i) for i in range(19)] + [("sid-antigo", 20)]
        await cdp.iniciar_quadros()
        assert wire.acks()[-1] == ("sid1", 19)
        assert len(wire.acks()) == 21
        assert "sessionId" not in cdp.eventos.get_nowait()
    finally:
        await cdp.fechar()


@pytest.mark.parametrize("resultado", ["sucesso", "fechada", "concorrente"])
async def test_assumir_espera_posse_sem_bloquear_quadros(bancada, monkeypatch, resultado):
    _, svc, cdp = bancada
    s = await nova(bancada)
    s.fluxo = True
    esperando, liberar = asyncio.Event(), asyncio.Event()
    posse, concorrente = AsyncMock(), AsyncMock()
    posse.p.returncode = concorrente.p.returncode = None

    async def abrir(_):
        esperando.set()
        await liberar.wait()
        return posse

    monkeypatch.setattr(tela.Posse, "abrir", abrir)
    gen = svc.eventos(s)
    assert (await anext(gen))["event"] == "estado"
    assumindo = asyncio.create_task(svc.assumir(s))
    try:
        await asyncio.wait_for(esperando.wait(), 1)
        out = io.BytesIO()
        Image.new("RGB", (96, 54)).save(out, format="JPEG")
        cdp.eventos.put_nowait({"data": base64.b64encode(out.getvalue()).decode()})
        assert (await asyncio.wait_for(anext(gen), 1))["event"] == "quadro"

        if resultado == "sucesso":
            liberar.set()
            assert await asyncio.wait_for(assumindo, 1) == s.token and s.posse is posse
            posse.fechar.assert_not_awaited()
        else:
            if resultado == "fechada":
                await svc.fechar(s)
            else:
                monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=concorrente))
                token = await svc.assumir(s)
            liberar.set()
            with pytest.raises(HTTPException) as exc:
                await asyncio.wait_for(assumindo, 1)
            assert exc.value.status_code == (410 if resultado == "fechada" else 409)
            posse.fechar.assert_awaited_once()
            if resultado == "concorrente":
                assert s.posse is concorrente and s.token == token
                concorrente.fechar.assert_not_awaited()
    finally:
        if not assumindo.done():
            assumindo.cancel()
            await asyncio.gather(assumindo, return_exceptions=True)
        await gen.aclose()


async def criar_pedido(bancada, prazo=60, *, teste=False, foco=None):
    c, _, _ = bancada
    r = await c.post(
        "/api/tela-agente/pedidos",
        json={
            "chrome": "campanha-arsenal",
            "motivo": "TESTE captcha público",
            "agente": "teste",
            "prazo_s": prazo,
            "teste": teste,
            "foco": foco,
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["foco"] == foco
    return tela.pedidos.obter(r.json()["id"])


@pytest.mark.parametrize("pedido_terminado", [None, True])
async def test_assumir_sem_pedido_pendente_nao_prepara_pagina(bancada, monkeypatch, pedido_terminado):
    _, _, cdp = bancada
    p = await criar_pedido(bancada, teste=True) if pedido_terminado else None
    s = await nova(bancada)
    if p:
        tela.pedidos.concluir(p, "devolvido")
    await assumir_fake(s, monkeypatch)
    cdp.cmd.assert_awaited_once_with("Page.bringToFront")
    cdp.recomecar_quadros.assert_not_awaited()


def test_preparar_pedido_procura_grupos_em_ordem_de_prioridade():
    js = " ".join(tela.PREPARAR_PEDIDO.split())
    grupos = [
        "foco,",
        'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare"], '
        '.g-recaptcha, .h-captcha, .cf-turnstile, [data-sitekey]',
        '[class^="geetest_"], [class*=" geetest_"]',
        'img[src*="captcha" i], img[alt*="captcha" i], img[id*="captcha" i], img[class*="captcha" i]',
    ]
    seletores = js[js.index("const grupos = ["):js.index("for (const seletor of grupos)")]
    posicoes = [seletores.index(grupo) for grupo in grupos]
    assert posicoes == sorted(posicoes)
    assert "el = document.querySelector(seletor); if (el) break;" in js
    assert "catch { return false; }" in js


@pytest.mark.parametrize("resultado", [False, True, RuntimeError("CDP indisponível")])
async def test_assumir_prepara_pagina_do_pedido(bancada, monkeypatch, resultado):
    c, _, cdp = bancada
    foco = '#form [data-x="a b"]'
    await criar_pedido(bancada, teste=True, foco=foco)
    s = await nova(bancada)
    cdp.cmd.side_effect = [
        {}, resultado if isinstance(resultado, Exception) else {"result": {"value": resultado}},
    ]
    s.quadros["velho"] = (time.monotonic(), "aba-1", 1920, 1080)
    _, headers = await assumir_fake(s, monkeypatch)
    metodo, params = cdp.cmd.await_args.args
    assert metodo == "Runtime.evaluate"
    assert params["expression"].endswith(f"({json.dumps(foco)})")
    assert "__cockpitPedidoLimpo" in params["expression"]
    assert "scrollIntoView" in params["expression"]
    assert bool(s.quadros) is (resultado is not True)
    assert cdp.recomecar_quadros.await_count == (1 if resultado is True else 0)

    cdp.cmd.side_effect = None
    cdp.mock_calls.clear()
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
    assert r.status_code == 200
    assert cdp.mock_calls[:2] == [
        call.cmd("Runtime.evaluate", {
            "expression": "document.adoptedStyleSheets = document.adoptedStyleSheets"
            ".filter(f => f !== window.__cockpitPedidoLimpo); delete window.__cockpitPedidoLimpo",
            "returnByValue": True,
        }),
        call.redimensionar(None),
    ]


async def test_humano_aguarda_so_devolver_conclui(bancada, monkeypatch):
    c, svc, cdp = bancada
    p = await criar_pedido(bancada)
    tela.avisar.assert_awaited_once()
    assert p.corpo()["url"].endswith("/maquinas/arsenal/chrome/campanha-arsenal?pedido=" + p.id)
    s = await nova(bancada)
    assert s.pedido_id == p.id
    _, headers = await assumir_fake(s, monkeypatch)
    assert p.status == "em_atendimento"
    gen = tela.pedidos.esperar(p)
    assert (await anext(gen))["event"] == "estado"
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
    assert r.status_code == 200
    fim = await anext(gen)
    assert fim["event"] == "terminado" and json.loads(fim["data"])["status"] == "devolvido"
    assert s.posse is None
    await gen.aclose()


async def test_expira_libera_trava_antes_de_acordar_agente(bancada, monkeypatch):
    p = await criar_pedido(bancada, 2)
    s = await nova(bancada)
    posse, _ = await assumir_fake(s, monkeypatch)
    await asyncio.wait_for(p.terminado.wait(), 3)
    assert p.status == "expirado" and s.fechada
    posse.fechar.assert_awaited_once()


async def test_queda_da_tela_nao_finge_devolucao(bancada, monkeypatch):
    _, svc, _ = bancada
    p = await criar_pedido(bancada)
    s = await nova(bancada)
    await assumir_fake(s, monkeypatch)
    await svc.fechar(s)
    assert not p.terminado.is_set() and p.status == "aguardando"
    s2 = await nova(bancada)
    assert s2.pedido_id == p.id


async def test_duplicado_e_pedido_de_outro_chrome(bancada):
    c, _, _ = bancada
    p = await criar_pedido(bancada)
    r = await c.post(
        "/api/tela-agente/pedidos", json={"chrome": p.chrome, "motivo": "x", "agente": "teste"}
    )
    assert r.status_code == 409
    r = await c.post("/api/tela-agente/chromes/fluytcom-arsenal/sessoes?pedido=" + p.id)
    assert r.status_code == 409


async def test_aviso_falhou_mas_pedido_esta_registrado(bancada, monkeypatch):
    monkeypatch.setattr(tela, "avisar", AsyncMock(return_value=False))
    p = await criar_pedido(bancada)
    assert not p.aviso_enviado
    await tela.pedidos.shutdown()
    assert p.status == "interrompido"


@pytest.mark.parametrize("status", ["devolvido", "expirado", "interrompido"])
async def test_concluir_descarta_aviso_com_id_do_pedido(bancada, status):
    p = await criar_pedido(bancada)
    tela.pedidos.concluir(p, status)
    tela.pedidos.concluir(p, status)
    assert p.terminado.is_set() and p.status == status
    await tela.pedidos.shutdown()
    tela.processo.assert_awaited_once()
    args = tela.processo.call_args.args
    assert args[-2:] == (p.agente, f"?pedido={p.id}")
    assert "descartar_por_texto" in args[2] and "'tela-agente'" in args[2]
    compile(args[2], "<descarte no resumo>", "exec")


async def test_descarte_aguarda_registro_sem_atrasar_conclusao(bancada, monkeypatch):
    iniciou, liberar = asyncio.Event(), asyncio.Event()

    async def aviso_lento(*_):
        iniciou.set()
        await liberar.wait()
        return False

    monkeypatch.setattr(tela, "avisar", aviso_lento)
    criacao = asyncio.create_task(criar_pedido(bancada))
    try:
        await asyncio.wait_for(iniciou.wait(), 1)
        p = tela.pedidos.pendente("campanha-arsenal")
        tela.pedidos.concluir(p, "expirado")
        assert p.terminado.is_set()
        await asyncio.sleep(0)
        tela.processo.assert_not_awaited()
    finally:
        liberar.set()
        await criacao

    await tela.pedidos.shutdown()
    tela.processo.assert_awaited_once()


async def test_descarte_tenta_de_novo_uma_vez_com_lote_em_envio(bancada, monkeypatch):
    p = await criar_pedido(bancada)
    tela.processo.side_effect = ["None", "None"]
    pausa = AsyncMock()
    monkeypatch.setattr(tela.asyncio, "sleep", pausa)

    tela.pedidos.concluir(p, "devolvido")
    assert p.terminado.is_set()
    tela.processo.assert_not_awaited()
    await tela.pedidos.shutdown()

    pausa.assert_awaited_once()
    assert pausa.call_args.args[0] > 0
    assert tela.processo.await_count == 2
    assert tela.processo.await_args_list[0] == tela.processo.await_args_list[1]


async def test_pedido_chega_com_tela_ja_assumida(bancada, monkeypatch):
    s = await nova(bancada)
    await assumir_fake(s, monkeypatch)
    p = await criar_pedido(bancada)
    assert s.pedido_id == p.id and p.status == "em_atendimento"


async def test_aviso_usa_resumo_real_sem_credencial_na_api(monkeypatch):
    stub = AsyncMock(return_value="")
    monkeypatch.setattr(tela, "processo", stub)
    assert await tela.avisar("teste", "TESTE aviso")
    args = stub.call_args.args
    assert (tela.BH.parents[4] / "scripts" / "resumo" / "resumo.py").is_file()
    assert args[-4:] == (str(tela.BH.parents[4] / "scripts" / "resumo"), "teste", "TESTE aviso", "TESTE aviso")
    compile(args[2], "<registro no resumo>", "exec")
    assert "nivel='urgente'" in args[2]
    assert "tipo='decisao'" in args[2]
    assert "titulo=" in args[2] and "detalhe=sys.argv[3]" in args[2]


def test_titulo_do_pedido_longo_preserva_acao_sem_jargao():
    texto = ("Resolver o desafio de imagens (hCaptcha) na aba da Receita "
             "(servicos.receitafederal.gov.br) para representar a Conecta. Depois tocar em Devolver.")
    titulo = tela.titulo_aviso(texto)
    assert titulo == 'Tela do agente: resolver desafio de imagens na Receita'
    assert len(titulo) <= 90


async def test_router_montado_exige_identidade_tailscale(monkeypatch):
    from main import app

    monkeypatch.setattr(
        app.state, "settings", SimpleNamespace(dev_bypass_auth=False), raising=False
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        assert (await c.get("/api/tela-agente/chromes")).status_code == 401
        r = await c.get(
            "/api/tela-agente/chromes", headers={"Tailscale-User-Login": "teste@example.test"}
        )
        assert r.status_code == 200 and any(x["id"] == "campanha-arsenal" for x in r.json())


@pytest.mark.parametrize("animada", [False, True])
async def test_estado_periodico_com_e_sem_quadros(bancada, monkeypatch, animada):
    _, svc, cdp = bancada
    monkeypatch.setattr(tela, "ESTADO_INTERVALO", 0.06)
    monkeypatch.setattr(tela, "FPS", 200)
    monkeypatch.setattr(tela, "FPS_CONTROLE", 200)
    s = await nova(bancada)
    await assumir_fake(s, monkeypatch)
    out = io.BytesIO()
    Image.new("RGB", (96, 54)).save(out, format="JPEG")
    frame = {"data": base64.b64encode(out.getvalue()).decode()}

    async def animar():
        while True:
            if not cdp.eventos.full():
                cdp.eventos.put_nowait(frame)
            await asyncio.sleep(0.005)

    produtor = asyncio.create_task(animar()) if animada else None
    gen = svc.eventos(s)
    try:
        assert json.loads((await anext(gen))["data"])["assumido"]
        p = await criar_pedido(bancada, teste=True)
        quadros = 0
        inicio = time.monotonic()
        while True:
            e = await asyncio.wait_for(anext(gen), 0.3)
            if e["event"] == "estado":
                assert json.loads(e["data"])["pedido"]["id"] == p.id
                break
            quadros += 1
        assert time.monotonic() - inicio >= 0.05
        assert bool(quadros) == animada
        await svc.fechar(s)
        e = await anext(gen)
        assert e["event"] == "estado" and not json.loads(e["data"])["assumido"]
    finally:
        if produtor:
            produtor.cancel()
            with pytest.raises(asyncio.CancelledError):
                await produtor
        await gen.aclose()


async def test_pedido_teste_pula_aviso_e_descarte_e_conclui_igual(bancada, monkeypatch):
    c, _, _ = bancada
    p = await criar_pedido(bancada, teste=True)
    tela.avisar.assert_not_awaited()
    assert not p.aviso_enviado and p.timer and not p.terminado.is_set()
    s = await nova(bancada)
    _, headers = await assumir_fake(s, monkeypatch)
    assert p.status == "em_atendimento"
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
    assert r.status_code == 200 and p.status == "devolvido" and p.terminado.is_set()
    await tela.pedidos.shutdown()
    tela.processo.assert_not_awaited()


class WireViewport(Wire):
    """Chrome dublado mantém métricas e quadros conforme os comandos de protocolo."""

    def __init__(self, animada=True):
        super().__init__()
        self.animada = animada
        self.falhar_limpeza = False
        self.fechado = False

    async def send(self, raw):
        msg = json.loads(raw)
        method, params = msg["method"], msg["params"]
        if method == "Emulation.setDeviceMetricsOverride":
            self.tamanho = (params["width"], params["height"])
            self.escala = params["deviceScaleFactor"]
        if method == "Emulation.clearDeviceMetricsOverride":
            if self.falhar_limpeza:
                self.sent.append(msg)
                await self.queue.put({"id": msg["id"], "error": {"message": "desconectado"}})
                return
            self.tamanho = (1920, 1080)
            self.escala = 1
        if method == "Page.getLayoutMetrics":
            self.sent.append(msg)
            await self.queue.put(
                {
                    "id": msg["id"],
                    "result": {
                        "cssVisualViewport": {
                            "clientWidth": self.tamanho[0] - 15,
                            "clientHeight": self.tamanho[1],
                        }
                    },
                }
            )
            return
        if method == "Runtime.evaluate" and "innerWidth" in params["expression"]:
            self.sent.append(msg)
            await self.queue.put(
                {
                    "id": msg["id"],
                    "result": {
                        "result": {
                            "value": {
                                "clientWidth": self.tamanho[0],
                                "clientHeight": self.tamanho[1],
                            }
                        }
                    },
                }
            )
            return
        await super().send(raw)
        if method == "Page.startScreencast" and self.animada:
            out = io.BytesIO()
            img = Image.new("RGB", self.tamanho_captura())
            img.thumbnail((params["maxWidth"], params["maxHeight"]))
            img.save(out, format="JPEG")
            self.quadro(msg["id"], base64.b64encode(out.getvalue()).decode())

    async def close(self):
        self.fechado = True
        self.tamanho = (1920, 1080)
        self.escala = 1


@pytest.mark.parametrize(
    "tamanho,esperado", [((1920, 1080), (960, 540)), ((1080, 1920), (540, 960)), ((390, 700), (390, 700))]
)
async def test_quadro_inicial_sem_repintura_chega_pelo_sse(bancada, monkeypatch, tamanho, esperado):
    _, svc, _ = bancada
    wire = WireViewport(animada=False)
    wire.tamanho = tamanho
    cdp = tela.CDP(wire)
    monkeypatch.setattr(tela.CDP, "abrir", AsyncMock(return_value=cdp))
    s = await nova(bancada)
    gen = svc.eventos(s)
    try:
        assert (await anext(gen))["event"] == "estado"
        e = await asyncio.wait_for(anext(gen), 1)
        assert e["event"] == "quadro"
        q = json.loads(e["data"])
        assert (q["largura"], q["altura"]) == esperado
        assert q["aba"] == "t1"
        assert q["viewport"] == {"largura": tamanho[0] - 15, "altura": tamanho[1]}
        assert s.quadros[q["id"]][1:] == ("t1", tamanho[0] - 15, tamanho[1])
        with Image.open(io.BytesIO(base64.b64decode(q["jpeg"]))) as img:
            assert img.format == "JPEG" and img.size == esperado
        methods = [m["method"] for m in wire.sent]
        assert methods.index("Page.captureScreenshot") < methods.index("Page.startScreencast")
        captura = next(m["params"] for m in wire.sent if m["method"] == "Page.captureScreenshot")
        fluxo = next(m["params"] for m in wire.sent if m["method"] == "Page.startScreencast")
        assert captura == {"format": fluxo["format"], "quality": fluxo["quality"], "captureBeyondViewport": False}
        assert fluxo["maxWidth"] == fluxo["maxHeight"] == 960
        # A captura não é screencastFrame: não inventar um ACK nem esperar por repintura.
        assert "Page.screencastFrameAck" not in methods
        assert cdp.eventos.empty()
    finally:
        await gen.aclose()


async def test_reinicio_estatico_descarta_quadro_inicial_do_viewport_anterior(bancada, monkeypatch):
    _, svc, _ = bancada
    wire = WireViewport(animada=False)
    cdp = tela.CDP(wire)
    monkeypatch.setattr(tela.CDP, "abrir", AsyncMock(return_value=cdp))
    s = await nova(bancada)
    geracao = cdp.geracao
    await cdp.redimensionar((390, 900))
    assert cdp.eventos.qsize() == 1 and cdp.geracao == geracao + 1
    gen = svc.eventos(s)
    try:
        assert (await anext(gen))["event"] == "estado"
        q = json.loads((await asyncio.wait_for(anext(gen), 1))["data"])
        assert q["viewport"] == {"largura": 390, "altura": 900}
        assert (q["largura"], q["altura"]) == (693, 1600)
        fluxo = [m["params"] for m in wire.sent if m["method"] == "Page.startScreencast"][-1]
        assert fluxo["maxWidth"] == fluxo["maxHeight"] == 1600
    finally:
        await gen.aclose()


async def test_reconexao_recomeca_quadros_de_pagina_estatica(bancada, monkeypatch):
    _, svc, _ = bancada
    cdp = tela.CDP(WireViewport(animada=False))
    monkeypatch.setattr(tela.CDP, "abrir", AsyncMock(return_value=cdp))
    s = await nova(bancada)
    anterior, atual = svc.eventos(s), svc.eventos(s)
    pendente = None
    try:
        assert (await anext(anterior))["event"] == "estado"
        quadro_velho = json.loads((await anext(anterior))["data"])["id"]
        assert quadro_velho in s.quadros

        esperando = asyncio.Event()
        receber = cdp.eventos.get

        async def aguardar_quadro():
            esperando.set()
            return await receber()

        monkeypatch.setattr(cdp.eventos, "get", aguardar_quadro)
        pendente = asyncio.create_task(anext(anterior))
        await asyncio.wait_for(esperando.wait(), 1)
        geracao = cdp.geracao
        recomecar = cdp.recomecar_quadros

        async def reiniciar():
            assert s.operacao.locked() and not s.quadros
            await recomecar()

        monkeypatch.setattr(cdp, "recomecar_quadros", AsyncMock(side_effect=reiniciar))
        assert (await anext(atual))["event"] == "estado"
        cdp.recomecar_quadros.assert_awaited_once()
        assert cdp.geracao == geracao + 1
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pendente, 1)
        evento = await asyncio.wait_for(anext(atual), 1)
        assert evento["event"] == "quadro"
        assert json.loads(evento["data"])["id"] != quadro_velho
        assert s.lendo and not s.fechada
    finally:
        if pendente is not None and not pendente.done():
            pendente.cancel()
            await asyncio.gather(pendente, return_exceptions=True)
        await anterior.aclose()
        await atual.aclose()


@pytest.fixture
async def viewport_real(bancada):
    c, svc, _ = bancada
    s = await nova(bancada)
    wire = WireViewport()
    s.cdp = tela.CDP(wire)
    await s.cdp.selecionar()
    s.fluxo = True
    yield c, svc, s, wire
    await svc.fechar(s)


async def assumir_aparelho(c, s, wire, monkeypatch, tamanho=(390, 700)):
    posse = AsyncMock()
    posse.p.returncode = None

    async def soltar():
        # O agente só recebe a trava DEPOIS de restaurar as métricas.
        assert wire.tamanho == (1920, 1080)

    posse.fechar.side_effect = soltar
    monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=posse))
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/assumir",
        json={"largura": tamanho[0], "altura": tamanho[1]},
    )
    assert r.status_code == 200, r.text
    return posse, {"X-Tela-Controle": r.json()["controle"]}


async def test_ack_respeita_fps_e_quadros_e_entrada_usam_cache(viewport_real, monkeypatch):
    c, svc, s, wire = viewport_real
    await assumir_aparelho(c, s, wire, monkeypatch)
    anterior = next(m["id"] for m in reversed(wire.sent) if m["method"] == "Page.startScreencast")
    wire.sent.clear()
    await s.cdp.recomecar_quadros()
    atual = next(m["id"] for m in wire.sent if m["method"] == "Page.startScreencast")
    gen = svc.eventos(s)
    proximo = None
    try:
        assert (await anext(gen))["event"] == "estado"
        assert wire.acks() == [("sid1", anterior)]
        primeiro = json.loads((await anext(gen))["data"])
        acks = [("sid1", anterior), ("sid1", atual)]
        assert wire.acks() == acks
        wire.quadro(1000, primeiro["jpeg"])
        await s.cdp.abas()
        proximo = asyncio.create_task(anext(gen))
        await asyncio.sleep(0.02)
        assert not proximo.done() and wire.acks() == acks
        segundo = json.loads((await asyncio.wait_for(proximo, 1))["data"])
        assert wire.acks() == [*acks, ("sid1", 1000)]
        assert primeiro["viewport"] == segundo["viewport"]
        await svc.entrada(
            s, s.token, router.Clique(tipo="clique", quadro=primeiro["id"], x=0.5, y=0.5)
        )
        await svc.entrada(
            s, s.token, router.Rolagem(tipo="rolagem", quadro=segundo["id"], x=0.5, y=0.5, delta_y=20)
        )
        consultas = [m for m in wire.sent if m["method"] == "Runtime.evaluate"]
        assert len(consultas) == 1 and "innerWidth" in consultas[0]["params"]["expression"]
        s.quadros["outro-viewport"] = (time.monotonic(), s.cdp.alvo, 700, 390)
        with pytest.raises(HTTPException) as exc:
            await svc.entrada(
                s, s.token, router.Clique(tipo="clique", quadro="outro-viewport", x=0.5, y=0.5)
            )
        assert exc.value.status_code == 409 and "viewport mudou" in exc.value.detail
        assert len([m for m in wire.sent if m["method"] == "Runtime.evaluate"]) == 1
    finally:
        if proximo is not None and not proximo.done():
            proximo.cancel()
            await asyncio.gather(proximo, return_exceptions=True)
        await gen.aclose()


async def test_clique_envia_press_e_release_antes_de_esperar_respostas(viewport_real, monkeypatch):
    _, svc, s, wire = viewport_real
    await assumir_fake(s, monkeypatch)
    s.quadros["1"] = (time.monotonic(), s.cdp.alvo, 1905, 1080)
    enviados = asyncio.Event()
    cliques = []
    enviar = wire.send

    async def reter(raw):
        msg = json.loads(raw)
        if msg["method"] == "Input.dispatchMouseEvent":
            cliques.append(msg)
            if len(cliques) == 2:
                enviados.set()
        else:
            await enviar(raw)

    monkeypatch.setattr(wire, "send", reter)
    clique = router.Clique(tipo="clique", quadro="1", x=0.5, y=0.5)
    pendente = asyncio.create_task(svc.entrada(s, s.token, clique))
    try:
        await asyncio.wait_for(enviados.wait(), 1)
        assert [m["params"]["type"] for m in cliques] == ["mousePressed", "mouseReleased"]
        wire.queue.put_nowait({"id": cliques[0]["id"], "result": {}})
        await s.cdp.abas()
        assert not pendente.done()
        wire.queue.put_nowait({"id": cliques[1]["id"], "result": {}})
        await asyncio.wait_for(pendente, 1)
    finally:
        if not pendente.done():
            pendente.cancel()
            await asyncio.gather(pendente, return_exceptions=True)


async def test_arrasto_envia_eventos_em_pixels_css(viewport_real, monkeypatch):
    c, _, s, wire = viewport_real
    _, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    s.quadros["1"] = (time.monotonic(), s.cdp.alvo, 390, 700)
    url = f"/api/tela-agente/sessoes/{s.id}/entrada"
    fases = [
        ("inicio", 0.5, 0.25, (195, 175), [
            {"type": "mouseMoved", "buttons": 0},
            {"type": "mousePressed", "button": "left", "buttons": 1, "clickCount": 1},
        ]),
        ("meio", 0.75, 0.5, (292.5, 350), [{"type": "mouseMoved", "button": "left", "buttons": 1}]),
        ("fim", 0.5, 0.75, (195, 525), [{"type": "mouseReleased", "button": "left", "buttons": 0, "clickCount": 1}]),
    ]
    for fase, x, y, ponto, eventos in fases:
        wire.sent.clear()
        atividade = s.atividade
        r = await c.post(
            url, headers=headers,
            json={"tipo": "arrasto", "fase": fase, "quadro": "1", "x": x, "y": y},
        )
        assert r.status_code == 200, r.text
        assert [m["params"] for m in wire.sent if m["method"] == "Input.dispatchMouseEvent"] == [
            {"x": ponto[0], "y": ponto[1], **evento} for evento in eventos
        ]
        assert s.arrasto == (None if fase == "fim" else ponto)
        assert s.atividade > atividade


def falhar_captura(monkeypatch, cdp, falha):
    cmd = cdp.cmd

    async def enviar(method, *args, **kwargs):
        if method == "Page.captureScreenshot":
            if falha == "imagem-invalida":
                return {"data": base64.b64encode(b"jpeg invalido").decode()}
            raise falha("captura inicial indisponível")
        return await cmd(method, *args, **kwargs)

    monkeypatch.setattr(cdp, "cmd", enviar)


@pytest.mark.parametrize("falha", [TimeoutError, RuntimeError, "imagem-invalida"])
async def test_devolver_com_captura_falha_libera_e_conclui_pedido(viewport_real, bancada, monkeypatch, caplog, falha):
    c, svc, s, wire = viewport_real
    p = await criar_pedido(bancada, teste=True)
    posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    gen = tela.pedidos.esperar(p)
    assert (await anext(gen))["event"] == "estado"
    falhar_captura(monkeypatch, s.cdp, falha)
    wire.sent.clear()
    try:
        r = await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
        assert r.status_code == 200 and r.json() == {"devolvido": True}
        fim = await asyncio.wait_for(anext(gen), 1)
        assert fim["event"] == "terminado" and json.loads(fim["data"])["status"] == "devolvido"
        assert s.posse is None and s.token is None and s.cdp.viewport is None
        assert not wire.fechado and wire.tamanho == (1920, 1080)
        posse.fechar.assert_awaited_once()
        assert any(m["method"] == "Page.startScreencast" for m in wire.sent)
        assert "Captura inicial indisponível" in caplog.text
    finally:
        await gen.aclose()


@pytest.mark.parametrize("falha", [TimeoutError, RuntimeError, "imagem-invalida"])
async def test_girar_com_captura_falha_reinicia_fluxo_e_aceita_toque(viewport_real, monkeypatch, falha):
    c, svc, s, wire = viewport_real
    posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    gen = svc.eventos(s)
    base = f"/api/tela-agente/sessoes/{s.id}"
    try:
        assert (await anext(gen))["event"] == "estado"
        velho = json.loads((await anext(gen))["data"])
        falhar_captura(monkeypatch, s.cdp, falha)
        wire.sent.clear()
        r = await c.post(base + "/tamanho", headers=headers, json={"largura": 700, "altura": 390})
        assert r.status_code == 200 and not s.quadros
        assert any(m["method"] == "Page.startScreencast" for m in wire.sent)
        e = await asyncio.wait_for(anext(gen), 2)
        q = json.loads(e["data"])
        assert e["event"] == "quadro" and q["id"] != velho["id"]
        assert q["viewport"] == {"largura": 700, "altura": 390}
        r = await c.post(base + "/entrada", headers=headers,
                         json={"tipo": "clique", "quadro": q["id"], "x": 0.5, "y": 0.5})
        assert r.status_code == 200 and s.posse is posse
        posse.fechar.assert_not_awaited()
    finally:
        await gen.aclose()


@pytest.mark.parametrize("acao", ["abrir", "assumir", "aba"])
@pytest.mark.parametrize("falha", [TimeoutError, RuntimeError])
async def test_captura_inicial_falha_nao_impede_abrir_assumir_ou_aba(bancada, monkeypatch, acao, falha):
    c, svc, _ = bancada
    wire = WireViewport()
    cdp = tela.CDP(wire)
    monkeypatch.setattr(tela.CDP, "abrir", AsyncMock(return_value=cdp))
    falhar_captura(monkeypatch, cdp, falha)
    s = await nova(bancada)
    s.fluxo = True
    if acao == "assumir":
        await assumir_aparelho(c, s, wire, monkeypatch)
    elif acao == "aba":
        await assumir_fake(s, monkeypatch)
        await svc.entrada(s, s.token, router.Aba(tipo="aba", aba="t1"))
    gen = svc.eventos(s)
    try:
        assert (await anext(gen))["event"] == "estado"
        assert (await asyncio.wait_for(anext(gen), 1))["event"] == "quadro"
        assert not wire.fechado
    finally:
        await gen.aclose()


async def test_tamanho_com_posse_reaplica_viewport_e_descarta_quadros(viewport_real, monkeypatch):
    c, svc, s, wire = viewport_real
    posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    token = s.token
    geracao = s.cdp.geracao
    gen = svc.eventos(s)
    base = f"/api/tela-agente/sessoes/{s.id}"
    try:
        assert (await anext(gen))["event"] == "estado"
        velho = json.loads((await anext(gen))["data"])
        r = await c.post(base + "/tamanho", headers=headers, json={"largura": 700, "altura": 390})
        assert r.status_code == 200 and r.json() == {"ajustado": True}
        assert wire.tamanho == s.cdp.viewport == (700, 390)
        assert s.cdp.geracao == geracao + 1
        assert not s.quadros and s.token == token and s.posse is posse
        posse.fechar.assert_not_awaited()
        tela.Posse.abrir.assert_awaited_once()
        r = await c.post(
            base + "/entrada",
            headers=headers,
            json={"tipo": "clique", "quadro": velho["id"], "x": 0.5, "y": 0.5},
        )
        assert r.status_code == 409
        novo = json.loads((await asyncio.wait_for(anext(gen), 2))["data"])
        assert novo["viewport"] == {"largura": 700, "altura": 390}
        assert (novo["largura"], novo["altura"]) == (1400, 780)
    finally:
        await gen.aclose()


@pytest.mark.parametrize("controle", ["sem-posse", "ausente", "errado", "perdido", "devolvido"])
async def test_tamanho_recusa_como_entrada_sem_controle(viewport_real, monkeypatch, controle):
    c, _, s, wire = viewport_real
    headers = {}
    base = f"/api/tela-agente/sessoes/{s.id}"
    if controle != "sem-posse":
        posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
        if controle == "ausente":
            headers = {}
        elif controle == "errado":
            headers = {"X-Tela-Controle": "incorreto"}
        elif controle == "perdido":
            posse.p.returncode = 1
        elif controle == "devolvido":
            assert (await c.post(base + "/devolver", headers=headers)).status_code == 200
    s.quadros["velho"] = (time.monotonic(), "t1", *wire.tamanho)
    tamanho = wire.tamanho
    wire.sent.clear()
    entrada = await c.post(base + "/entrada", headers=headers, json={"tipo": "texto", "texto": "x"})
    r = await c.post(base + "/tamanho", headers=headers, json={"largura": 700, "altura": 390})
    assert r.status_code == entrada.status_code == (409 if controle == "perdido" else 403)
    assert r.json() == entrada.json()
    assert wire.tamanho == tamanho and not wire.sent
    assert "velho" in s.quadros


@pytest.mark.parametrize("saida", ["devolver", "inatividade", "sem-fluxo", "cdp"])
async def test_override_e_retirada_antes_da_trava(viewport_real, monkeypatch, saida):
    c, svc, s, wire = viewport_real
    s.quadros["velho"] = (time.monotonic(), "t1", 1920, 1080)
    posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    assert not s.quadros
    assert wire.tamanho == (390, 700)
    override = next(m for m in wire.sent if m["method"] == "Emulation.setDeviceMetricsOverride")
    assert override["params"] == {
        "width": 390,
        "height": 700,
        "deviceScaleFactor": 2,
        "mobile": False,
    }
    gen = svc.eventos(s)
    assert (await anext(gen))["event"] == "estado"
    q = json.loads((await anext(gen))["data"])
    assert (q["largura"], q["altura"]) == (780, 1400)
    assert q["viewport"] == {"largura": 390, "altura": 700}
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/entrada",
        headers=headers,
        json={"tipo": "clique", "quadro": q["id"], "x": 0.5, "y": 0.25},
    )
    assert r.status_code == 200
    clique = next(m for m in wire.sent if m["method"] == "Input.dispatchMouseEvent")
    assert clique["params"]["x"] == 195 and clique["params"]["y"] == 175
    if saida == "devolver":
        assert (
            await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
        ).status_code == 200
    else:
        if saida == "inatividade":
            s.atividade -= tela.INATIVIDADE + 1
        elif saida == "sem-fluxo":
            await gen.aclose()
            assert wire.tamanho == (390, 700) and s.posse is posse
            s.fluxo_em -= tela.TOLERANCIA_QUEDA + 1
        else:
            await wire.queue.put(None)
        await asyncio.wait_for(s.vigia, 2)
    assert wire.tamanho == (1920, 1080) and s.token is None
    posse.fechar.assert_awaited_once()
    if saida == "cdp":
        assert wire.fechado
    else:
        assert any(m["method"] == "Emulation.clearDeviceMetricsOverride" for m in wire.sent)
    await gen.aclose()


async def test_override_piso_e_troca_de_aba(viewport_real, monkeypatch):
    c, svc, s, wire = viewport_real
    await assumir_aparelho(c, s, wire, monkeypatch, (200, 100))
    assert wire.tamanho == (320, 320)
    wire.sent.clear()
    await svc.entrada(s, s.token, router.Aba(tipo="aba", aba="t1"))
    methods = [m["method"] for m in wire.sent]
    assert methods.index("Emulation.clearDeviceMetricsOverride") < methods.index(
        "Target.detachFromTarget"
    )
    assert methods.index("Target.attachToTarget") < methods.index(
        "Emulation.setDeviceMetricsOverride"
    )
    assert wire.tamanho == (320, 320)


async def test_limpeza_recusada_fecha_cdp_antes_de_soltar(viewport_real, monkeypatch):
    c, _, s, wire = viewport_real
    posse, headers = await assumir_aparelho(c, s, wire, monkeypatch)
    wire.falhar_limpeza = True
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/devolver", headers=headers)
    assert r.status_code == 502 and wire.fechado
    posse.fechar.assert_awaited_once()


async def test_assumir_sem_corpo_preserva_viewport(viewport_real, monkeypatch):
    c, _, s, wire = viewport_real
    posse = AsyncMock()
    posse.p.returncode = None
    monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=posse))
    base = f"/api/tela-agente/sessoes/{s.id}"
    r = await c.post(base + "/assumir")
    assert r.status_code == 200 and wire.tamanho == (1920, 1080)
    assert (
        await c.post(base + "/devolver", headers={"X-Tela-Controle": r.json()["controle"]})
    ).status_code == 200
    assert not any(m["method"].startswith("Emulation.") for m in wire.sent)


async def test_quadro_em_processamento_nao_atravessa_redimensionamento(viewport_real):
    _, svc, s, wire = viewport_real
    gen = svc.eventos(s)
    assert (await anext(gen))["event"] == "estado"
    id_velho = next(m["id"] for m in wire.sent if m["method"] == "Page.startScreencast")
    try:
        async with s.operacao:
            proximo = asyncio.create_task(anext(gen))
            # O gerador já retirou o quadro antigo e aguarda a operação em curso.
            await asyncio.sleep(0.02)
            assert not proximo.done() and s.cdp.eventos.empty()
            await s.cdp.redimensionar((390, 700))
        e = await asyncio.wait_for(proximo, 2)
        q = json.loads(e["data"])
        assert q["largura"] == 780 and q["viewport"]["largura"] == 390
        assert wire.acks().count(("sid1", id_velho)) == 1
    finally:
        await gen.aclose()


async def test_assumir_falha_depois_de_aplicar_restaura_e_solta(viewport_real, monkeypatch):
    c, _, s, wire = viewport_real
    posse = AsyncMock()
    posse.p.returncode = None

    async def soltar():
        assert wire.tamanho == (1920, 1080)

    posse.fechar.side_effect = soltar
    monkeypatch.setattr(tela.Posse, "abrir", AsyncMock(return_value=posse))
    iniciar = s.cdp.iniciar_quadros
    tentativas = 0

    async def falhar_uma_vez():
        nonlocal tentativas
        tentativas += 1
        if tentativas == 1:
            raise RuntimeError("resposta perdida após aplicar métricas")
        await iniciar()

    monkeypatch.setattr(s.cdp, "iniciar_quadros", falhar_uma_vez)
    r = await c.post(
        f"/api/tela-agente/sessoes/{s.id}/assumir", json={"largura": 390, "altura": 700}
    )
    assert r.status_code == 502 and s.token is None
    posse.fechar.assert_awaited_once()
    assert s.cdp.viewport is None


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"largura": 390},
        {"largura": 0, "altura": 700},
        {"largura": 390.5, "altura": 700},
        {"largura": 100000, "altura": 700},
    ],
)
async def test_aparelho_invalido_nao_assume(bancada, monkeypatch, body):
    c, _, _ = bancada
    s = await nova(bancada)
    trava = AsyncMock()
    monkeypatch.setattr(tela.Posse, "abrir", trava)
    r = await c.post(f"/api/tela-agente/sessoes/{s.id}/assumir", json=body)
    assert r.status_code == 422
    trava.assert_not_awaited()
