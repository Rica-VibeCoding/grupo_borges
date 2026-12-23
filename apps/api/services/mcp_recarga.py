"""Recarga de MCPs em segundo plano: o andamento e a confirmação por servidor.

O estado mora em memória, como o das trocas de conversa: um restart da API
derruba a recarga junto, e a tela lê `null` e para de esperar.

A confirmação vem dos logs de MCP do Claude Code
(`~/.cache/claude-cli-nodejs/<pasta>/mcp-logs-<servidor>/*.jsonl`). É formato
INTERNO dele: sem linha reconhecida, o servidor fica "sem confirmação", nunca
vira falha nem sucesso. O texto do log é dado e pode carregar credencial: daqui
só saem o nome do servidor e o estado.

O `/mcp reconnect all` só tenta quem está fora (medido no 2.1.357): o servidor
saudável não grava nada, e vale o último evento de conexão do processo vivo.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

Fase = Literal["enviando", "recarregando", "reconectando", "concluida", "falhou"]
FINAIS: frozenset[str] = frozenset({"concluida", "falhou"})
Estado = Literal["aguardando", "voltou", "ligado", "falhou", "sem_confirmacao"]

PASTA_DE_CACHE = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "claude-cli-nodejs"
_FALHA = re.compile(r"(?:HTTP |SSE )?Connection failed\b")
#: Conexão que se desfez: um sucesso anterior deixa de valer.
_QUEDA = re.compile(
    r"\S+ connection (?:closed|dropped) after|MCP server process (?:closed|exited)|Sending SIGINT"
    r"|Cleared connection cache|Terminal connection error|Connection reset|Skipping connection"
    r"|Tool call returned 401"
)
_RECONECTADOS = re.compile(r"Reconnected (\d+) of (\d+) MCP server")
#: O log do processo é carimbado segundos depois do `startedAt` dele (medido: 1 a 8).
_FOLGA_DO_CARIMBO_S = (-5.0, 60.0)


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
    #: `{kind, id, nome, estado, nomes}` de cada MCP ligado; `nomes` são os
    #: servidores por trás da linha (um plugin pode ter vários).
    servidores: list[dict[str, Any]] = field(default_factory=list)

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


def pasta_do_projeto(cwd: Path) -> Path:
    return PASTA_DE_CACHE / _nome_de_pasta(str(cwd))


def pasta_do_servidor(cwd: Path, servidor: dict[str, Any], nome: str | None = None) -> Path:
    nome = nome or servidor["nome"]
    if servidor["kind"] == "plugin":
        nome = f"plugin:{servidor['id'].split('@', 1)[0]}:{nome}"
    return pasta_do_projeto(cwd) / f"mcp-logs-{_nome_de_pasta(nome)}"


def _carimbo(arquivo: str) -> float | None:
    try:
        return datetime.strptime(arquivo, "%Y-%m-%dT%H-%M-%S-%fZ.jsonl").replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        return None


def arquivo_do_processo(cwd: Path, iniciado_em_ms: int | None) -> str | None:
    """O nome de log do processo vivo, igual em todas as pastas de servidor.

    Acha o processo mesmo depois de `/clear`, quando o ID da sessão já mudou.
    """
    if not iniciado_em_ms:
        return None
    perto = [
        (abs(quando - iniciado_em_ms / 1000), arquivo.name)
        for arquivo in pasta_do_projeto(cwd).glob("mcp-logs-*/*.jsonl")
        if (quando := _carimbo(arquivo.name)) is not None
        and _FOLGA_DO_CARIMBO_S[0] <= quando - iniciado_em_ms / 1000 <= _FOLGA_DO_CARIMBO_S[1]
    ]
    return min(perto)[1] if perto else None


def estado_no_log(
    pasta: Path, session_id: str, reconectado_em: float, arquivo: str | None = None,
) -> Estado | None:
    """O último evento de conexão do servidor no processo (ou sessão) vivo.

    Sucesso depois do `/mcp reconnect all` é "voltou"; anterior é "ligado".
    `None` sem evento nenhum.
    """
    ultimo: tuple[float, str] | None = None
    eventos: list[tuple[float, str]] = []
    try:
        arquivos = [pasta / arquivo] if arquivo else list(pasta.glob("*.jsonl"))
    except OSError:
        return None
    for caminho in arquivos:
        try:
            linhas = caminho.read_bytes().splitlines()
        except OSError:
            continue
        for linha in linhas:
            # Peneira barata: a maior parte do log é chamada de ferramenta.
            if not any(m in linha for m in (b"onnect", b"MCP server process", b"SIGINT", b"401")):
                continue
            try:
                dado = json.loads(linha)
                if not arquivo and dado["sessionId"] != session_id:
                    continue
                texto = dado.get("debug") or dado.get("error")
                if texto.startswith("Successfully connected"):
                    tipo = "ok"
                elif _FALHA.match(texto):
                    tipo = "falha"
                elif _QUEDA.match(texto):
                    tipo = "queda"
                else:
                    continue
                eventos.append((datetime.fromisoformat(dado["timestamp"]).timestamp(), tipo))
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    for quando, tipo in sorted(eventos, key=lambda e: e[0]):
        # Encerrar o processo que já tinha falhado não apaga a falha.
        if not (tipo == "queda" and ultimo and ultimo[1] == "falha"):
            ultimo = quando, tipo
    if ultimo is None:
        return None
    quando, tipo = ultimo
    if tipo == "ok":
        return "voltou" if quando >= reconectado_em else "ligado"
    return "falhou" if tipo == "falha" else "sem_confirmacao"


#: A linha do plugin mostra o pior dos servidores dele.
_DO_PIOR_AO_MELHOR: tuple[Estado, ...] = ("falhou", "sem_confirmacao", "ligado", "voltou")


def confere(
    recarga: Recarga, cwd: Path, session_id: str, reconectado_em: float, iniciado_em_ms: int | None,
) -> None:
    arquivo = arquivo_do_processo(cwd, iniciado_em_ms)
    for servidor in recarga.servidores:
        estados = [
            estado_no_log(pasta_do_servidor(cwd, servidor, nome), session_id, reconectado_em, arquivo)
            or "sem_confirmacao"
            for nome in servidor.get("nomes") or [servidor["nome"]]
        ]
        servidor["estado"] = min(estados, key=_DO_PIOR_AO_MELHOR.index)


def resumo(recarga: Recarga, resultado: str | None) -> str:
    """`resultado` é o que o `/mcp reconnect all` escreveu na tela, se escreveu."""
    estados = [s["estado"] for s in recarga.servidores]
    contagem = _RECONECTADOS.search(resultado or "")
    fora = int(contagem[2]) - int(contagem[1]) if contagem else 0
    if fora > estados.count("falhou"):
        return f"A reconexão deixou {fora} servidor(es) fora. Abra /mcp e confira."
    if "falhou" in estados:
        return "Há servidor em falha. Abra /mcp e use Reconnect."
    if resultado is None:
        return "A reconexão não respondeu a tempo. Confira /mcp."
    if not estados:
        return "Recarga enviada. Confira /mcp se faltar alguma ferramenta."
    if set(estados) <= {"voltou", "ligado"}:
        return "Todos os MCPs estão conectados."
    return "Recarga enviada, com servidor sem confirmação. Confira /mcp se faltar alguma ferramenta."
