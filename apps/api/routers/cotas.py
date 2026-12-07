"""GET /api/cotas — a cota dos motores que não são da Anthropic: DeepSeek e Codex.

Ao lado das contas Claude no cartão da máquina (Rica, 06/12). Os dois números
vêm prontos da operadora, sem conta nossa (pedido dele):

- **DeepSeek** roda pelo plano OpenCode Go (`subir-frota.sh`, motor `opencode`).
  `GET opencode.ai/zen/go/v1/usage` é o endpoint documentado do Go e devolve as
  três janelas (5h, semana, mês) em porcentagem inteira. A chave é a mesma do
  boot, lida do cofre pelo mesmo regex.
- **Codex** é a assinatura ChatGPT da casa (a mesma conta do `claude-code-proxy`).
  `account/rateLimits/read` do `codex app-server` é a leitura oficial de cota do
  próprio Codex, a que alimenta o `/status` dele.

São da casa, não da máquina: a mesma leitura vale em qualquer aba. O cofre e a
conta do Codex moram na VPS; o cockpit do Arsenal aponta `GB_COTAS_ORIGEM` para a
API da VPS e repassa a leitura dela. Provedor que
não leu fica de fora da resposta, e a tela não desenha a aba dele.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from config import get_settings

router = APIRouter()

_COFRE = Path.home() / "repos" / "ze_claude" / "ze-shared" / "vault"
# O mesmo regex do motor `opencode` em `subir-frota.sh`.
_CHAVE_GO_RE = re.compile(r"oc_sk_c3f3[A-Za-z0-9_-]+")
_GO_USAGE_URL = "https://opencode.ai/zen/go/v1/usage"
_CODEX_TIMEOUT_S = 20
_CACHE_TTL_S = 60

_trava = threading.Lock()
_cache: tuple[float, list[dict]] | None = None
_chave_go: str | None = None


class Janela(BaseModel):
    rotulo: str
    # Fração 0..1 já gasta, como as contas Claude.
    cota: float
    reset: float | None = None


class Provedor(BaseModel):
    id: str
    nome: str
    plano: str
    janelas: list[Janela]


class CotasResposta(BaseModel):
    provedores: list[Provedor]


def _ler_chave_go() -> str | None:
    try:
        claro = subprocess.run(
            ["gpg", "--batch", "--quiet", "--passphrase-file", str(_COFRE / ".vault-key"),
             "--decrypt", str(_COFRE / "vault.gpg")],
            capture_output=True, text=True, timeout=15, check=False,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    casou = _CHAVE_GO_RE.search(claro)
    return casou.group(0) if casou else None


def _epoch_iso(valor: object) -> float | None:
    if not isinstance(valor, str):
        return None
    try:
        return datetime.fromisoformat(valor.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def janelas_do_go(corpo: dict) -> list[dict]:
    uso = corpo.get("usage") if isinstance(corpo, dict) else None
    if not isinstance(uso, dict):
        return []
    janelas = []
    # Sem a janela de 5h (Rica, 07/12): duas linhas, a altura das outras abas.
    for chave, rotulo in (("weekly", "7d"), ("monthly", "Mês")):
        medidor = uso.get(chave)
        pct = medidor.get("percent") if isinstance(medidor, dict) else None
        if isinstance(pct, (int, float)) and not isinstance(pct, bool):
            janelas.append({"rotulo": rotulo, "cota": pct / 100, "reset": _epoch_iso(medidor.get("resetsAt"))})
    return janelas


def _ler_deepseek() -> dict | None:
    global _chave_go
    for tentativa in range(2):
        if _chave_go is None:
            _chave_go = _ler_chave_go()
        if _chave_go is None:
            return None
        try:
            resposta = httpx.get(_GO_USAGE_URL, headers={"Authorization": f"Bearer {_chave_go}"}, timeout=15)
        except httpx.HTTPError:
            return None
        if resposta.status_code == 401 and tentativa == 0:
            _chave_go = None  # chave trocada no cofre: relê uma vez
            continue
        if resposta.status_code != 200:
            return None
        janelas = janelas_do_go(resposta.json())
        return {"id": "deepseek", "nome": "DeepSeek", "plano": "OpenCode Go", "janelas": janelas} if janelas else None
    return None


_ROTULO_POR_MINUTOS = {300: "5h", 10080: "7d"}
_PLANO_CODEX = {"plus": "ChatGPT Plus", "pro": "ChatGPT Pro", "prolite": "ChatGPT Pro Lite", "free": "ChatGPT Free"}


def janelas_do_codex(resultado: dict) -> tuple[list[dict], str | None]:
    limites = resultado.get("rateLimits") if isinstance(resultado, dict) else None
    if not isinstance(limites, dict):
        return [], None
    janelas = []
    for chave in ("primary", "secondary"):
        janela = limites.get(chave)
        if not isinstance(janela, dict):
            continue
        pct = janela.get("usedPercent")
        rotulo = _ROTULO_POR_MINUTOS.get(janela.get("windowDurationMins"))
        if rotulo and isinstance(pct, (int, float)) and not isinstance(pct, bool):
            reset = janela.get("resetsAt")
            janelas.append({"rotulo": rotulo, "cota": pct / 100, "reset": reset if isinstance(reset, (int, float)) else None})
    janelas.sort(key=lambda j: j["rotulo"] != "7d")
    return janelas, limites.get("planType")


def _ler_codex() -> dict | None:
    binario = shutil.which("codex")
    if binario is None:
        return None
    try:
        processo = subprocess.Popen(
            [binario, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
    except OSError:
        return None
    vigia = threading.Timer(_CODEX_TIMEOUT_S, processo.kill)
    vigia.start()
    try:
        def envia(mensagem: dict) -> None:
            processo.stdin.write(json.dumps(mensagem) + "\n")
            processo.stdin.flush()

        def espera(ident: int) -> dict | None:
            for linha in processo.stdout:
                try:
                    mensagem = json.loads(linha)
                except ValueError:
                    continue
                if mensagem.get("id") == ident:
                    return mensagem
            return None

        envia({"id": 1, "method": "initialize", "params": {"clientInfo": {"name": "cockpit", "title": "Cockpit", "version": "1"}}})
        if espera(1) is None:
            return None
        envia({"method": "initialized"})
        envia({"id": 2, "method": "account/rateLimits/read", "params": {}})
        resposta = espera(2)
    except (OSError, ValueError):
        return None
    finally:
        vigia.cancel()
        processo.kill()
        processo.wait()
    janelas, plano = janelas_do_codex((resposta or {}).get("result") or {})
    if not janelas:
        return None
    return {"id": "codex", "nome": "Codex", "plano": _PLANO_CODEX.get(plano or "", "ChatGPT"), "janelas": janelas}


def _ler_da_origem(origem: str) -> list[dict]:
    try:
        resposta = httpx.get(f"{origem.rstrip('/')}/api/cotas", timeout=60)
        provedores = resposta.json().get("provedores") if resposta.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return []
    return provedores if isinstance(provedores, list) else []


def _ler_provedores() -> list[dict]:
    global _cache
    with _trava:
        if _cache and time.monotonic() - _cache[0] < _CACHE_TTL_S:
            return _cache[1]
        origem = get_settings().cotas_origem
        lidos = _ler_da_origem(origem) if origem else [p for p in (_ler_codex(), _ler_deepseek()) if p]  # Codex antes (Rica, 06/12)
        # Leitura vazia não entra no cache: a próxima tenta de novo, em vez de
        # esconder as abas por um minuto inteiro (no Arsenal, um repasse que
        # estourou o prazo enquanto a VPS ainda lia).
        if lidos:
            _cache = (time.monotonic(), lidos)
        return lidos


@router.get("", response_model=CotasResposta)
def get_cotas() -> JSONResponse:
    return JSONResponse(content={"provedores": _ler_provedores()}, headers={"Cache-Control": "no-store"})
