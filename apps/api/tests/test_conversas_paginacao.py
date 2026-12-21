# ruff: noqa: F811 — bancada é fixture importada
"""Catálogo e cursores em banco e projetos descartáveis."""

from __future__ import annotations

import asyncio
import os
import time

import pytest
from fastapi.testclient import TestClient
from test_conversas_lista import ID_CUSTOM, _get, _meta, bancada  # noqa: F401
from test_conversas_rodada2 import _fala, _linha, _resposta, _texto

from db.store import GrupoBorgesDB
from services import conversas
from services.conversas_catalogo import CatalogoConversas
from services.conversas_leitura import ler_pagina
from services.operacao_conversa import mensagem_de_estacionar


def _sid(i):
    return f"{i:08x}-1234-4123-8123-123456789012"


def _criar(pasta, i, *, texto="assunto", quando=None, turnos=3):
    caminho = pasta / f"{_sid(i)}.jsonl"
    caminho.write_text(
        _linha({"type": "custom-title", "customTitle": texto}) + _fala(texto) * turnos
    )
    if quando is not None:
        os.utime(caminho, (quando, quando))
    return caminho


def _lista(client, **params):
    return client.get("/api/agents/pavan/conversas", params=params)


def _ids(corpo):
    return [c["id"] for c in corpo["conversas"]]


def test_catalogo_frio_nao_parseia_e_reinicio_reutiliza(bancada, monkeypatch):
    bancada.app.state.indexar_nos_testes = False
    original = conversas._absorver
    lidas = []
    monkeypatch.setattr(
        conversas, "_absorver", lambda resumo, linha: (lidas.append(linha), original(resumo, linha))
    )
    with TestClient(bancada.app) as client:
        frio = _lista(client, curtas=1).json()
        assert frio["indexando"] and frio["conversas"] == [] and not lidas
    catalogo = bancada.app.state.conversas_catalogo
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    assert lidas
    lidas.clear()
    novo = CatalogoConversas(GrupoBorgesDB(bancada.db.db_path))
    bancada.app.state.conversas_catalogo = novo
    with TestClient(bancada.app) as client:
        persistido = _lista(client, curtas=1).json()
        assert len(persistido["conversas"]) == 6 and persistido["indexando"]
    asyncio.run(novo.reconciliar("pavan", bancada.pasta))
    assert not lidas
    assert not novo.indexando("pavan", bancada.pasta)


def test_lista_keyset_empate_filtro_e_fim(bancada):
    agora = time.time()
    for i in range(40):
        _criar(bancada.pasta, i, texto="Alvo" if i < 25 else "outro", quando=agora)
    velha = _criar(bancada.pasta, 50, texto="Alvo", quando=agora - 400 * 86400, turnos=1)
    _meta(bancada, velha.stem, estrela=1)
    _meta(bancada, _sid(24), concluida=1)
    curta = _criar(bancada.pasta, 51, texto="Alvo", quando=agora, turnos=1)
    _meta(bancada, curta.stem, nota="guardada")
    esperados = [_sid(51)] + [_sid(i) for i in reversed(range(24))] + [_sid(50)]
    with TestClient(bancada.app) as client:
        p1 = _lista(client, q="alvo").json()
        assert len(p1["conversas"]) == 20
        cursor = p1["proximo_cursor"]
        p2 = _lista(client, q="alvo", cursor=cursor).json()
        assert _ids(p1) + _ids(p2) == esperados
        assert p2["proximo_cursor"] is None
        assert _lista(client, q="alvo", cursor=cursor).json() == p2
        assert _lista(client, q="outro", cursor=cursor).status_code == 400
        assert _lista(client, q="alvo", cursor="invalido").status_code == 400
        assert (
            client.get(
                "/api/agents/daniel/conversas", params={"q": "alvo", "cursor": cursor}
            ).status_code
            == 400
        )
        assert _lista(client, limite=0).status_code == 422
        assert _ids(_lista(client, filtro="concluidas", q="alvo").json()) == [_sid(24)]
        assert _ids(_lista(client, filtro="estrela", q="alvo").json()) == [_sid(50)]


def test_inclusao_concorrente_acima_e_mudanca_na_cauda(bancada):
    agora = time.time()
    for i in range(5):
        _criar(bancada.pasta, i, texto="Concorrência", quando=agora - i)
    with TestClient(bancada.app) as client:
        primeira = _lista(client, q="concorrencia", limite=2).json()
        cursor = primeira["proximo_cursor"]
        _criar(bancada.pasta, 10, texto="Concorrência", quando=agora + 1)
        segunda = _lista(client, q="concorrencia", limite=2, cursor=cursor).json()
        assert _ids(primeira) + _ids(segunda) == [_sid(i) for i in range(4)]
        _criar(bancada.pasta, 11, texto="Concorrência", quando=agora - 3.5)
        assert _lista(client, q="concorrencia", limite=2, cursor=cursor).status_code == 409


def test_catalogo_append_truncate_replace_rename_delete_e_meta(bancada, monkeypatch):
    catalogo = bancada.app.state.conversas_catalogo
    caminho = _criar(bancada.pasta, 70)
    _meta(bancada, caminho.stem, estrela=1, concluida=1, renomeada="Nome", nota="Nota")
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    original = conversas._absorver
    lidas = []
    monkeypatch.setattr(
        conversas, "_absorver", lambda resumo, linha: (lidas.append(linha), original(resumo, linha))
    )
    with caminho.open("a") as f:
        f.write(_fala("append"))
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    assert len(lidas) == 1
    caminho.write_text(_fala("truncada"))
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    assert len(lidas) == 2
    ficha = catalogo.ficha("pavan", bancada.pasta, caminho.stem, {}, set(), caminho, caminho.stat())
    assert ficha["turnos"] == 1
    substituto = _criar(bancada.pasta, 71, texto="substituta", turnos=4)
    substituto.replace(caminho)
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    itens = _get(bancada, filtro="concluidas")["conversas"]
    item = next(c for c in itens if c["id"] == caminho.stem)
    assert (item["turnos"], item["estrela"], item["titulo"], item["nota"]) == (
        4,
        True,
        "Nome",
        "Nota",
    )
    renomeado = caminho.with_name(f"{_sid(72)}.jsonl")
    caminho.rename(renomeado)
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    assert renomeado.stem in _ids(_get(bancada))
    assert caminho.stem not in _ids(_get(bancada, filtro="concluidas"))
    renomeado.unlink()
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    assert renomeado.stem not in _ids(_get(bancada))
    assert asyncio.run(bancada.db.conversa_meta_do_agente("pavan"))[caminho.stem]["estrela"] == 1


def _ler(caminho, cursor=None, limite=2):
    return ler_pagina(
        caminho, caminho.stat(), limite, slug="pavan", session_id=caminho.stem, cursor=cursor
    )


def test_leitura_paginas_vazias_grupo_limite_e_append(tmp_path, monkeypatch):
    # Uma janela pequena força a busca da fala anterior e uma resposta com
    # vários blocos a cruzarem páginas, inclusive o pedido de estacionar.
    monkeypatch.setattr(conversas, "LEITURA_MAX_BYTES", 1024)
    monkeypatch.setattr(conversas, "_BLOCO_DO_FIM", 256)
    caminho = tmp_path / f"{_sid(100)}.jsonl"
    lixo = _linha(
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "x" * 2500}]}}
    )
    pedido = mensagem_de_estacionar("http://127.0.0.1:8000", "pavan")
    caminho.write_text(
        _fala("antiga")
        + _resposta("a", _texto("resposta antiga"))
        + lixo * 3
        + _fala(pedido)
        + lixo * 3
        + _resposta("oculta", _texto("resposta interna"))
        + _fala("nova")
        + _resposta("b", _texto("parte um"))
        + lixo * 3
        + _resposta("b", _texto("parte dois"))
        + _fala("última")
        + _resposta("c", _texto("fim"))
    )
    pagina, cursor = _ler(caminho)
    paginas = [pagina]
    vazias = 0
    with caminho.open("a") as f:
        f.write(_fala("append posterior"))
    for _ in range(250):
        if cursor is None:
            break
        anterior = cursor
        pagina, cursor = _ler(caminho, cursor)
        repetida, cursor_repetido = _ler(caminho, anterior)
        assert pagina == repetida and cursor == cursor_repetido
        assert len(pagina) <= 2
        vazias += not pagina
        paginas.append(pagina)
    assert cursor is None and vazias > 0
    assert [m["texto"] for p in reversed(paginas) for m in p] == [
        "antiga",
        "resposta antiga",
        "nova",
        "parte um\n\nparte dois",
        "última",
        "fim",
    ]


@pytest.mark.parametrize("mudanca", ["truncate", "replace", "delete"])
def test_cursor_leitura_invalida_mutacao(bancada, mudanca):
    caminho = _criar(bancada.pasta, 81, turnos=10)
    url = f"/api/agents/pavan/conversas/{caminho.stem}/leitura"
    with TestClient(bancada.app) as client:
        primeira = client.get(url, params={"limite": 1}).json()
        cursor = primeira["proximo_cursor"]
        assert cursor and primeira["mais_antigas"]
        assert client.get(url, params={"cursor": "invalid"}).status_code == 400
        assert (
            client.get(
                f"/api/agents/pavan/conversas/{ID_CUSTOM}/leitura", params={"cursor": cursor}
            ).status_code
            == 400
        )
        if mudanca == "truncate":
            caminho.write_text(_fala("encurtada"))
        elif mudanca == "replace":
            novo = _criar(bancada.pasta, 82, turnos=20)
            novo.replace(caminho)
        else:
            caminho.unlink()
        assert client.get(url, params={"cursor": cursor}).status_code == 409


def test_checkpoint_de_importacao_incompleta_reinicia_no_offset(bancada, monkeypatch):
    from services import conversas_catalogo

    catalogo = bancada.app.state.conversas_catalogo
    caminho = _criar(bancada.pasta, 99, turnos=100)
    monkeypatch.setattr(conversas_catalogo, "_LOTE_BYTES", 256)
    row = catalogo._lote("pavan", bancada.pasta, caminho.stem, caminho, None)
    assert 0 < row["lido_ate"] < row["tamanho"] and not row["pronto"]
    bancada.app.state.indexar_nos_testes = False
    with TestClient(bancada.app) as client:
        frio = _lista(client, curtas=1).json()
        assert frio["indexando"] and caminho.stem not in _ids(frio)
    original = conversas._iterar_linhas_completas
    inicios = []

    def ler(arquivo, inicio, limite):
        if arquivo.name == str(caminho):
            inicios.append(inicio)
        yield from original(arquivo, inicio, limite)

    monkeypatch.setattr(conversas, "_iterar_linhas_completas", ler)
    novo = CatalogoConversas(GrupoBorgesDB(bancada.db.db_path))
    asyncio.run(novo.reconciliar("pavan", bancada.pasta))
    assert inicios[0] == row["lido_ate"]
    assert (
        novo.ficha("pavan", bancada.pasta, caminho.stem, {}, set(), caminho, caminho.stat())[
            "turnos"
        ]
        == 100
    )


def test_pendencias_so_pagina_exceto_filtro(bancada, monkeypatch):
    from services import briefing_retorno

    for i in range(30):
        _criar(bancada.pasta, i, texto="Pendências")
    chamadas = []

    def pendencia(arquivos, *, ate, agora, prazo=None):
        chamadas.append(ate)
        return 1

    monkeypatch.setattr(briefing_retorno, "pendencia", pendencia)
    with TestClient(bancada.app) as client:
        assert len(_lista(client, q="pendencias", limite=5).json()["conversas"]) == 5
        assert len(chamadas) == 5
        chamadas.clear()
        assert (
            len(_lista(client, q="pendencias", filtro="pendencia", limite=5).json()["conversas"])
            == 5
        )
        assert len(chamadas) == 30


@pytest.mark.parametrize("ja_indexado", [False, True])
def test_arquivo_ilegivel_nao_bloqueia_os_saudaveis(bancada, monkeypatch, ja_indexado):
    from pathlib import Path

    catalogo = bancada.app.state.conversas_catalogo
    bancada.app.state.indexar_nos_testes = False
    agora = time.time()
    ruim = _criar(bancada.pasta, 200, texto="ilegível", quando=agora + 100)
    if ja_indexado:
        asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
        with ruim.open("a") as arquivo:
            arquivo.write(_fala("append antes da falha"))
        os.utime(ruim, (agora + 100, agora + 100))
    original = Path.open
    bloqueado = True
    tentativas = 0

    def abrir(path, *args, **kwargs):
        nonlocal tentativas
        if path == ruim and args and args[0] == "rb" and bloqueado:
            tentativas += 1
            raise PermissionError("JSONL ilegível na bancada")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", abrir)
    saudaveis = []
    for rodada in range(3):
        saudaveis.append(_criar(bancada.pasta, 210 + rodada, quando=agora - rodada).stem)
        asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
        assert tentativas == rodada + 1  # uma tentativa por rodada, sem loop
        corpo = _get(bancada, curtas=1)
        assert corpo["indexando"] is True and corpo["erros_indexacao"] == 1
        assert set(saudaveis) <= set(_ids(corpo))
        assert ruim.stem not in _ids(corpo)
    bloqueado = False
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    corpo = _get(bancada, curtas=1)
    assert corpo["indexando"] is False and corpo["erros_indexacao"] == 0
    assert {ruim.stem, *saudaveis} <= set(_ids(corpo))
    assert next(c for c in corpo["conversas"] if c["id"] == ruim.stem)["turnos"] == 3 + ja_indexado


def test_atual_fora_da_pagina_sem_alterar_cursor_ou_filtro(bancada):
    from services.claude_runtime import ClaudeRuntime

    agora = time.time()
    atual = _criar(bancada.pasta, 300, texto="Conversa atual", quando=agora - 2 * 86400)
    for i in range(25):
        _criar(bancada.pasta, 310 + i, texto="Mais recente", quando=agora - i)
    bancada.atuais["pavan"] = ID_CUSTOM  # o runtime confirmado tem precedência
    bancada.processos["pavan"] = ClaudeRuntime(atual.stem, "idle")
    with TestClient(bancada.app) as client:
        p1 = _lista(client).json()
        assert len(p1["conversas"]) == 20 and atual.stem not in _ids(p1)
        assert p1["conversa_atual"]["id"] == atual.stem and p1["conversa_atual"]["atual"]
        assert p1["conversa_atual"]["titulo"] == "Conversa atual"
        p2 = _lista(client, cursor=p1["proximo_cursor"]).json()
        assert set(_ids(p1)).isdisjoint(_ids(p2))
        assert p2["conversa_atual"] == next(c for c in p2["conversas"] if c["atual"])
        apenas_estrelas = _lista(client, filtro="estrela").json()
        assert apenas_estrelas["conversas"] == []
        assert apenas_estrelas["conversa_atual"]["id"] == atual.stem


@pytest.mark.parametrize("idade_dias", [0, 40])
def test_atual_parcial_sem_importacao_e_fora_dos_30_dias(bancada, monkeypatch, idade_dias):
    from services.claude_runtime import ClaudeRuntime

    catalogo = bancada.app.state.conversas_catalogo
    bancada.app.state.indexar_nos_testes = False
    atual = _criar(bancada.pasta, 400, quando=time.time() - idade_dias * 86400)
    _meta(bancada, atual.stem, renomeada="Título do Rica", nota="nota")
    bancada.processos["pavan"] = ClaudeRuntime(atual.stem, "idle")

    def proibido(*args, **kwargs):
        raise AssertionError("A lista não deve parsear JSONL para obter a atual")

    with monkeypatch.context() as m:
        m.setattr(conversas, "_absorver", proibido)
        m.setattr(conversas, "ficha", proibido)
        frio = _get(bancada)
        assert frio["indexando"] and frio["conversas"] == []
        assert frio["conversa_atual"]["id"] == atual.stem
        assert frio["conversa_atual"]["titulo"] == "Título do Rica"
        assert frio["conversa_atual"]["nota"] == "nota"
        assert frio["conversa_atual"]["pendencia"] is None
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    with monkeypatch.context() as m:
        m.setattr(conversas, "_absorver", proibido)
        m.setattr(conversas, "ficha", proibido)
        pronto = _get(bancada)
        assert not pronto["indexando"]
        assert (atual.stem in _ids(pronto)) == (idade_dias == 0)
        assert pronto["conversa_atual"]["id"] == atual.stem
        # A sessão nova já foi confirmada, mas seu JSONL ainda não nasceu.
        bancada.processos["pavan"] = ClaudeRuntime(_sid(401), "idle")
        nasce = _get(bancada)["conversa_atual"]
        assert nasce["id"] == _sid(401) and nasce["bytes"] == 0 and nasce["atual"]


def test_busca_por_todas_palavras_em_titulo_e_nota(bancada):
    titulo = _criar(bancada.pasta, 500, texto="Téste da Cása")
    nota = _criar(bancada.pasta, 501, texto="Outro assunto")
    misto = _criar(bancada.pasta, 502, texto="Teste realizado")
    _criar(bancada.pasta, 503, texto="Só casa")
    _meta(bancada, nota.stem, nota="Téste da Cása")
    _meta(bancada, misto.stem, nota="na Casa")
    assert set(_ids(_get(bancada, q="  CASA   teste  "))) == {titulo.stem, nota.stem, misto.stem}
    assert _ids(_get(bancada, q="casa teste inexistente")) == []


def test_lista_desserializa_so_resumos_da_pagina_e_atual(bancada, monkeypatch):
    import json

    from services import briefing_retorno, conversas_catalogo
    from services.claude_runtime import ClaudeRuntime

    agora = time.time()
    atual = _criar(bancada.pasta, 600, texto="Projeção", quando=agora - 2 * 86400)
    for i in range(40):
        _criar(bancada.pasta, 610 + i, texto="Projeção", quando=agora - i)
    catalogo = bancada.app.state.conversas_catalogo
    asyncio.run(catalogo.reconciliar("pavan", bancada.pasta))
    # Simula resumos de conversas que editaram muitos arquivos, sem tocar em git real.
    caminhos = json.dumps([f"/temporario/arquivo-{i}" for i in range(800)])
    with catalogo.db._connect() as conn, conn:
        conn.execute(
            "UPDATE conversa_catalogo SET resumo=json_set(resumo, '$.arquivos', json(?))",
            (caminhos,),
        )
    bancada.app.state.indexar_nos_testes = False
    bancada.processos["pavan"] = ClaudeRuntime(atual.stem, "idle")
    original = conversas_catalogo._resumo
    desserializados = []

    def resumo(row):
        desserializados.append(row["session_id"])
        return original(row)

    monkeypatch.setattr(conversas_catalogo, "_resumo", resumo)
    monkeypatch.setattr(briefing_retorno, "pendencia", lambda *args, **kwargs: 0)
    corpo = _get(bancada, q="projecao")
    assert len(corpo["conversas"]) == 20
    assert len(desserializados) == 21
    assert set(desserializados) == {*_ids(corpo), atual.stem}
    assert corpo["conversa_atual"]["id"] == atual.stem
    desserializados.clear()
    corpo = _get(bancada, q="projecao", cursor=corpo["proximo_cursor"])
    assert set(desserializados) == {*_ids(corpo), atual.stem}
    assert len(desserializados) == 21
    desserializados.clear()
    ultima = _get(bancada, q="projecao", cursor=corpo["proximo_cursor"])
    assert _ids(ultima) == [atual.stem] and desserializados == [atual.stem]
    assert ultima["proximo_cursor"] is None


def test_ids_de_mensagens_iguais_e_grupo_estaveis_em_paginas(bancada):
    caminho = bancada.pasta / f"{_sid(700)}.jsonl"
    caminho.write_text(
        _fala("igual") * 2
        + _resposta("um", _texto("igual"))
        + _resposta("um", _texto("bloco"))
        + _resposta("dois", _texto("igual"))
    )
    url = f"/api/agents/pavan/conversas/{caminho.stem}/leitura"
    with TestClient(bancada.app) as client:
        p1 = client.get(url, params={"limite": 1}).json()
        mensagens = list(p1["mensagens"])
        cursor = p1["proximo_cursor"]
        while cursor:
            p = client.get(url, params={"limite": 1, "cursor": cursor}).json()
            repetida = client.get(url, params={"limite": 1, "cursor": cursor}).json()
            assert p == repetida
            mensagens[0:0] = p["mensagens"]
            cursor = p["proximo_cursor"]
        assert [m["texto"] for m in mensagens] == ["igual", "igual", "igual\n\nbloco", "igual"]
        assert len({m["id"] for m in mensagens}) == 4 and all(m["id"] for m in mensagens)
        with caminho.open("a") as arquivo:
            arquivo.write(_resposta("dois", _texto("continuação")))
        nova = client.get(url, params={"limite": 1}).json()["mensagens"][0]
        assert nova["id"] == mensagens[-1]["id"]
        assert nova["texto"] == "igual\n\ncontinuação"


def test_git_lento_nao_segura_lista_nem_atual_e_cache_recupera(bancada, tmp_path, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from services import briefing_retorno

    # Três repos diferentes, como no Bambu. Dois na página e o terceiro na
    # conversa atual fora da página. Nenhum comando git real nesta regressão.
    raizes = [tmp_path / f"repo-{i}" for i in range(3)]
    caminhos = []
    for raiz in raizes:
        raiz.mkdir()
        (raiz / ".git").mkdir()
        arquivo = raiz / "editado.txt"
        arquivo.write_text("pendente")
        caminhos.append(str(arquivo))

    def conversa(i, arquivos, quando):
        caminho = _criar(bancada.pasta, i, texto="Git lento", quando=quando)
        with caminho.open("a") as f:
            f.write(
                _linha(
                    {
                        "type": "file-history-snapshot",
                        "snapshot": {
                            "trackedFileBackups": {arquivo: {} for arquivo in arquivos},
                        },
                    }
                )
            )
        os.utime(caminho, (quando, quando))
        return caminho

    agora = time.time()
    pagina = conversa(800, caminhos[:2], agora)
    atual = conversa(801, caminhos[2:], agora - 10)
    bancada.atuais["pavan"] = atual.stem
    asyncio.run(bancada.app.state.conversas_catalogo.reconciliar("pavan", bancada.pasta))
    bancada.app.state.indexar_nos_testes = False
    liberar = threading.Event()
    chamadas = []
    prazos = []
    original = briefing_retorno.pendencia

    def ler_status(raiz):
        chamadas.append(raiz)
        assert liberar.wait(timeout=3), "a regressão não deve aguardar Git na rota"
        return briefing_retorno._Status({"editado.txt": " M"}, ())

    def pendencia(*args, **kwargs):
        prazos.append(kwargs["prazo"])
        return original(*args, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(briefing_retorno, "_executor_status", executor)
        monkeypatch.setattr(briefing_retorno, "_status", {})
        monkeypatch.setattr(briefing_retorno, "_em_consulta", {})
        monkeypatch.setattr(briefing_retorno, "_ler_status", ler_status)
        monkeypatch.setattr(briefing_retorno, "pendencia", pendencia)
        monkeypatch.setattr(briefing_retorno, "ORCAMENTO_PENDENCIA_S", 0.1)
        try:
            with TestClient(bancada.app) as client:
                inicio = time.monotonic()
                resposta = _lista(client, limite=1, q="git lento")
                assert time.monotonic() - inicio < 1.0
                assert resposta.status_code == 200
                corpo = resposta.json()
                assert _ids(corpo) == [pagina.stem]
                assert corpo["conversas"][0]["pendencia"] is None
                assert corpo["conversa_atual"]["id"] == atual.stem
                assert corpo["conversa_atual"]["pendencia"] is None
                assert len(prazos) == 2 and prazos[0] == prazos[1]
                with briefing_retorno._trava:
                    futuros = dict(briefing_retorno._em_consulta)
                assert set(futuros) == {str(raiz) for raiz in raizes}
                # Outra requisição e o filtro não duplicam processos Git.
                assert _lista(client, limite=1, q="git lento").status_code == 200
                filtro = _lista(client, filtro="pendencia", q="git lento")
                assert filtro.status_code == 503 and "Git" in filtro.json()["detail"]
                with briefing_retorno._trava:
                    assert briefing_retorno._em_consulta == futuros
                liberar.set()
                for futuro in futuros.values():
                    futuro.result(timeout=3)
                assert set(chamadas) == set(raizes) and len(chamadas) == 3
                pronta = _lista(client, limite=1, q="git lento").json()
                assert pronta["conversas"][0]["pendencia"] == 2
                assert pronta["conversa_atual"]["pendencia"] == 1
                filtro = _lista(client, filtro="pendencia", q="git lento")
                assert filtro.status_code == 200 and _ids(filtro.json()) == [
                    pagina.stem,
                    atual.stem,
                ]
        finally:
            liberar.set()


def test_git_indisponivel_nao_e_pendencia_zero(bancada, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from services import briefing_retorno

    raiz = tmp_path / "repo-indisponivel"
    raiz.mkdir()
    (raiz / ".git").mkdir()
    caminho = _criar(bancada.pasta, 802, texto="Git indisponível")
    with caminho.open("a") as f:
        f.write(
            _linha(
                {
                    "type": "file-history-snapshot",
                    "snapshot": {
                        "trackedFileBackups": {str(raiz / "arquivo.txt"): {}},
                    },
                }
            )
        )
    with ThreadPoolExecutor(max_workers=1) as executor:
        monkeypatch.setattr(briefing_retorno, "_executor_status", executor)
        monkeypatch.setattr(briefing_retorno, "_status", {})
        monkeypatch.setattr(briefing_retorno, "_em_consulta", {})
        monkeypatch.setattr(briefing_retorno, "_ler_status", lambda raiz: None)
        with TestClient(bancada.app) as client:
            resposta = _lista(client, q="git indisponivel")
            assert resposta.status_code == 200
            assert resposta.json()["conversas"][0]["pendencia"] is None
            assert _lista(client, filtro="pendencia", q="git indisponivel").status_code == 503
        # O briefing força a leitura até quando a sonda terminou após o instante
        # usado pelo chamador, portanto o cache pode ter uma data mais recente.
        monkeypatch.setattr(
            briefing_retorno, "_ler_status", lambda raiz: briefing_retorno._Status({}, ())
        )
        assert briefing_retorno.status_do_repo(raiz, time.time() - 1, ttl=0) is not None
