"""Contas Claude desta máquina. Só stdlib; nenhuma credencial sai na resposta.

Extraído de apps/api/routers/contas.py para o painel independente da API.
As cotas usam stale-while-revalidate (60 s fresca, até 600 s em segundo plano).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen

_SECRETS_DIR = Path.home() / ".claude/secrets"
_CREDENTIALS_PATH = Path.home() / ".claude/.credentials.json"
_CLAUDE_CONFIG_PATH = Path.home() / ".claude.json"
_ARQUIVO_RE = re.compile(r"^cc-oauth-token-(?P<id>[a-z0-9]+)-(?P<data>\d{4}-\d{2}-\d{2})\.txt$")
_EMAIL_POR_ID = {"woodpro": "woodpromais@gmail.com", "incasa": "ricardo.incasa@gmail.com"}
_API_URL = "https://api.anthropic.com/v1/messages"
_CACHE_TTL_S = 60
_CACHE_VELHO_MAX_S = 600
_SONDAS = ThreadPoolExecutor(max_workers=4, thread_name_prefix="contas-sonda")
_TROCA_TRAVA = threading.Lock()
Cota = tuple[float | None, float | None, float | None, float | None, float | None, float | None]
_cota_cache: dict[str, tuple[float, Cota]] = {}
_revalidando: set[str] = set()
_revalidando_trava = threading.Lock()


class FalhaConta(Exception):
    def __init__(self, status: int, mensagem: str):
        super().__init__(mensagem)
        self.status, self.mensagem = status, mensagem


def _chaves_disponiveis(secrets_dir: Path | None = None) -> dict[str, Path]:
    encontradas: dict[str, tuple[str, Path]] = {}
    try:
        arquivos = sorted((secrets_dir if secrets_dir is not None else _SECRETS_DIR).iterdir())
    except OSError:
        return {}
    for arquivo in arquivos:
        casou = _ARQUIVO_RE.fullmatch(arquivo.name)
        if casou is None:
            continue
        conta_id, data = casou.group("id"), casou.group("data")
        if conta_id not in encontradas or data > encontradas[conta_id][0]:
            encontradas[conta_id] = (data, arquivo)
    return {conta_id: par[1] for conta_id, par in encontradas.items()}


def _fracao(bruto: str | None) -> float | None:
    try:
        valor = float(bruto) if bruto is not None else None
        return valor if valor is not None and math.isfinite(valor) else None
    except ValueError:
        return None


def _ler_cota(headers) -> Cota:
    # Ausência de janela (woodpro não manda 5h) é normal: volta null.
    prefixo = "anthropic-ratelimit-unified-"
    return tuple(_fracao(headers.get(prefixo + campo)) for campo in (
        "5h-utilization", "7d-utilization", "5h-reset", "7d-reset",
        "7d_oi-utilization", "7d_oi-reset"))


def _inferir_modelo(chave: str, modelo: str) -> tuple[int, Cota]:
    pedido = Request(_API_URL, method="POST", headers={
        "authorization": f"Bearer {chave}",
        "anthropic-beta": "oauth-2025-04-20", "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }, data=json.dumps({
        "model": modelo, "max_tokens": 4,
        "system": "You are Claude Code, Anthropic's official CLI for Claude.",
        "messages": [{"role": "user", "content": "oi"}],
    }).encode("utf-8"))
    try:
        resposta = urlopen(pedido, timeout=20)
    except HTTPError as erro:
        # urllib lança em 429, mas esses headers também trazem a cota.
        resposta = erro
    with resposta:
        return resposta.code, _ler_cota(resposta.headers)


def _inferir(chave: str) -> tuple[int, Cota]:
    status, cota = _inferir_modelo(chave, "claude-fable-5-2")
    if cota[1] is not None:
        return status, cota
    # Contas sem Fable podem responder 429 sem cota. Haiku recupera as
    # janelas gerais, mas não informa a janela semanal do Fable (7d_oi).
    status, cota = _inferir_modelo(chave, "claude-haiku-4-5-20251001")
    return status, (*cota[:4], None, None)


def _sondar(chave: str) -> Cota:
    return _inferir(chave)[1]


def _revalidar(conta_id: str, chave: str) -> None:
    try:
        cota = _sondar(chave)
        _cota_cache[conta_id] = (time.monotonic(), cota)
    except (OSError, HTTPException, ValueError):
        pass  # Falha de rede preserva a cota velha até o teto do cache.
    finally:
        with _revalidando_trava:
            _revalidando.discard(conta_id)


def _cota_com_cache(conta_id: str, chave: str) -> tuple[Cota, bool]:
    guardado = _cota_cache.get(conta_id)
    if guardado is not None:
        idade = time.monotonic() - guardado[0]
        if idade < _CACHE_TTL_S:
            return guardado[1], False
        if idade < _CACHE_VELHO_MAX_S:
            with _revalidando_trava:
                ja_em_voo = conta_id in _revalidando
                _revalidando.add(conta_id)
            if not ja_em_voo:
                _SONDAS.submit(_revalidar, conta_id, chave)
            return guardado[1], True
    try:
        cota = _sondar(chave)
    except (OSError, HTTPException, ValueError):
        return (None, None, None, None, None, None), False
    _cota_cache[conta_id] = (time.monotonic(), cota)
    return cota, False


def _ler_json(caminho: Path) -> dict:
    try:
        valor = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return valor if isinstance(valor, dict) else {}


def _ler_conta_ativa() -> dict | None:
    oauth = _ler_json(_CLAUDE_CONFIG_PATH).get("oauthAccount")
    if not isinstance(oauth, dict):
        return None
    email, display = oauth.get("emailAddress"), oauth.get("displayName")
    if not isinstance(email, str) or not email:
        return None
    return {"email": email, "display_name": display if isinstance(display, str) else None}


def listar_contas() -> dict:
    legiveis = []
    for conta_id, arquivo in sorted(_chaves_disponiveis().items()):
        try:
            legiveis.append((conta_id, arquivo.read_text(encoding="utf-8").strip()))
        except (OSError, UnicodeError):
            continue
    cotas = list(_SONDAS.map(lambda par: _cota_com_cache(*par), legiveis))
    contas = []
    for (conta_id, _), (cota, _) in zip(legiveis, cotas, strict=True):
        contas.append({
            "id": conta_id, "email": _EMAIL_POR_ID.get(conta_id, conta_id),
            "rotulo": _EMAIL_POR_ID.get(conta_id, conta_id),
            **dict(zip(("cota_5h", "cota_7d", "reset_5h", "reset_7d",
                        "cota_fable", "reset_fable"), cota, strict=True)),
        })
    return {"ativa": _ler_conta_ativa(), "contas": contas,
            "revalidando": any(velha for _, velha in cotas)}


def _escrever_atomico(caminho: Path, conteudo: str) -> None:
    # Temporário único e 0600 desde a criação, inclusive no backup.
    temporario = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=caminho.parent,
                                         prefix=caminho.name + ".", delete=False) as handle:
            temporario = Path(handle.name)
            handle.write(conteudo)
        os.replace(temporario, caminho)
    finally:
        if temporario is not None:
            temporario.unlink(missing_ok=True)


def trocar_conta(conta_id: str) -> dict:
    # Serializa as duas escritas; nenhum POST usa validação em cache.
    with _TROCA_TRAVA:
        _trocar_conta(conta_id)
        return listar_contas()


def _trocar_conta(conta_id: str) -> None:
    arquivo = _chaves_disponiveis().get(conta_id)
    if arquivo is None:
        raise FalhaConta(404, f"conta desconhecida: {conta_id}")
    try:
        chave = arquivo.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as erro:
        raise FalhaConta(409, "chave ilegível") from erro
    if not chave:
        raise FalhaConta(409, "a chave dessa conta não autentica mais")
    try:
        status, cota = _inferir(chave)
    except (OSError, HTTPException, ValueError) as erro:
        raise FalhaConta(409, "não deu pra validar a chave") from erro
    if status == 401:
        raise FalhaConta(409, "a chave dessa conta não autentica mais")
    if status not in (200, 429):
        raise FalhaConta(409, "não deu pra validar a chave")

    agora = int(time.time())
    atual, config = _ler_json(_CREDENTIALS_PATH), _ler_json(_CLAUDE_CONFIG_PATH)
    oauth = config.get("oauthAccount")
    email = _EMAIL_POR_ID.get(conta_id, conta_id)
    config["oauthAccount"] = {**(oauth if isinstance(oauth, dict) else {}),
                              "emailAddress": email, "displayName": email}
    expira = (agora + 360 * 86400) * 1000
    anterior = atual.get("claudeAiOauth")
    credencial = {"claudeAiOauth": {
        "accessToken": chave, "refreshToken": "", "expiresAt": expira,
        "refreshTokenExpiresAt": expira, "scopes": ["user:inference"],
        "subscriptionType": anterior.get("subscriptionType", "max") if isinstance(anterior, dict) else "max",
    }}
    try:
        _escrever_atomico(_CREDENTIALS_PATH.with_name(f".credentials.json.bak-{agora}"), json.dumps(atual))
        _escrever_atomico(_CREDENTIALS_PATH, json.dumps(credencial))
        _escrever_atomico(_CLAUDE_CONFIG_PATH, json.dumps(config))
    except OSError as erro:
        raise FalhaConta(409, "não foi possível gravar a conta nesta máquina") from erro
    _cota_cache[conta_id] = (time.monotonic(), cota)
