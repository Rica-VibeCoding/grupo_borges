"""Quantas vezes o Checkpoint já rodou na conversa que está no ar.

O Checkpoint dá `/clear`, então cada rodada troca o id da sessão. O mod grava em
`medicao.jsonl` de qual sessão para qual ele foi; a conta segue essa corrente
para trás. Conversa nova não está na corrente e começa do zero.
"""

import json
import os
from pathlib import Path

_lido: tuple[tuple[str, int, int], dict[str, str]] | None = None


def _medicao() -> Path:
    raiz = os.environ.get("CHECKPOINT_DIR") or Path.home() / ".local/state/checkpoint"
    return Path(raiz) / "medicao.jsonl"


def _origens() -> dict[str, str]:
    """Sessão nova → sessão que o Checkpoint limpou. Relê só quando o arquivo muda."""
    global _lido
    caminho = _medicao()
    try:
        info = caminho.stat()
        marca = (str(caminho), info.st_mtime_ns, info.st_size)
        if _lido is not None and _lido[0] == marca:
            return _lido[1]
        linhas = caminho.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    origens: dict[str, str] = {}
    for linha in linhas:
        try:
            item = json.loads(linha)
        except json.JSONDecodeError:
            continue
        # `limpo` já basta: a conversa foi trocada, mesmo que a nota ainda não tenha entrado.
        if not isinstance(item, dict) or item.get("evento") not in ("limpo", "entregue"):
            continue
        nova, antiga = item.get("nova"), item.get("sessao")
        if isinstance(nova, str) and isinstance(antiga, str):
            origens[nova] = antiga
    _lido = (marca, origens)
    return origens


def quantos(session_id: str | None) -> int:
    origens = _origens()
    vistas: set[str] = set()
    while session_id in origens and session_id not in vistas:
        vistas.add(session_id)
        session_id = origens[session_id]
    return len(vistas)
