"""Reconhece o menu de ExitPlanMode do Claude Code no fim do pane."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, TypedDict

AcaoDaOpcao = Literal["aprovar_tudo", "aprovar_manual", "mudar"]

_TITULO = "Would you like to proceed?"
_DICA = "shift+tab to approve with this feedback"
_RODAPE = re.compile(r"ctrl\+g to edit in \S.*")
_OPCAO = re.compile(r"(❯\s*)?([1-9])\.(?:\s+(.*))?")
_LINHA_DE_BORDA = r"[─━╌╍┄┅┈┉═]+"
_BORDA = re.compile(rf"{_LINHA_DE_BORDA}(?:\s+\S(?:.*?\S)?\s+{_LINHA_DE_BORDA})?")
# O rodapé termina no arquivo do plano; pane estreito pode cortar o caminho, e aí não casa.
_ARQUIVO_DO_PLANO = re.compile(r"(~/\.claude/plans/[\w.-]+\.md)$")


@dataclass(frozen=True)
class OpcaoPlano:
    numero: int
    rotulo: str
    acao: AcaoDaOpcao | None


@dataclass(frozen=True)
class PerguntaPlano:
    opcoes: list[OpcaoPlano]
    em_foco: int | None
    #: `~/.claude/plans/<nome>.md` lido do rodapé, ou None.
    arquivo: str | None = None


class PlanoPendente(TypedDict):
    id: str
    plano: str
    criado_em: int


def _acao_da_opcao(numero: int, rotulo: str) -> AcaoDaOpcao | None:
    if rotulo == "Yes, manually approve edits":
        return "aprovar_manual"
    if rotulo.startswith("Yes, and "):
        return "aprovar_tudo"
    if numero == 3:
        return "mudar"
    return None


def detecta_pergunta_plano(texto: str | None) -> PerguntaPlano | None:
    """Lê o título e as opções contíguas, seguidas só pela moldura e pelas dicas."""
    if not texto:
        return None

    linhas = [linha.strip() for linha in texto.splitlines() if linha.strip()]
    arquivo = None
    while linhas and (
        linhas[-1] == _DICA or _RODAPE.fullmatch(linhas[-1]) or _BORDA.fullmatch(linhas[-1])
    ):
        if _RODAPE.fullmatch(linhas[-1]) and (casou := _ARQUIVO_DO_PLANO.search(linhas[-1])):
            arquivo = casou.group(1)
        linhas.pop()

    opcoes: list[OpcaoPlano] = []
    em_foco = None
    while linhas and (opcao := _OPCAO.fullmatch(linhas[-1])):
        foco, digito, rotulo = opcao.groups()
        numero = int(digito)
        rotulo = rotulo or ""
        opcoes.append(OpcaoPlano(numero, rotulo, _acao_da_opcao(numero, rotulo)))
        if foco:
            em_foco = numero
        linhas.pop()

    opcoes.reverse()
    if not linhas or linhas[-1] != _TITULO or len(opcoes) < 2:
        return None
    if any(opcao.numero != indice for indice, opcao in enumerate(opcoes, 1)):
        return None
    return PerguntaPlano(opcoes, em_foco, arquivo)
