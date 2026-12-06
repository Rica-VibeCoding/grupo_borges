"""Catálogo das escolhas de motor oferecidas pelo cockpit."""
from __future__ import annotations

from services import proxy_catalog
from services.proxy_catalog import Modelo

_ESFORCOS_CLAUDE = ("low", "medium", "high", "xhigh", "max")
_ESFORCOS_OPENCODE = ("low", "high", "max")
_ANTHROPIC = (
    ("fable", "Claude Fable 5.2", "claude-fable-5-2"),
    ("opus", "Claude Opus 5.5", "claude-opus-5-5"),
    ("sonnet", "Claude Sonnet 5.5", "claude-sonnet-5-5"),
    ("haiku", "Claude Haiku 5.5", "claude-haiku-5-5"),
)
_FIXOS = {
    "anthropic": tuple(
        Modelo(alias, nome, resolvido, _ESFORCOS_CLAUDE, _ESFORCOS_CLAUDE)
        for alias, nome, resolvido in _ANTHROPIC
    ),
    "opencode": (
        Modelo(
            "deepseek-v4.1-flash[1m]", "DeepSeek V4.1 Flash", "deepseek-v4.1-flash",
            _ESFORCOS_OPENCODE, _ESFORCOS_OPENCODE,
        ),
    ),
}
FAMILIAS = (*_FIXOS, "codex-proxy")


def catalogo(familia: str) -> tuple[Modelo, ...]:
    if familia == "codex-proxy":
        return proxy_catalog.catalogo()
    return _FIXOS.get(familia, ())


def normalizar(modelo: str) -> str:
    return modelo.strip().lower().removesuffix(proxy_catalog.SUFIXO_JANELA).rstrip()


def resolver_relato(modelo: str) -> str:
    normalizado = normalizar(modelo)
    return next(
        (resolvido for alias, _, resolvido in _ANTHROPIC if normalizado == alias),
        normalizado,
    )


def escolher(familia: str, modelo: str, esforco: str) -> Modelo:
    if familia not in FAMILIAS:
        raise ValueError(f"Família inválida: {familia}.")
    opcoes = catalogo(familia)
    if not opcoes:
        raise ValueError(f"Catálogo de {familia} indisponível.")
    alvo = normalizar(modelo)
    for opcao in opcoes:
        if alvo not in (normalizar(opcao.modelo), opcao.modelo_resolvido):
            continue
        if esforco not in opcao.esforcos:
            raise ValueError(f"O modelo {opcao.modelo} não aceita o esforço {esforco}.")
        if esforco not in opcao.esforcos_aplicaveis:
            raise ValueError(f"O proxy do Claude Code ainda não aplica o esforço {esforco}.")
        return opcao
    raise ValueError(f"O modelo {modelo} não pertence ao catálogo de {familia}.")
