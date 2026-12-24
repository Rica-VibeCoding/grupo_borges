"""Quantas vezes o Checkpoint já rodou na conversa que está no ar.

O Checkpoint dá `/clear`, então cada rodada troca o id da sessão. O mod grava em
`medicao.jsonl` de qual sessão para qual ele foi; a conta segue essa corrente
para trás. O `/voltar` por cópia também troca o id sem trocar de conversa: ele
entra em `copias.jsonl`, que a conta atravessa sem somar. Conversa nova não está
na corrente e começa do zero.
"""

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

# `limpo` já basta: a conversa foi trocada, mesmo que a nota ainda não tenha entrado.
_SOMA = {"limpo": 1, "entregue": 1, "copia": 0}

Origens = dict[str, tuple[str, int]]
_lidos: dict[Path, tuple[tuple[int, int], Origens]] = {}


def _pasta() -> Path:
    return Path(os.environ.get("CHECKPOINT_DIR") or Path.home() / ".local/state/checkpoint")


def _le(caminho: Path) -> Origens:
    """Sessão nova → (sessão de antes, quanto soma). Relê só quando o arquivo muda."""
    try:
        info = caminho.stat()
        marca = (info.st_mtime_ns, info.st_size)
        guardado = _lidos.get(caminho)
        if guardado is not None and guardado[0] == marca:
            return guardado[1]
        # Linha cortada no meio de um acento não pode zerar a conta de todo mundo.
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}
    origens: Origens = {}
    for linha in linhas:
        try:
            item = json.loads(linha)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict) or item.get("evento") not in _SOMA:
            continue
        nova, antiga = item.get("nova"), item.get("sessao")
        if isinstance(nova, str) and isinstance(antiga, str):
            origens[nova] = (antiga, _SOMA[item["evento"]])
    _lidos[caminho] = (marca, origens)
    return origens


def quantos(session_id: str | None) -> int:
    if not session_id:
        return 0
    pasta = _pasta()
    origens = _le(pasta / "copias.jsonl") | _le(pasta / "medicao.jsonl")
    vistas: set[str] = set()
    total = 0
    while session_id in origens and session_id not in vistas:
        vistas.add(session_id)
        session_id, soma = origens[session_id]
        total += soma
    return total


def registrar_copia(de: str, para: str) -> None:
    """Falha aqui só custa a contagem; nunca pode derrubar o `/voltar`."""
    try:
        pasta = _pasta()
        pasta.mkdir(parents=True, exist_ok=True)
        with (pasta / "copias.jsonl").open("a", encoding="utf-8") as saida:
            saida.write(json.dumps({"evento": "copia", "sessao": de, "nova": para}) + "\n")
    except OSError:
        logger.warning("checkpoint: cópia %s → %s sem registro", de, para)
