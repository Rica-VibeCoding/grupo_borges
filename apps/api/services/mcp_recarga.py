"""Recarga de MCPs em segundo plano: o andamento e a confirmação por servidor.

O estado mora em memória, como o das trocas de conversa: um restart da API
derruba a recarga junto, e a tela lê `null` e para de esperar.

A confirmação vem dos logs de MCP do Claude Code
(`~/.cache/claude-cli-nodejs/<pasta>/mcp-logs-<servidor>/*.jsonl`). É formato
INTERNO dele: sem linha reconhecida, o servidor fica "sem confirmação", nunca
vira falha nem sucesso. O texto do log é dado e pode carregar credencial: daqui
só saem o nome do servidor e o estado.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

Fase = Literal["enviando", "recarregando", "reconectando", "concluida", "falhou"]
FINAIS: frozenset[str] = frozenset({"concluida", "falhou"})
Estado = Literal["aguardando", "voltou", "falhou", "sem_confirmacao"]

PASTA_DE_CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "claude-cli-nodejs"
#: Cauda lida de cada log: o que interessa acabou de ser escrito.
_CAUDA_BYTES = 256 * 1024
_FALHA = re.compile(r"(?:HTTP |SSE )?Connection failed\b")


def _agora_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Recarga:
    fase: Fase = "enviando"
    detalhe: str = "Recarga em andamento. Confira /mcp se faltar alguma ferramenta."
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    iniciada_em: int = field(default_factory=_agora_ms)
    encerrada_em: int | None = None
    pergunta: dict[str, Any] | None = None
    #: `{kind, id, nome, estado}` de cada MCP ligado.
    servidores: list[dict[str, str]] = field(default_factory=list)

    def avancar(self, fase: Fase, detalhe: str | None = None) -> None:
        self.fase = fase
        if detalhe is not None:
            self.detalhe = detalhe
        if fase in FINAIS:
            self.encerrada_em = _agora_ms()
            for servidor in self.servidores:
                if servidor["estado"] == "aguardando":
                    servidor["estado"] = "sem_confirmacao"

    def como_dict(self) -> dict[str, Any]:
        return asdict(self)


_recargas: dict[str, Recarga] = {}


def atual(slug: str) -> Recarga | None:
    return _recargas.get(slug)


def em_curso(slug: str) -> Recarga | None:
    recarga = _recargas.get(slug)
    return recarga if recarga is not None and recarga.fase not in FINAIS else None


def comecar(slug: str) -> Recarga:
    _recargas[slug] = Recarga()
    return _recargas[slug]


def esquecer_tudo() -> None:
    """Só para os testes."""
    _recargas.clear()


def _nome_de_pasta(texto: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]", "-", texto)


def pasta_do_servidor(cwd: Path, servidor: dict[str, str]) -> Path:
    nome = servidor["nome"]
    if servidor["kind"] == "plugin":
        nome = f"plugin:{servidor['id'].split('@', 1)[0]}:{nome}"
    return PASTA_DE_CACHE / _nome_de_pasta(str(cwd)) / f"mcp-logs-{_nome_de_pasta(nome)}"


def estado_no_log(pasta: Path, session_id: str, desde_s: float) -> Estado | None:
    """A última conexão ou falha registrada pela sessão viva depois do envio."""
    ultimo: tuple[float, Estado] | None = None
    try:
        arquivos = [a for a in pasta.glob("*.jsonl") if a.stat().st_mtime >= desde_s - 1]
    except OSError:
        return None
    for arquivo in arquivos:
        try:
            with arquivo.open("rb") as aberto:
                aberto.seek(max(0, aberto.seek(0, os.SEEK_END) - _CAUDA_BYTES))
                linhas = aberto.read().splitlines()
        except OSError:
            continue
        for linha in linhas:
            try:
                dado = json.loads(linha)
                if dado["sessionId"] != session_id:
                    continue
                texto = dado.get("debug") or dado.get("error")
                if texto.startswith("Successfully connected"):
                    estado: Estado = "voltou"
                elif _FALHA.match(texto):
                    estado = "falhou"
                else:
                    continue
                quando = datetime.fromisoformat(dado["timestamp"]).timestamp()
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if quando >= desde_s and (ultimo is None or quando >= ultimo[0]):
                ultimo = quando, estado
    return ultimo[1] if ultimo else None


def confere(recarga: Recarga, cwd: Path, session_id: str, desde_s: float) -> bool:
    """Atualiza cada servidor pelo log. `True` quando todos já voltaram."""
    for servidor in recarga.servidores:
        estado = estado_no_log(pasta_do_servidor(cwd, servidor), session_id, desde_s)
        if estado is not None:
            servidor["estado"] = estado
    return all(s["estado"] == "voltou" for s in recarga.servidores)


def resumo(recarga: Recarga) -> str:
    estados = {s["estado"] for s in recarga.servidores}
    if not estados:
        return "Recarga enviada. Confira /mcp se faltar alguma ferramenta."
    if "falhou" in estados:
        return "Há servidor em falha. Abra /mcp e use Reconnect."
    if estados != {"voltou"}:
        return "Recarga enviada, com servidor sem confirmação. Confira /mcp se faltar alguma ferramenta."
    return "Todos os MCPs voltaram."
