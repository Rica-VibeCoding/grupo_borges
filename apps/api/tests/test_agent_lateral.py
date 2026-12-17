from __future__ import annotations

import asyncio
import base64
import json
import os
import time
from io import BytesIO
from pathlib import Path
from random import Random
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image

from config import get_settings
from db.store import GrupoBorgesDB
from routers import agents as agents_router
from services import claude_runtime, lateral

URL = "/api/agents/daniel/lateral"
SID = "3aa615f6-30e2-4d20-bfa8-4c09fb859adc"
OUTRO_SID = "92d91b0b-9b4f-4c97-b535-2d3839de23e1"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGM4kWIEAANWAV/oF4RSAAAAAElFTkSuQmCC"
)
GIF = base64.b64decode("R0lGODdhAQABAIEAAMhkMgAAAAAAAAAAACwAAAAAAQABAAAIBAABBAQAOw==")


@pytest.fixture
def app(tmp_path, monkeypatch, banco_fora_da_frota):
    caixa = tmp_path / "lateral"
    caixa.mkdir()
    monkeypatch.setenv("GB_LATERAL_DIR", str(caixa))
    monkeypatch.setattr(lateral, "ESPERA_POST_S", 0)
    monkeypatch.setattr(claude_runtime, "runtime_for_agent", AsyncMock(
        return_value=claude_runtime.ClaudeRuntime(SID, "busy"),
    ))
    db = GrupoBorgesDB(str(banco_fora_da_frota))
    db._sync_agents([{
        "slug": "daniel", "name": "Daniel", "role": "reviewer",
        "tmux_session": "daniel", "workspace_path": "/tmp/daniel", "model_default": "opus",
    }])
    app = FastAPI()
    app.state.db = db
    app.state.settings = get_settings()
    app.include_router(agents_router.router, prefix="/api/agents")
    return app


@pytest.fixture
async def client(app):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
def caixa(app):
    return Path(app.state.settings.lateral_dir)


def _pedido(pergunta="Qual era o arquivo?"):
    return {"id": str(uuid4()), "pergunta": pergunta}


def _pergunta(caixa, pedido):
    return caixa / f"{SID}.{pedido['id']}.pergunta"


def _responder(pergunta, *, ok=True, texto="Era o README.", **extras):
    resposta = pergunta.with_suffix(".resposta")
    temporario = resposta.with_suffix(".resposta.tmp")
    temporario.write_text(json.dumps({"ok": ok, "texto": texto, **extras}), encoding="utf-8")
    temporario.replace(resposta)
    return resposta


def _envelhecer(arquivo, segundos):
    antes = time.time() - segundos
    os.utime(arquivo, (antes, antes))


async def test_historico_le_so_a_sessao_atual_sem_exigir_sinal_de_vida(client, caixa):
    troca = {"pergunta": "O que aparece?", "resposta": "**Uma foto.**", "foto": True,
             "origem": "telegram", "quando": "2026-12-17T04:00:00.000Z"}
    (caixa / f"{SID}.historico.json").write_text(json.dumps([troca]), encoding="utf-8")
    atual = await client.get(URL)
    assert atual.status_code == 200
    assert atual.json() == {"sid": SID, "historico": [troca]}
    claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime(OUTRO_SID, "busy")
    assert (await client.get(URL)).json() == {"sid": OUTRO_SID, "historico": []}
    claude_runtime.runtime_for_agent.return_value = None
    assert (await client.get(URL)).json() == {"sid": None, "historico": []}


async def test_post_aguarda_resposta_e_limpa_a_caixa(client, caixa, monkeypatch):
    (caixa / f"{SID}.vivo").touch()
    monkeypatch.setattr(lateral, "ESPERA_POST_S", 2)
    pedido = _pedido()
    pergunta = _pergunta(caixa, pedido)

    async def mod():
        async with asyncio.timeout(1):
            while not pergunta.exists():  # noqa: ASYNC110 - simula a varredura do mod
                await asyncio.sleep(0.01)
        assert json.loads(pergunta.read_text()) == {"pergunta": pedido["pergunta"]}
        return _responder(pergunta, quando="2026-12-17T04:00:00.000Z")

    resultado, resposta = await asyncio.gather(client.post(URL, json=pedido), mod())
    assert resultado.status_code == 200
    assert resultado.json() == {
        "estado": "respondida", "ok": True, "texto": "Era o README.", "quando": "2026-12-17T04:00:00.000Z",
    }
    assert not pergunta.exists() and not resposta.exists()
    repetida = await client.get(f"{URL}/{pedido['id']}")
    assert repetida.status_code == 200
    assert repetida.json() == resultado.json()


async def test_get_consulta_resposta_tardia_com_erro_do_mod(client, caixa):
    vivo = caixa / f"{SID}.vivo"
    vivo.touch()
    pedido = _pedido("x" * 2000)
    post = await client.post(URL, json=pedido)
    consulta = f"{URL}/{pedido['id']}"
    get = await client.get(consulta)
    assert post.status_code == get.status_code == 202
    assert post.json() == get.json() == {"estado": "pensando"}

    vivo.unlink()
    pergunta = _pergunta(caixa, pedido)
    resposta = _responder(pergunta, ok=False, texto="Mande a primeira mensagem antes.")
    get = await client.get(consulta)
    assert get.status_code == 200
    assert get.json() == {
        "estado": "respondida", "ok": False, "texto": "Mande a primeira mensagem antes.",
    }
    assert not pergunta.exists() and not resposta.exists()
    repetida = await client.get(consulta)
    assert repetida.status_code == 200
    assert repetida.json() == get.json()


@pytest.fixture
def uploads(tmp_path, monkeypatch):
    base = tmp_path / "uploads"
    (base / "daniel").mkdir(parents=True)
    monkeypatch.setattr(agents_router, "_AGENT_UPLOADS_BASE", base)
    return base


@pytest.mark.parametrize(("formato", "conteudo"), [("png", PNG), ("gif", GIF)])
async def test_post_publica_foto_enviada_sem_entregar_ao_tmux(client, caixa, uploads, monkeypatch, formato, conteudo):
    (caixa / f"{SID}.vivo").touch()
    enviar = AsyncMock()
    monkeypatch.setattr(agents_router, "_send_tmux_or_409", enviar)

    upload = await client.post(
        "/api/agents/daniel/file/lateral", files={"file": (f"foto.{formato}", conteudo, f"image/{formato}")},
    )
    assert upload.status_code == 200
    imagem = Path(upload.json()["path"])
    assert imagem.parent == uploads / "daniel"
    assert imagem.suffix == ".jpg"
    with Image.open(imagem) as foto:
        assert foto.format == "JPEG"
        assert foto.size == (1, 1)
    enviar.assert_not_awaited()

    pedido = {**_pedido(), "imagem": str(imagem)}
    assert (await client.post(URL, json=pedido)).status_code == 202
    assert json.loads(_pergunta(caixa, pedido).read_text()) == {
        "pergunta": pedido["pergunta"], "imagem": str(imagem),
    }


@pytest.mark.parametrize("orientacao", [None, 6], ids=["sem-exif", "gira-90-graus"])
async def test_upload_lateral_reduz_foto_jpeg_pesada(client, uploads, orientacao):
    largura, altura = 4000, 3000
    ruido = Random(0).randbytes(largura * altura)
    buffer = BytesIO()
    with Image.frombytes("L", (largura, altura), ruido).convert("RGB") as foto:
        exif = foto.getexif()
        if orientacao is not None:
            exif[274] = orientacao
        foto.save(buffer, "JPEG", quality=85, exif=exif)
    assert buffer.tell() > 3 * 1024 * 1024

    upload = await client.post(
        "/api/agents/daniel/file/lateral",
        files={"file": ("iphone.jpg", buffer.getvalue(), "image/jpeg")},
    )

    assert upload.status_code == 200, upload.text
    resultado = upload.json()
    caminho = Path(resultado["path"])
    assert caminho.suffix == ".jpg"
    assert resultado["size"] == caminho.stat().st_size < 2.5 * 1024 * 1024
    with Image.open(caminho) as foto:
        assert foto.format == "JPEG"
        assert foto.size == ((1176, 1568) if orientacao else (1568, 1176))
        assert foto.getexif().get(274) is None


@pytest.mark.parametrize("indireto", [False, True], ids=["outro-agente", "link-para-fora"])
async def test_post_rejeita_imagem_fora_dos_uploads_do_agente(client, caixa, uploads, indireto):
    (caixa / f"{SID}.vivo").touch()
    imagem = uploads / "outro-agente" / "foto.png"
    imagem.parent.mkdir()
    imagem.write_bytes(PNG)
    if indireto:
        link = uploads / "daniel" / imagem.name
        link.symlink_to(imagem)
        imagem = link
    post = await client.post(URL, json={**_pedido(), "imagem": str(imagem)})
    assert post.status_code == 422
    assert not list(caixa.glob("*.pergunta"))


@pytest.mark.parametrize("nome", ["texto.txt", "foto.png"])
async def test_post_rejeita_arquivo_que_nao_e_imagem(client, caixa, uploads, nome):
    (caixa / f"{SID}.vivo").touch()
    arquivo = uploads / "daniel" / nome
    arquivo.write_text("Isto é um documento.")
    post = await client.post(URL, json={**_pedido(), "imagem": str(arquivo)})
    assert post.status_code == 422
    assert not list(caixa.glob("*.pergunta"))


async def test_resultado_final_fica_por_60_segundos_sem_reabrir_pergunta(client, caixa, monkeypatch):
    (caixa / f"{SID}.vivo").touch()
    pedido = _pedido()
    consulta = f"{URL}/{pedido['id']}"
    assert (await client.post(URL, json=pedido)).status_code == 202
    pergunta = _pergunta(caixa, pedido)
    resposta = _responder(pergunta)
    # O prazo de consulta começa na primeira entrega, mesmo com a resposta já na caixa.
    _envelhecer(pergunta, 80)
    _envelhecer(resposta, 75)
    primeira = await client.get(consulta)
    assert primeira.status_code == 200
    agora = time.time()
    reenvio = await client.post(URL, json=pedido)
    assert reenvio.status_code == 200
    assert reenvio.json() == primeira.json()
    assert not pergunta.exists() and not resposta.exists()
    assert (await client.post(URL, json=_pedido())).status_code == 202

    relogio = SimpleNamespace(time=lambda: agora + 59)
    monkeypatch.setattr(lateral, "time", relogio)
    lateral.faxinar(caixa)
    repetida = await client.get(consulta)
    assert repetida.status_code == 200
    assert repetida.json() == primeira.json()

    relogio.time = lambda: agora + 60
    assert (await client.get(consulta)).status_code == 404
    lateral.faxinar(caixa)
    assert not list(caixa.glob(f"{SID}.{pedido['id']}.*"))


@pytest.mark.parametrize("com_residuos", [False, True], ids=["sem-residuos", "com-residuos"])
async def test_post_reabre_id_com_resultado_vencido(client, caixa, monkeypatch, com_residuos):
    agora = int(time.time())
    monkeypatch.setattr(lateral, "time", SimpleNamespace(time=lambda: agora))
    (caixa / f"{SID}.vivo").touch()
    pedido = _pedido()
    consulta = f"{URL}/{pedido['id']}"
    pergunta = _pergunta(caixa, pedido)
    assert (await client.post(URL, json=pedido)).status_code == 202
    resposta = _responder(pergunta)
    assert (await client.get(consulta)).status_code == 200

    final = pergunta.with_suffix(".resultado")
    os.utime(final, (agora - 60, agora - 60))
    if com_residuos:
        pergunta.write_text(json.dumps({"pergunta": pedido["pergunta"]}), encoding="utf-8")
        _responder(pergunta)

    pedido["pergunta"] = "Qual era o comando?"
    reenvio = await client.post(URL, json=pedido)
    assert reenvio.status_code == 202
    assert reenvio.json() == {"estado": "pensando"}
    assert json.loads(pergunta.read_text()) == {"pergunta": pedido["pergunta"]}
    assert not final.exists() and not resposta.exists()


@pytest.mark.parametrize("sufixo", [".resposta", ".resultado"])
async def test_get_retorna_404_se_arquivo_some_antes_da_leitura(app, client, caixa, monkeypatch, sufixo):
    (caixa / f"{SID}.vivo").touch()
    pedido = _pedido()
    consulta = f"{URL}/{pedido['id']}"
    pergunta = _pergunta(caixa, pedido)
    assert (await client.post(URL, json=pedido)).status_code == 202
    resposta = _responder(pergunta)
    if sufixo == ".resultado":
        assert (await client.get(consulta)).status_code == 200
    else:
        _envelhecer(pergunta, 610)
        _envelhecer(resposta, 605)

    arquivo = pergunta.with_suffix(sufixo)
    ler = Path.read_text

    def apagar_antes_de_ler(caminho, *args, **kwargs):
        if caminho == arquivo:
            caminho.unlink()
        return ler(caminho, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", apagar_antes_de_ler)
    transporte = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transporte, base_url="http://test") as cliente:
        get = await cliente.get(consulta)
    assert not arquivo.exists()
    assert get.status_code == 404
    assert get.json() == {"detail": "lateral_nao_encontrada"}
    assert not pergunta.with_suffix(".resultado").exists()


async def test_post_exige_sinal_recente_da_sessao_confirmada(client, caixa):
    (caixa / f"{OUTRO_SID}.vivo").touch()
    vivo = caixa / f"{SID}.vivo"
    vivo.touch()
    _envelhecer(vivo, 31)
    post = await client.post(URL, json=_pedido())
    assert post.status_code == 409
    assert post.json() == {"detail": "mod_ausente"}
    assert not list(caixa.glob("*.pergunta"))


@pytest.mark.parametrize("runtime", [None, claude_runtime.ClaudeRuntime(None, None)])
async def test_post_nao_confia_em_sessao_do_banco(client, app, caixa, monkeypatch, runtime):
    (caixa / f"{SID}.vivo").touch()
    claude_runtime.runtime_for_agent.return_value = runtime
    buscar_banco = AsyncMock(return_value=SID)
    monkeypatch.setattr(app.state.db, "latest_jsonl_session_id", buscar_banco)
    post = await client.post(URL, json=_pedido())
    assert post.status_code == 409
    assert post.json() == {"detail": "mod_ausente"}
    buscar_banco.assert_not_awaited()
    assert not list(caixa.glob("*.pergunta"))


async def test_so_uma_pergunta_pendente_por_sessao(client, caixa):
    (caixa / f"{SID}.vivo").touch()
    resultados = await asyncio.gather(*(client.post(URL, json=_pedido()) for _ in range(2)))
    assert sorted(r.status_code for r in resultados) == [202, 409]
    assert next(r for r in resultados if r.status_code == 409).json() == {"detail": "lateral_em_curso"}
    pendente, = caixa.glob("*.pergunta")
    _responder(pendente)
    assert (await client.post(URL, json=_pedido())).status_code == 202


async def test_get_expira_e_limpa_inclusive_uma_resposta_fora_do_prazo(client, caixa):
    (caixa / f"{SID}.vivo").touch()
    pedido = _pedido()
    assert (await client.post(URL, json=pedido)).status_code == 202
    pergunta = _pergunta(caixa, pedido)
    _envelhecer(pergunta, 91)
    resposta = _responder(pergunta)
    get = await client.get(f"{URL}/{pedido['id']}")
    assert get.status_code == 200
    assert get.json() == {"estado": "falhou", "texto": "A resposta lateral não chegou em 90 segundos."}
    assert not pergunta.exists() and not resposta.exists()
    repetida = await client.get(f"{URL}/{pedido['id']}")
    assert repetida.status_code == 200
    assert repetida.json() == get.json()


async def test_get_usa_o_sid_atual_depois_do_clear(client, caixa):
    (caixa / f"{SID}.vivo").touch()
    pedido = _pedido()
    assert (await client.post(URL, json=pedido)).status_code == 202
    resposta = _responder(_pergunta(caixa, pedido))
    claude_runtime.runtime_for_agent.return_value = claude_runtime.ClaudeRuntime(OUTRO_SID, "idle")
    assert (await client.get(f"{URL}/{pedido['id']}")).status_code == 404
    assert resposta.exists()


@pytest.mark.parametrize("pedido", [_pedido(""), _pedido("x" * 2001), {"id": "../../x", "pergunta": "oi"}])
async def test_valida_pergunta_e_uuid(client, pedido):
    assert (await client.post(URL, json=pedido)).status_code == 422
    assert (await client.get(f"{URL}/invalido")).status_code == 422


def test_faxina_remove_so_arquivos_antigos_da_caixa(caixa):
    pergunta = _pergunta(caixa, _pedido())
    antigos = [pergunta, pergunta.with_suffix(".resposta"), caixa / f"{SID}.vivo", caixa / "temp.tmp"]
    (caixa / "fotos").mkdir()
    antigos.append(caixa / "fotos" / "antiga.jpg")
    recente = caixa / f"{OUTRO_SID}.vivo"
    recente.touch()
    for arquivo in antigos:
        arquivo.touch()
        _envelhecer(arquivo, 601)
    lateral.faxinar(caixa)
    assert all(not arquivo.exists() for arquivo in antigos)
    assert recente.exists()
