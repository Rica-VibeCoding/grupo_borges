"""Modelos visíveis no Codex CLI que o rail Codex do proxy anuncia."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

log = logging.getLogger(__name__)

_BINARIO_FALLBACK = "/home/clawd/.local/bin/claude-code-proxy"
_TIMEOUT_SECONDS = 10
_CACHE_TTL_SECONDS = 60
_FAILURE_TTL_SECONDS = 10
_LINHA_RAIL_RE = re.compile(r"^codex:[ \t]*(.+)$", re.MULTILINE)
_ID_RE = re.compile(r"gpt-[a-z0-9.-]+")
SUFIXO_JANELA = "[1m]"
RECOMENDADO = "gpt-6.2-sol"
_ESFORCOS_PROXY = ("low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class Modelo:
    modelo: str
    nome: str
    modelo_resolvido: str
    esforcos: tuple[str, ...]
    esforcos_aplicaveis: tuple[str, ...]
    recomendado: bool = False


_cache_lock = Lock()
_cache: tuple[Modelo, ...] = ()
_cache_chave: tuple[Path, int, int] | None = None
_cache_expira = 0.0


def catalogo(*, forcar: bool = False) -> tuple[Modelo, ...]:
    global _cache, _cache_chave, _cache_expira

    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    with _cache_lock:
        try:
            stat = path.stat()
            chave = (path, stat.st_ino, stat.st_mtime_ns)
        except OSError:
            return ()
        agora = time.monotonic()
        if not forcar and chave == _cache_chave and agora < _cache_expira:
            return _cache

        ids = _ler_do_binario()
        try:
            dados = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.warning("proxy_catalog: cache local ilegível: %s", exc)
            dados = None
        _cache = _intersecao(dados, ids)
        _cache_chave = chave
        _cache_expira = agora + (_CACHE_TTL_SECONDS if _cache else _FAILURE_TTL_SECONDS)
        return _cache


def listar_modelos(*, forcar: bool = False) -> tuple[str, ...]:
    return tuple(m.modelo for m in catalogo(forcar=forcar))


def _ler_do_binario() -> set[str]:
    binario = shutil.which("claude-code-proxy") or _BINARIO_FALLBACK
    try:
        saida = subprocess.run(
            [binario, "models"], capture_output=True, text=True,
            timeout=_TIMEOUT_SECONDS, check=True,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("proxy_catalog: `%s models` não rodou: %s", binario, exc)
        return set()
    return _ids_do_rail(saida.stdout)


def _ids_do_rail(saida: str) -> set[str]:
    linha = _LINHA_RAIL_RE.search(saida)
    if linha is None:
        return set()
    itens = (item.strip() for item in linha.group(1).split(";")[0].split(","))
    return {item for item in itens if _ID_RE.fullmatch(item)}


def _intersecao(dados: object, ids: set[str]) -> tuple[Modelo, ...]:
    entries = dados.get("models") if isinstance(dados, dict) else None
    if not isinstance(entries, list):
        return ()
    modelos: dict[str, Modelo] = {}
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("visibility") != "list":
            continue
        slug = entry.get("slug")
        if not isinstance(slug, str) or slug not in ids:
            continue
        niveis = entry.get("supported_reasoning_levels")
        if not isinstance(niveis, list):
            continue
        esforcos = tuple(dict.fromkeys(
            nivel["effort"] for nivel in niveis
            if isinstance(nivel, dict) and isinstance(nivel.get("effort"), str)
        ))
        nome = entry.get("display_name")
        modelos[slug] = Modelo(
            modelo=slug + SUFIXO_JANELA,
            nome=nome if isinstance(nome, str) and nome else slug,
            modelo_resolvido=slug,
            esforcos=esforcos,
            # O caminho Claude Code → /v1/messages não transmite Ultra.
            esforcos_aplicaveis=tuple(nivel for nivel in esforcos if nivel in _ESFORCOS_PROXY),
            recomendado=slug == RECOMENDADO,
        )
    return tuple(modelos.values())


def e_do_rail(model_id: str | None) -> bool:
    """Distingue um GPT de resíduos do seletor antigo, sem abrir subprocess."""
    return bool(model_id and _ID_RE.fullmatch(model_id.removesuffix(SUFIXO_JANELA)))
