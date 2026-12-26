"""Quantas vezes o Checkpoint já rodou na conversa que está no ar.

O Checkpoint dá `/clear`, então cada rodada troca o id da sessão. O mod grava em
`medicao.jsonl` de qual sessão para qual ele foi; a conta segue essa corrente
para trás. O `/voltar` por cópia também troca o id sem trocar de conversa: ele
entra em `copias.jsonl`, que a conta atravessa sem somar. Conversa nova não está
na corrente e começa do zero.

Para o Rica a corrente é UMA conversa (26/12): a lista mostra só a ponta, com o
nome que o Checkpoint deu, e a leitura segue para as partes de antes.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)

# `limpo` já basta: a conversa foi trocada, mesmo que a nota ainda não tenha entrado.
_SOMA = {"limpo": 1, "entregue": 1, "copia": 0}

# Sessão nova → (sessão de antes, quanto soma, quando).
Origens = dict[str, tuple[str, int, float]]
_lidos: dict[Path, tuple[tuple[int, int], Origens, dict[str, str]]] = {}


def _pasta() -> Path:
    return Path(os.environ.get("CHECKPOINT_DIR") or Path.home() / ".local/state/checkpoint")


def _quando(texto: object) -> float:
    try:
        return datetime.fromisoformat(texto).timestamp()  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def _le(caminho: Path) -> tuple[Origens, dict[str, str]]:
    """As origens e o nome que cada sessão recebeu. Relê só quando o arquivo muda."""
    try:
        info = caminho.stat()
        marca = (info.st_mtime_ns, info.st_size)
        guardado = _lidos.get(caminho)
        if guardado is not None and guardado[0] == marca:
            return guardado[1], guardado[2]
        # Linha cortada no meio de um acento não pode zerar a conta de todo mundo.
        linhas = caminho.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return {}, {}
    origens: Origens = {}
    titulos: dict[str, str] = {}
    for linha in linhas:
        try:
            item = json.loads(linha)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        nova, antiga, titulo = item.get("nova"), item.get("sessao"), item.get("titulo")
        # O nome fica na parte que nasceu: a mesma sessão pode dar em duas conversas.
        dona = nova if item.get("evento") in _SOMA else antiga
        if isinstance(dona, str) and isinstance(titulo, str) and titulo.strip():
            titulos[dona] = titulo.strip()
        if item.get("evento") not in _SOMA:
            continue
        if isinstance(nova, str) and isinstance(antiga, str):
            origens[nova] = (antiga, _SOMA[item["evento"]], _quando(item.get("quando")))
    _lidos[caminho] = (marca, origens, titulos)
    return origens, titulos


def _origens() -> Origens:
    pasta = _pasta()
    return _le(pasta / "copias.jsonl")[0] | _le(pasta / "medicao.jsonl")[0]


def quantos(session_id: str | None) -> int:
    if not session_id:
        return 0
    origens = _origens()
    vistas: set[str] = set()
    total = 0
    while session_id in origens and session_id not in vistas:
        vistas.add(session_id)
        session_id, soma, _ = origens[session_id]
        total += soma
    return total


def titulo(session_id: str) -> str | None:
    """O nome mais novo que o Checkpoint deu a esta conversa, nela ou nas partes de antes."""
    origens, titulos = _origens(), _le(_pasta() / "medicao.jsonl")[1]
    vistas: set[str] = set()
    while session_id not in titulos:
        if session_id not in origens or session_id in vistas:
            return None
        vistas.add(session_id)
        session_id = origens[session_id][0]
    return titulos[session_id]


def partes_de_antes(session_id: str, segue: Callable[[str, float], bool]) -> list[str]:
    """As partes da mesma conversa antes desta, da mais nova para a mais velha.

    `segue(parte, quando)` diz se ela existe e parou no Checkpoint feito em `quando`.
    Quem voltou a uma parte antiga e falou nela abriu outro assunto: dali para trás
    é outra conversa. Cópia do `/voltar` também é.
    """
    origens = _origens()
    partes: list[str] = []
    while (origem := origens.get(session_id)) is not None:
        antiga, soma, quando = origem
        if not soma or antiga in partes or not segue(antiga, quando):
            break
        partes.append(antiga)
        session_id = antiga
    return partes


# fase gravada pelo mod → (o que a tela mostra, por quantos segundos ela ainda vale).
# `limpo` ainda não é feito: a conversa trocou, mas a nota não entrou nela.
# Sem prazo, um agente morto no meio da nota diria "guardando" para sempre.
_ANDAMENTO = {
    # Escrever a nota pode demorar; o resto é questão de segundos.
    **dict.fromkeys(("preparando", "recusada"), ("guardando", 15 * 60)),
    **dict.fromkeys(("nota_ok", "limpando", "limpo"), ("guardando", 5 * 60)),
    "adiado": ("esperando", 2 * 3600),
    "entregue": ("feito", 30),
    **dict.fromkeys(("reprovada", "pausa", "vazia"), ("falhou", 3 * 60)),
}


def _estado(sessao: str) -> dict:
    try:
        estado = json.loads((_pasta() / sessao / "estado.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return estado if isinstance(estado, dict) else {}


def _para_a_tela(estado: dict) -> dict | None:
    fase, prazo = _ANDAMENTO.get(estado.get("fase"), (None, 0))
    mudou = estado.get("mudou")
    if fase is None or not isinstance(mudou, int | float) or time.time() - mudou > prazo:
        return None
    motivo = estado.get("motivo")
    return {
        "fase": fase,
        "etapa": estado["fase"],
        "motivo": motivo if isinstance(motivo, str) else None,
        "mudou": float(mudou),
    }


def andamento(session_id: str | None) -> dict | None:
    """O Checkpoint que corre, espera ou acabou de sair nesta conversa."""
    if not session_id:
        return None
    if agora := _para_a_tela(_estado(session_id)):
        return agora
    # Já limpou: a conversa é outra, e o estado ficou na de antes.
    antes = _le(_pasta() / "medicao.jsonl")[0].get(session_id)
    estado = _estado(antes[0]) if antes else {}
    return _para_a_tela(estado) if estado.get("nova") == session_id else None


def registrar_copia(de: str, para: str) -> None:
    """Falha aqui só custa a contagem; nunca pode derrubar o `/voltar`."""
    try:
        pasta = _pasta()
        pasta.mkdir(parents=True, exist_ok=True)
        with (pasta / "copias.jsonl").open("a", encoding="utf-8") as saida:
            saida.write(json.dumps({"evento": "copia", "sessao": de, "nova": para}) + "\n")
    except OSError:
        logger.warning("checkpoint: cópia %s → %s sem registro", de, para)
