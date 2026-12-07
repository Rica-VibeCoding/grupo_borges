"""Ponte com os painéis da tailnet; só o resumo tem cache por máquina."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass
from os import getenv
from typing import Literal, TypeVar

import httpx
from pydantic import BaseModel, ConfigDict

MAQUINAS = {
    "arsenal": {
        "nome": "Arsenal",
        "url_env": "MAQUINA_ARSENAL_URL",
        "url_padrao": "http://100.91.105.22:8787",
        "chave_env": "MAQUINA_ARSENAL_CHAVE",
    },
    "note": {
        "nome": "Note",
        "url_env": "MAQUINA_NOTE_URL",
        "url_padrao": "http://100.116.209.95:8787",
        "chave_env": "MAQUINA_NOTE_CHAVE",
    },
    "pc": {
        "nome": "PC",
        "url_env": "MAQUINA_PC_URL",
        "url_padrao": "http://100.118.54.91:8787",
        "chave_env": "MAQUINA_PC_CHAVE",
    },
    "vps": {
        "nome": "VPS",
        "url_env": "MAQUINA_VPS_URL",
        "url_padrao": "http://100.116.1.44:8787",
        "chave_env": "MAQUINA_VPS_CHAVE",
    },
}
CACHE_SEGUNDOS = 3
# O motivo aparece na tela do Rica: frase, não código HTTP.
ERRO_POR_STATUS = {401: "a chave não confere", 503: "falta a chave no painel"}


class RespostaPainel(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class Recurso(RespostaPainel):
    usado_mb: float
    livre_mb: float
    total_mb: float
    pct: float


class Gpu(RespostaPainel):
    pct: float | None
    vram_usado_mb: float | None
    vram_total_mb: float | None
    temperatura_c: float | None


class Tela(RespostaPainel):
    em_uso: bool | None
    ultimo_uso_s: int | None


class ResumoPainel(RespostaPainel):
    cpu_pct: float | None
    ram: Recurso
    disco: Recurso
    swap: Recurso | None = None
    gpu: Gpu | None = None
    temperatura_c: float | None
    parados_30min: int | None
    tela: Tela
    medido_em: int


class ItemAberto(RespostaPainel):
    id: str
    grupo: Literal["seus", "agente", "terminal", "protegido", "residual"]
    rotulo: str
    dono: str | None
    memoria_mb: float | None
    cpu_pct: float | None
    parado_s: int | None
    abas: list[str]
    pede_confirmacao: bool
    acao_rotulo: str | None


class Abertos(RespostaPainel):
    observado_desde: int
    itens: list[ItemAberto]


class Fechado(RespostaPainel):
    liberou_mb: float | None


class ContaAtiva(RespostaPainel):
    email: str
    display_name: str | None = None


class ContaDisponivel(RespostaPainel):
    id: str
    email: str
    rotulo: str
    cota_5h: float | None = None
    cota_7d: float | None = None
    reset_5h: float | None = None
    reset_7d: float | None = None
    cota_fable: float | None = None
    reset_fable: float | None = None


class ContasResposta(RespostaPainel):
    ativa: ContaAtiva | None = None
    contas: list[ContaDisponivel]
    revalidando: bool = False


class Mensagem(RespostaPainel):
    mensagem: str


class FalhaPainel(Exception):
    def __init__(self, mensagem: str, status: int = 502):
        super().__init__(mensagem)
        self.mensagem = mensagem
        self.status = status


@dataclass(frozen=True)
class Configuracao:
    url: str
    chave: str


@dataclass
class CacheResumo:
    configuracao: Configuracao
    expira_em: float
    corpo: dict


Modelo = TypeVar("Modelo", bound=BaseModel)


class ServicoMaquinas:
    def __init__(
        self,
        *,
        relogio: Callable[[], float] = time.monotonic,
        fabrica_cliente: Callable[..., httpx.AsyncClient] = httpx.AsyncClient,
    ):
        self._relogio = relogio
        self._fabrica_cliente = fabrica_cliente
        self._cache: dict[str, CacheResumo] = {}
        self._travas: dict[str, asyncio.Lock] = {}

    def _configuracao(self, maquina: str) -> Configuracao:
        entrada = MAQUINAS[maquina]
        return Configuracao(
            url=getenv(entrada["url_env"], entrada["url_padrao"]).rstrip("/"),
            chave=getenv(entrada["chave_env"], ""),
        )

    async def _pedir(
        self,
        config: Configuracao,
        caminho: str,
        limite_s: float,
        modelo: type[Modelo],
        *,
        corpo: dict | None = None,
    ) -> Modelo:
        if not config.chave:
            raise FalhaPainel("falta configurar a chave no cockpit")
        try:
            async with self._fabrica_cliente(timeout=limite_s) as cliente:
                resposta = await cliente.request(
                    "GET" if corpo is None else "POST",
                    f"{config.url}/api/maquina/{caminho}",
                    headers={"Authorization": f"Bearer {config.chave}"},
                    json=corpo,
                )
            if resposta.status_code in (403, 404, 409, 501, 502):
                mensagem = Mensagem.model_validate(resposta.json())
                raise FalhaPainel(mensagem.mensagem, resposta.status_code)
            resposta.raise_for_status()
            return modelo.model_validate(resposta.json())
        except httpx.TimeoutException as erro:
            raise FalhaPainel("não respondeu a tempo") from erro
        except httpx.HTTPStatusError as erro:
            raise FalhaPainel(ERRO_POR_STATUS.get(erro.response.status_code, "o painel deu erro")) from erro
        except (httpx.RequestError, httpx.InvalidURL) as erro:
            raise FalhaPainel("não responde") from erro
        except ValueError as erro:
            raise FalhaPainel("o painel respondeu algo fora do combinado") from erro

    async def resumo(self, maquina: str) -> dict:
        trava = self._travas.setdefault(maquina, asyncio.Lock())
        async with trava:
            config = self._configuracao(maquina)
            cache = self._cache.get(maquina)
            if cache and cache.configuracao == config and self._relogio() < cache.expira_em:
                return cache.corpo
            try:
                resumo = await self._pedir(config, "resumo", 3.0, ResumoPainel)
                corpo = {**resumo.model_dump(), "online": True}
            except FalhaPainel as erro:
                corpo = {"online": False, "motivo": erro.mensagem}
            self._cache[maquina] = CacheResumo(config, self._relogio() + CACHE_SEGUNDOS, corpo)
            return corpo

    async def abertos(self, maquina: str) -> Abertos:
        return await self._pedir(self._configuracao(maquina), "abertos", 6.0, Abertos)

    async def fechar(self, maquina: str, item_id: str) -> Fechado:
        fechado = await self._pedir(
            self._configuracao(maquina), "fechar", 12.0, Fechado, corpo={"id": item_id}
        )
        self._cache.pop(maquina, None)
        return fechado

    async def conta(self, maquina: str) -> ContasResposta:
        # A sonda fria pode esperar 20 s; o cache de cota pertence ao painel.
        return await self._pedir(self._configuracao(maquina), "conta", 30.0, ContasResposta)

    async def trocar_conta(self, maquina: str, conta_id: str) -> ContasResposta:
        return await self._pedir(
            self._configuracao(maquina), "conta/ativa", 60.0, ContasResposta,
            corpo={"conta_id": conta_id},
        )


servico = ServicoMaquinas()
