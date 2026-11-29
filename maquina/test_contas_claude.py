"""Contas com home temporário e urllib falso: nunca usa chave ou rede reais."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
import threading
import time
from urllib.error import HTTPError, URLError
from unittest.mock import Mock

import pytest

import contas_claude as contas


@pytest.fixture(autouse=True)
def bancada(tmp_path, monkeypatch):
    secrets = tmp_path / ".claude/secrets"
    secrets.mkdir(parents=True)
    monkeypatch.setattr(contas, "_SECRETS_DIR", secrets)
    monkeypatch.setattr(contas, "_CREDENTIALS_PATH", tmp_path / ".claude/.credentials.json")
    monkeypatch.setattr(contas, "_CLAUDE_CONFIG_PATH", tmp_path / ".claude.json")
    monkeypatch.setattr(contas, "_cota_cache", {})
    monkeypatch.setattr(contas, "_revalidando", set())
    monkeypatch.setattr(contas, "urlopen", Mock(side_effect=AssertionError("Rede real proibida")))
    with ThreadPoolExecutor(max_workers=4) as pool:
        monkeypatch.setattr(contas, "_SONDAS", pool)
        yield tmp_path


def chave(conta_id="woodpro", data="2026-08-18"):
    arquivo = contas._SECRETS_DIR / f"cc-oauth-token-{conta_id}-{data}.txt"
    arquivo.write_text(f"teste-{conta_id}\n")
    return arquivo


def test_descoberta_so_tokens_com_data_mais_nova():
    antiga = chave(data="2026-08-16")
    nova = chave()
    chave("incasa")
    (contas._SECRETS_DIR / "cc-oauth-token-woodpro-2026-08-19.txt.INVALIDO").write_text("falso")
    assert contas._chaves_disponiveis() == {"incasa": chave("incasa"), "woodpro": nova}
    assert antiga != nova


def test_janela_ausente_ou_invalida_e_null():
    assert contas._ler_cota({"anthropic-ratelimit-unified-7d-utilization": "0.19",
                             "anthropic-ratelimit-unified-7d-reset": "1791172800"}) == (
        None, 0.19, None, 1791172800.0, None, None)
    assert contas._ler_cota({"anthropic-ratelimit-unified-5h-utilization": "nan",
                             "anthropic-ratelimit-unified-5h-reset": "amanhã",
                             "anthropic-ratelimit-unified-7d_oi-utilization": "nan",
                             "anthropic-ratelimit-unified-7d_oi-reset": "amanhã"}) == (None,) * 6


@pytest.mark.parametrize("status", [200, 429])
def test_urllib_sonda_inclusive_headers_de_429(monkeypatch, status):
    headers = {"anthropic-ratelimit-unified-7d-utilization": "0.9"}

    def abrir(pedido, timeout):
        assert pedido.full_url == contas._API_URL and pedido.method == "POST"
        assert pedido.get_header("Authorization") == "Bearer teste"
        assert pedido.get_header("Anthropic-beta") == "oauth-2025-04-20"
        assert timeout == 20
        assert json.loads(pedido.data)["max_tokens"] == 4
        assert json.loads(pedido.data)["model"] == "claude-fable-5-2"
        if status == 429:
            raise HTTPError(pedido.full_url, status, "limite", headers, BytesIO(b"ignorado"))
        resposta = BytesIO(b"ignorado")
        resposta.code, resposta.headers = status, headers
        return resposta

    monkeypatch.setattr(contas, "urlopen", abrir)
    assert contas._inferir("teste") == (status, (None, 0.9, None, None, None, None))


@pytest.mark.parametrize("semanal_fable", ["0.09", None])
def test_conta_com_fable_usa_headers_e_cache_sem_haiku(monkeypatch, semanal_fable):
    chave()
    headers = {"anthropic-ratelimit-unified-5h-utilization": "0.1",
               "anthropic-ratelimit-unified-7d-utilization": "0.2",
               "anthropic-ratelimit-unified-5h-reset": "1791172000",
               "anthropic-ratelimit-unified-7d-reset": "1791172800"}
    if semanal_fable is not None:
        headers.update({"anthropic-ratelimit-unified-7d_oi-utilization": semanal_fable,
                        "anthropic-ratelimit-unified-7d_oi-reset": "1791172900"})

    def abrir(pedido, timeout):
        assert json.loads(pedido.data)["model"] == "claude-fable-5-2"
        resposta = BytesIO(b"ignorado")
        resposta.code, resposta.headers = 200, headers
        return resposta

    rede = Mock(side_effect=abrir)
    monkeypatch.setattr(contas, "urlopen", rede)
    resposta = contas.listar_contas()
    assert resposta["contas"][0] == {
        "id": "woodpro", "email": "woodpromais@gmail.com", "rotulo": "woodpromais@gmail.com",
        "cota_5h": 0.1, "cota_7d": 0.2, "reset_5h": 1791172000.0, "reset_7d": 1791172800.0,
        "cota_fable": 0.09 if semanal_fable is not None else None,
        "reset_fable": 1791172900.0 if semanal_fable is not None else None,
    }
    assert contas.listar_contas() == resposta
    assert rede.call_count == 1


@pytest.mark.parametrize("status_fable", [200, 429, 403, 500])
def test_sem_7d_no_fable_refaz_com_haiku_e_fable_fica_null(monkeypatch, status_fable):
    chave("incasa")
    modelos = []

    def abrir(pedido, timeout):
        modelo = json.loads(pedido.data)["model"]
        modelos.append(modelo)
        if modelo == "claude-fable-5-2":
            status, headers = status_fable, {}
        else:
            assert modelo == "claude-haiku-4-5-20251001"
            status = 200
            headers = {"anthropic-ratelimit-unified-5h-utilization": "0.3",
                       "anthropic-ratelimit-unified-7d-utilization": "0.4",
                       "anthropic-ratelimit-unified-5h-reset": "1791172000",
                       "anthropic-ratelimit-unified-7d-reset": "1791172800",
                       "anthropic-ratelimit-unified-7d_oi-utilization": "0.9",
                       "anthropic-ratelimit-unified-7d_oi-reset": "1791172900"}
        if status >= 400:
            raise HTTPError(pedido.full_url, status, "indisponível", headers, BytesIO(b"ignorado"))
        resposta = BytesIO(b"ignorado")
        resposta.code, resposta.headers = status, headers
        return resposta

    monkeypatch.setattr(contas, "urlopen", abrir)
    resposta = contas.listar_contas()
    assert resposta["contas"][0] == {
        "id": "incasa", "email": "ricardo.incasa@gmail.com", "rotulo": "ricardo.incasa@gmail.com",
        "cota_5h": 0.3, "cota_7d": 0.4, "reset_5h": 1791172000.0, "reset_7d": 1791172800.0,
        "cota_fable": None, "reset_fable": None,
    }
    assert contas.listar_contas() == resposta
    assert modelos == ["claude-fable-5-2", "claude-haiku-4-5-20251001"]


def test_lista_email_e_identidade_sem_expor_chave(monkeypatch):
    chave()
    chave("nova")
    monkeypatch.setattr(contas, "_sondar", lambda _: (None, 0.3, None, 200.0, None, None))
    contas._CLAUDE_CONFIG_PATH.write_text(json.dumps({"oauthAccount": {
        "emailAddress": "atual@teste", "displayName": "Atual"}}))
    resposta = contas.listar_contas()
    assert resposta["ativa"] == {"email": "atual@teste", "display_name": "Atual"}
    assert resposta["revalidando"] is False
    nova, woodpro = resposta["contas"]
    assert nova["email"] == "nova"
    assert woodpro == {"id": "woodpro", "email": "woodpromais@gmail.com",
                       "rotulo": "woodpromais@gmail.com",
                       "cota_5h": None, "cota_7d": 0.3, "reset_5h": None, "reset_7d": 200.0,
                       "cota_fable": None, "reset_fable": None}
    assert "teste-woodpro" not in json.dumps(resposta)


def test_leitura_fria_paralela_e_cache_fresco(monkeypatch):
    chave()
    chave("incasa")
    barreira = threading.Barrier(2)

    def sondar(_):
        barreira.wait(timeout=2)
        return (0.1, 0.2, 100.0, 200.0, 0.09, 300.0)

    sonda = Mock(side_effect=sondar)
    monkeypatch.setattr(contas, "_sondar", sonda)
    assert contas.listar_contas() == contas.listar_contas()
    assert sonda.call_count == 2


def test_stale_revalida_uma_vez_sem_bloquear(monkeypatch):
    chave()
    contas._cota_cache["woodpro"] = (time.monotonic() - 61, (0.1, 0.2, None, None, 0.09, 300.0))
    iniciou, libera = threading.Event(), threading.Event()

    def sondar(_):
        iniciou.set()
        assert libera.wait(2)
        return (0.9, 0.8, None, None, 0.19, 400.0)

    sonda = Mock(side_effect=sondar)
    monkeypatch.setattr(contas, "_sondar", sonda)
    try:
        resposta = contas.listar_contas()
        assert iniciou.wait(2)
        assert resposta["revalidando"] is True
        assert contas.listar_contas()["contas"][0]["cota_5h"] == 0.1
        assert resposta["contas"][0]["cota_fable"] == 0.09
        assert resposta["contas"][0]["reset_fable"] == 300.0
        assert sonda.call_count == 1
    finally:
        libera.set()
        contas._SONDAS.shutdown(wait=True)
    assert contas._revalidando == set()
    assert contas._cota_cache["woodpro"][1] == (0.9, 0.8, None, None, 0.19, 400.0)


def test_cache_velho_demais_espera_e_falha_de_rede_nao_oculta_conta(monkeypatch):
    chave()
    contas._cota_cache["woodpro"] = (time.monotonic() - 601, (0.1,) * 6)
    monkeypatch.setattr(contas, "_sondar", lambda _: (0.7,) * 6)
    assert contas.listar_contas()["contas"][0]["cota_5h"] == 0.7
    contas._cota_cache.clear()
    monkeypatch.setattr(contas, "_sondar", Mock(side_effect=URLError("sem rede")))
    resposta = contas.listar_contas()
    assert resposta["contas"][0]["cota_5h"] is None
    assert resposta["contas"][0]["cota_fable"] is None
    assert resposta["contas"][0]["reset_fable"] is None
    assert resposta["revalidando"] is False


def test_revalidacao_falha_preserva_valor(monkeypatch):
    contas._cota_cache["woodpro"] = (1.0, (0.4,) * 6)
    contas._revalidando.add("woodpro")
    monkeypatch.setattr(contas, "_sondar", Mock(side_effect=URLError("sem rede")))
    contas._revalidar("woodpro", "teste")
    assert contas._cota_cache["woodpro"] == (1.0, (0.4,) * 6)
    assert not contas._revalidando


def test_token_malformado_nao_vaza_em_erro_ou_resposta(monkeypatch):
    chave()
    monkeypatch.setattr(contas, "_inferir", Mock(side_effect=ValueError("cabeçalho com token privado")))
    resposta = contas.listar_contas()
    assert resposta["contas"][0]["cota_5h"] is None
    assert "token privado" not in json.dumps(resposta)
    with pytest.raises(contas.FalhaConta) as erro:
        contas.trocar_conta("woodpro")
    assert erro.value.status == 409 and "token privado" not in erro.value.mensagem


def test_chave_vazia_nao_chama_rede(monkeypatch):
    chave().write_text("\n")
    validar = Mock(side_effect=AssertionError("Não deve validar chave vazia"))
    monkeypatch.setattr(contas, "_inferir", validar)
    with pytest.raises(contas.FalhaConta) as erro:
        contas.trocar_conta("woodpro")
    assert erro.value.status == 409
    validar.assert_not_called()


@pytest.mark.parametrize("config_existe", [True, False])
@pytest.mark.parametrize("status", [200, 429])
def test_troca_valida_escreve_atomicamente_duas_fontes_e_backup(monkeypatch, config_existe, status):
    chave()
    anterior = {"claudeAiOauth": {"accessToken": "antiga", "subscriptionType": "pro"}}
    contas._CREDENTIALS_PATH.write_text(json.dumps(anterior))
    if config_existe:
        contas._CLAUDE_CONFIG_PATH.write_text(json.dumps({"outro": 42, "oauthAccount": {"org": "preservar"}}))
    validar = Mock(return_value=(status, (None, 0.3, None, 200.0, 0.09, 300.0)))
    monkeypatch.setattr(contas, "_inferir", validar)
    renomear = Mock(wraps=contas.os.replace)
    monkeypatch.setattr(contas.os, "replace", renomear)
    resposta = contas.trocar_conta("woodpro")
    credencial = json.loads(contas._CREDENTIALS_PATH.read_text())["claudeAiOauth"]
    config = json.loads(contas._CLAUDE_CONFIG_PATH.read_text())
    assert credencial["accessToken"] == "teste-woodpro" and credencial["subscriptionType"] == "pro"
    assert credencial["refreshToken"] == "" and credencial["scopes"] == ["user:inference"]
    assert config["oauthAccount"]["emailAddress"] == resposta["ativa"]["email"] == "woodpromais@gmail.com"
    if config_existe:
        assert config["outro"] == 42 and config["oauthAccount"]["org"] == "preservar"
    backup, = contas._CREDENTIALS_PATH.parent.glob(".credentials.json.bak-*")
    assert json.loads(backup.read_text()) == anterior
    assert renomear.call_count == 3
    for arquivo in (backup, contas._CREDENTIALS_PATH, contas._CLAUDE_CONFIG_PATH):
        assert arquivo.stat().st_mode & 0o777 == 0o600
    assert not list(contas._CREDENTIALS_PATH.parent.glob("*.tmp"))
    assert resposta["contas"][0]["cota_7d"] == 0.3
    assert resposta["contas"][0]["cota_fable"] == 0.09
    assert resposta["contas"][0]["reset_fable"] == 300.0
    contas.trocar_conta("woodpro")
    assert validar.call_count == 2  # POST valida mesmo com cota fresca.


@pytest.mark.parametrize("falha,status", [(401, 409), (403, 409), (500, 409), ("rede", 409),
                                         ("ilegivel", 409), ("desconhecida", 404)])
def test_troca_recusada_nao_muda_arquivos(monkeypatch, falha, status):
    arquivo = chave()
    contas._CREDENTIALS_PATH.write_text("credencial anterior")
    contas._CLAUDE_CONFIG_PATH.write_text("config anterior")
    if falha == "ilegivel":
        arquivo.unlink()
        arquivo.mkdir()
    validar = Mock(side_effect=URLError("sem rede")) if falha == "rede" else Mock(
        return_value=(falha, (None,) * 6))
    monkeypatch.setattr(contas, "_inferir", validar)
    with pytest.raises(contas.FalhaConta) as erro:
        contas.trocar_conta("naoexiste" if falha == "desconhecida" else "woodpro")
    assert erro.value.status == status
    assert contas._CREDENTIALS_PATH.read_text() == "credencial anterior"
    assert contas._CLAUDE_CONFIG_PATH.read_text() == "config anterior"
    assert not list(contas._CREDENTIALS_PATH.parent.glob("*.bak-*"))


def test_arquivo_atomico_falha_preserva_original_e_limpa_temporario(monkeypatch, tmp_path):
    alvo = tmp_path / "config.json"
    alvo.write_text("anterior")
    monkeypatch.setattr(contas.os, "replace", Mock(side_effect=OSError("disco")))
    with pytest.raises(OSError):
        contas._escrever_atomico(alvo, "novo")
    assert alvo.read_text() == "anterior"
    assert list(tmp_path.glob("config.json.*")) == []
