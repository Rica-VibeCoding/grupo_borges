"""`/api/agents/{slug}/conversas` — retomar conversa antiga do CC pelo cockpit.

Contrato em `docs/conversas/PLANO.md` ("Contrato da API"). F2: a lista; F3:
estrela e excluir; F5: estacionar, Nova conversa, `/operacao` e o aquecimento
do cache da lista na subida da API; F6: Retomar; F7: `pendencia` e briefing
de retorno; F14: leitura, concluída, renomear e a `anterior` da linha.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Literal

import libtmux.exc as libtmux_exc
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from config import get_settings
from db.store import GrupoBorgesDB
from orchestrator.jsonl_watcher import _mapear_por_encoded, encoded_cwd
from routers.agents import _esta_ocupado, _get_agent_or_404, _modelo_de_largada
from services import (
    briefing_retorno,
    claude_runtime,
    conversas,
    conversas_leitura,
    desligamento_deliberado,
    tmux_driver,
    troca_claude,
)
from services import operacao_conversa as operacao
from services.conversas_cursor import CursorDesatualizado, CursorInvalido

logger = logging.getLogger(__name__)

router = APIRouter()


TituloOrigem = Literal["renomeada", "estacionada", "custom", "ai", "prompt", "primeira"]


class ConversaItem(BaseModel):
    id: str
    titulo: str
    titulo_origem: TituloOrigem
    nota: str | None
    atualizada_em: int  # epoch ms (mtime do JSONL)
    iniciada_em: int | None  # epoch ms do primeiro registro com timestamp
    turnos: int
    bytes: int
    estrela: bool
    concluida: bool
    atual: bool
    bloqueada: bool
    bloqueada_por: str | None  # slug da linha que tem a conversa aberta
    pendencia: int | None


class ConversasResposta(BaseModel):
    suportado: bool
    conversas: list[ConversaItem]
    escondidas_curtas: int
    #: A última conversa que a linha deixou numa troca (Nova ou Retomar), para
    #: o "Voltar pra anterior". `None` sem troca gravada, se ela foi excluída
    #: ou se voltou a ser a atual.
    anterior: str | None = None
    proximo_cursor: str | None = None
    indexando: bool = False
    erros_indexacao: int = 0  # falhas detectadas na reconciliação
    conversa_atual: ConversaItem | None = None


_VAZIA_SUPORTADA = ConversasResposta(suportado=True, conversas=[], escondidas_curtas=0)


async def _atuais_de_outras_linhas_vivas(app, slug: str) -> dict[str, str]:
    """`session_id → slug` da conversa atual de cada OUTRA linha com sessão tmux de pé.

    Inventário do tmux que falha não pode virar "ninguém vivo": aí todas as
    outras linhas contam como vivas — trava a mais, nunca a menos.
    """
    db: GrupoBorgesDB = app.state.db
    outras = [a for a in await db.list_agents() if a["slug"] != slug]
    try:
        vivas = await tmux_driver.list_session_names()
        outras = [a for a in outras if a.get("tmux_session") in vivas]
    except Exception as exc:  # noqa: BLE001 — qualquer falha de observação
        logger.warning("conversas: inventário do tmux falhou (%s); todas contam como vivas", exc)
    atuais = await asyncio.gather(*(_atual_da_linha(app, a) for a in outras))
    return {sid: a["slug"] for a, sid in zip(outras, atuais, strict=True) if sid}


async def _atual_e_deixadas(app, agent: dict) -> tuple[str | None, frozenset[str], bool]:
    slug = agent["slug"]
    db = app.state.db
    runtime, do_banco, anterior = await asyncio.gather(
        claude_runtime.runtime_for_agent(agent),
        db.latest_jsonl_session_id(slug),
        db.anterior_com_data(slug),
    )
    confirmada = runtime.session_id if runtime is not None else None
    atual = confirmada or operacao.corrigir_atual(slug, do_banco)
    deixadas = operacao.deixadas(slug)
    if confirmada is not None and do_banco is not None and confirmada != do_banco:
        deixadas |= {do_banco}
    pasta = _pasta_no_app(app, agent)
    if anterior is not None and pasta is not None:
        sid, deixada_em = anterior
        achada = await asyncio.to_thread(conversas.localizar, pasta, sid)
        # A última saída gravada pelo cockpit sobrevive ao restart da API.
        # Se houve escrita depois da troca, volta a valer a regra de trava.
        if achada is not None and achada[1].st_mtime_ns // 1_000_000 <= deixada_em:
            deixadas |= {sid}
    return atual, deixadas, confirmada is not None


async def _atual_da_linha(app, agent: dict) -> str | None:
    return await claude_runtime.current_session_id(app.state.db, agent)


def _pasta_no_app(app, agent: dict) -> Path | None:
    """A pasta das conversas do agente, ou `None` se ela não é só dele.

    Mesma régua do JSONL watcher: pasta dividida por dois agentes não é de
    nenhum deles — listar daria a um as conversas do outro.
    """
    config = getattr(app.state, "agents_config", None) or {}
    agentes = config.get("agents") or [agent]
    encoded = encoded_cwd(agent["workspace_path"])
    if _mapear_por_encoded(agentes).get(encoded) != agent["slug"]:
        return None
    settings = getattr(app.state, "settings", None) or get_settings()
    return Path(settings.claude_projects_dir) / encoded


def _pasta_do_agente(request: Request, agent: dict) -> Path | None:
    return _pasta_no_app(request.app, agent)


def _eh_cc(agent: dict) -> bool:
    return (agent.get("cli_default") or "claude_code") == "claude_code"


async def _conversa_ou_404(
    request: Request, slug: str, session_id: str
) -> tuple[dict, Path, Path, os.stat_result]:
    agent = await _get_agent_or_404(request, slug)
    pasta = _pasta_do_agente(request, agent) if _eh_cc(agent) else None
    achada = conversas.localizar(pasta, session_id) if pasta is not None else None
    if achada is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada")
    return agent, pasta, *achada


@router.get("/{slug}/conversas", response_model=ConversasResposta)
async def get_conversas(
    request: Request,
    slug: str,
    filtro: Literal["todas", "estrela", "pendencia", "concluidas"] = "todas",
    q: str | None = Query(default=None, max_length=200),
    curtas: int = Query(default=0, ge=0, le=1),
    limite: int = Query(default=20, ge=1, le=100),
    cursor: str | None = Query(default=None, max_length=4096),
) -> ConversasResposta:
    agent = await _get_agent_or_404(request, slug)
    if not _eh_cc(agent):
        if cursor is not None:
            raise HTTPException(status_code=400, detail="Cursor inválido para este agente")
        return ConversasResposta(suportado=False, conversas=[], escondidas_curtas=0)
    pasta = _pasta_do_agente(request, agent)
    if pasta is None:
        if cursor is not None:
            raise HTTPException(status_code=400, detail="Cursor inválido para esta pasta")
        return _VAZIA_SUPORTADA

    db: GrupoBorgesDB = request.app.state.db
    metas, (atual, deixadas, confirmada), anterior = await asyncio.gather(
        db.conversa_meta_do_agente(slug),
        _atual_e_deixadas(request.app, agent),
        db.anterior_do_agente(slug),
    )
    # Excluída por fora do cockpit também some (o `DELETE` já apaga a linha).
    if anterior is not None and (
        anterior == atual or conversas.localizar(pasta, anterior) is None
    ):
        anterior = None
    catalogo = request.app.state.conversas_catalogo
    indexando = catalogo.indexando(slug, pasta)
    agora = time.time()
    nomes = conversas.nomes_do_agente(agent)
    prazo_pendencia = time.monotonic() + briefing_retorno.ORCAMENTO_PENDENCIA_S
    try:
        pagina, escondidas, proximo = await asyncio.to_thread(
            catalogo.pagina, slug, pasta, nomes=nomes,
            metas=metas, atual=atual, anterior=anterior, agora=agora, filtro=filtro,
            q=q, curtas=bool(curtas), limite=limite, cursor=cursor,
            cwd_padrao=agent.get("workspace_path"), prazo_pendencia=prazo_pendencia,
        )
    except CursorInvalido as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CursorDesatualizado as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except briefing_retorno.PendenciasIndisponiveis as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    atuais_de_outras = await _atuais_de_outras_linhas_vivas(request.app, slug) if pagina or atual else {}
    for item in pagina:
        achada = conversas.localizar(pasta, item["id"])
        if achada is None:
            catalogo.notificar(slug, pasta)
            raise HTTPException(status_code=409, detail="A lista mudou; reinicie a paginação")
        st = achada[1]
        dev, ino, tamanho, mtime, ctime = item.pop("_identidade")
        if (st.st_dev, st.st_ino) != (dev, ino) or st.st_size < tamanho or (
            st.st_size == tamanho and (st.st_mtime_ns, st.st_ctime_ns) != (mtime, ctime)
        ):
            catalogo.notificar(slug, pasta)
            raise HTTPException(status_code=409, detail="A lista mudou; reinicie a paginação")
        if st.st_size > tamanho:
            catalogo.notificar(slug, pasta)
            indexando = True
        item["bloqueada"], item["bloqueada_por"] = conversas.trava(
            item["id"], achada[1], atual=atual, atuais_de_outras=atuais_de_outras,
            agora=agora, deixadas=deixadas,
        )
    conversa_atual = next((item for item in pagina if item["atual"]), None)
    if conversa_atual is None and atual and tmux_driver._SESSION_ID_PATTERN.fullmatch(atual):
        achada = conversas.localizar(pasta, atual)
        # Sessão confirmada pode anteceder a criação do JSONL após /clear.
        # Um ID antigo vindo do banco, sem arquivo, não vira uma conversa fantasma.
        if achada is not None or confirmada:
            st = achada[1] if achada is not None else None
            conversa_atual = await asyncio.to_thread(
                catalogo.item_atual, slug, pasta, atual, meta=metas.get(atual, {}),
                nomes=nomes, cwd_padrao=agent.get("workspace_path"), agora=agora, st=st,
                prazo_pendencia=prazo_pendencia,
            )
            dono = atuais_de_outras.get(atual)
            conversa_atual["bloqueada"] = bool(dono)
            conversa_atual["bloqueada_por"] = dono
    return ConversasResposta(
        suportado=True, conversas=[ConversaItem(**c) for c in pagina],
        escondidas_curtas=escondidas, anterior=anterior, proximo_cursor=proximo,
        indexando=indexando or catalogo.indexando(slug, pasta),
        erros_indexacao=catalogo.erros_indexacao(slug, pasta),
        conversa_atual=ConversaItem(**conversa_atual) if conversa_atual is not None else None,
    )


class EstrelaPedido(BaseModel):
    valor: bool


class EstrelaResposta(BaseModel):
    id: str
    estrela: bool


@router.post("/{slug}/conversas/{session_id}/estrela", response_model=EstrelaResposta)
async def post_estrela(
    request: Request, slug: str, session_id: str, pedido: EstrelaPedido
) -> EstrelaResposta:
    """Marca ou tira a ⭐. Vale também para a atual e a 🔒: guardar não mexe no arquivo."""
    _, pasta, _, _ = await _conversa_ou_404(request, slug, session_id)
    db: GrupoBorgesDB = request.app.state.db
    await db.marcar_estrela(slug, session_id, pedido.valor)
    request.app.state.conversas_catalogo.notificar(slug, pasta)
    return EstrelaResposta(id=session_id, estrela=pedido.valor)


class ConcluidaPedido(BaseModel):
    valor: bool


class ConcluidaResposta(BaseModel):
    id: str
    concluida: bool


@router.post("/{slug}/conversas/{session_id}/concluida", response_model=ConcluidaResposta)
async def post_concluida(
    request: Request, slug: str, session_id: str, pedido: ConcluidaPedido
) -> ConcluidaResposta:
    """Marca ou desmarca como concluída: sai de *Todas* e vai para *Concluídas*.

    Vale também para a atual — a marca é do assunto, não da linha. Enquanto
    for a atual ela segue em *Todas*; sai quando a linha trocar de conversa.
    """
    await _conversa_ou_404(request, slug, session_id)
    db: GrupoBorgesDB = request.app.state.db
    await db.marcar_concluida(slug, session_id, pedido.valor)
    return ConcluidaResposta(id=session_id, concluida=pedido.valor)


class TituloPedido(BaseModel):
    titulo: str = Field(max_length=200)


class TituloResposta(BaseModel):
    id: str
    titulo: str
    titulo_origem: TituloOrigem


@router.post("/{slug}/conversas/{session_id}/titulo", response_model=TituloResposta)
async def post_titulo(
    request: Request, slug: str, session_id: str, pedido: TituloPedido
) -> TituloResposta:
    """Renomeia a conversa. O nome do Rica vence a ordem de queda, até o estacionado.

    Vazio apaga o nome dado e o título volta a sair da ordem de queda. A
    resposta traz o título que a lista passa a mostrar.
    """
    agent, _, caminho, st = await _conversa_ou_404(request, slug, session_id)
    titulo = operacao.linha_unica(pedido.titulo)
    db: GrupoBorgesDB = request.app.state.db
    await db.renomear_conversa(slug, session_id, titulo or None)
    meta = (await db.conversa_meta_do_agente(slug)).get(session_id)
    ficha = await asyncio.to_thread(
        conversas.ficha, caminho, st, session_id,
        meta=meta, nomes=conversas.nomes_do_agente(agent),
    )
    return TituloResposta(
        id=session_id, titulo=ficha["titulo"], titulo_origem=ficha["titulo_origem"]
    )


class MensagemLeitura(BaseModel):
    id: str | None = None  # identidade opaca do registro/grupo no JSONL
    papel: Literal["rica", "agente"]
    texto: str
    em: int | None  # epoch ms


class LeituraResposta(BaseModel):
    id: str
    titulo: str
    titulo_origem: TituloOrigem
    nota: str | None
    estrela: bool
    concluida: bool
    turnos: int
    atualizada_em: int  # epoch ms (mtime do JSONL)
    iniciada_em: int | None  # epoch ms do primeiro registro com timestamp
    mensagens: list[MensagemLeitura]  # da mais antiga para a mais nova
    mais_antigas: bool  # ficou conversa antes das mensagens devolvidas
    proximo_cursor: str | None = None
    indexando: bool = False


@router.get("/{slug}/conversas/{session_id}/leitura", response_model=LeituraResposta)
async def get_leitura(
    request: Request,
    slug: str,
    session_id: str,
    limite: int = Query(default=conversas.LEITURA_PADRAO, ge=1, le=conversas.LEITURA_MAX),
    cursor: str | None = Query(default=None, max_length=4096),
) -> LeituraResposta:
    """As últimas mensagens da conversa (fala do Rica e texto do agente), só do JSONL.

    Não toca no tmux nem na linha: olhar não é trocar. Sem ferramenta, sem
    pensamento e sem o rastro do `/clear` — a mesma régua do feed.
    """
    try:
        agent, pasta, caminho, st = await _conversa_ou_404(request, slug, session_id)
    except HTTPException as exc:
        if cursor is not None and exc.status_code == 404:
            raise HTTPException(status_code=409, detail="Conversa indisponível; reinicie a leitura") from exc
        raise
    db: GrupoBorgesDB = request.app.state.db
    meta = (await db.conversa_meta_do_agente(slug)).get(session_id) or {}
    catalogo = request.app.state.conversas_catalogo
    # Acabou a parte de agora: a leitura segue na de antes do Checkpoint, com o cursor dizendo qual.
    partes = [session_id, *await asyncio.to_thread(conversas.partes_de_antes, pasta, session_id)]
    parte, _, resto = (cursor or "").rpartition("~")
    parte = parte or session_id
    achada = conversas.localizar(pasta, parte) if parte in partes else None
    if achada is None:
        raise HTTPException(status_code=409, detail="Conversa indisponível; reinicie a leitura")
    try:
        ficha, (mensagens, proximo) = await asyncio.gather(
            asyncio.to_thread(catalogo.ficha, slug, pasta, session_id, meta, conversas.nomes_do_agente(agent), caminho, st),
            asyncio.to_thread(conversas_leitura.ler_pagina, *achada, limite,
                              slug=slug, session_id=parte, cursor=resto or None),
        )
        if proximo is not None:
            proximo = f"{parte}~{proximo}" if parte != session_id else proximo
        elif parte != partes[-1]:
            proximo = f"{partes[partes.index(parte) + 1]}~"
    except CursorInvalido as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except CursorDesatualizado as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return LeituraResposta(
        id=session_id,
        **ficha,
        nota=meta.get("nota") or None,
        estrela=bool(meta.get("estrela")),
        concluida=bool(meta.get("concluida")),
        atualizada_em=st.st_mtime_ns // 1_000_000,
        mensagens=[MensagemLeitura(**m) for m in mensagens],
        mais_antigas=proximo is not None,
        proximo_cursor=proximo,
    )


class ExcluirResposta(BaseModel):
    id: str
    pasta_irma: Literal["lixeira", "ausente", "ficou"]


async def _livre_ou_409(app, agent: dict, session_id: str, st: os.stat_result) -> None:
    """409 se a conversa é a atual desta linha ou está 🔒 (régua do excluir e do retomar)."""
    (atual, deixadas, _), atuais_de_outras = await asyncio.gather(
        _atual_e_deixadas(app, agent), _atuais_de_outras_linhas_vivas(app, agent["slug"])
    )
    pasta = _pasta_no_app(app, agent)
    achada = conversas.localizar(pasta, session_id) if pasta is not None else None
    if achada is None or (achada[1].st_dev, achada[1].st_ino) != (st.st_dev, st.st_ino):
        raise HTTPException(status_code=409, detail="O JSONL mudou; tente novamente")
    st = achada[1]
    if session_id == atual:
        raise HTTPException(status_code=409, detail="É a conversa atual desta linha")
    bloqueada, dono = conversas.trava(
        session_id,
        st,
        atual=atual,
        atuais_de_outras=atuais_de_outras,
        agora=time.time(),
        deixadas=deixadas,
    )
    if bloqueada:
        onde = f"na linha {dono}" if dono else "em outro lugar (escrita há menos de 2 min)"
        raise HTTPException(status_code=409, detail=f"Conversa aberta {onde}")


@router.delete("/{slug}/conversas/{session_id}", response_model=ExcluirResposta)
async def delete_conversa(request: Request, slug: str, session_id: str) -> ExcluirResposta:
    """Manda a conversa para a lixeira (`gio trash`). 409 se for a atual ou estiver 🔒.

    As partes de antes do Checkpoint vão junto: sozinhas, voltariam à lista como outra conversa.
    """
    agent, pasta, caminho, st = await _conversa_ou_404(request, slug, session_id)
    await _livre_ou_409(request.app, agent, session_id, st)
    antes = [
        (sid, *achada) for sid in await asyncio.to_thread(conversas.partes_de_antes, pasta, session_id)
        if (achada := conversas.localizar(pasta, sid)) is not None
    ]
    for sid, _, st_antes in antes:
        await _livre_ou_409(request.app, agent, sid, st_antes)
    foram = 0
    try:
        # A ponta por último: falhou no meio, a conversa ainda está na lista.
        for sid, caminho_antes, _ in reversed(antes):
            await asyncio.to_thread(conversas.mandar_para_lixeira, pasta, sid, caminho_antes)
            foram += 1
            await request.app.state.db.apagar_conversa_meta(slug, sid)
        feito = await asyncio.to_thread(conversas.mandar_para_lixeira, pasta, session_id, caminho)
    except conversas.LixeiraIndisponivel as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except conversas.LixeiraFalhou as exc:
        detalhe = "O começo da conversa já foi para a lixeira; o resto falhou, tente de novo" if foram else str(exc)
        raise HTTPException(status_code=500, detail=detalhe) from exc
    finally:
        if foram:
            request.app.state.conversas_catalogo.notificar(slug, pasta)
    await request.app.state.db.apagar_conversa_meta(slug, session_id)
    request.app.state.conversas_catalogo.notificar(slug, pasta)
    return ExcluirResposta(**feito)


# ---------- F5: estacionar, Nova conversa e /operacao ----------


class EstacionarPedido(BaseModel):
    titulo: str = Field(min_length=1, max_length=200)
    nota: str | None = Field(default=None, max_length=1000)


class EstacionarResposta(BaseModel):
    id: str
    titulo: str
    nota: str | None


_NOTA_MAX = 300


@router.post("/{slug}/conversas/estacionar", response_model=EstacionarResposta)
async def post_estacionar(
    request: Request, slug: str, pedido: EstacionarPedido
) -> EstacionarResposta:
    """Chamado **pelo agente**: título e nota da conversa atual dele.

    Vale com ou sem Nova conversa em curso; se houver uma esperando, ela segue.
    Título e nota viram uma linha só: os dois vão para a lista, onde quebra
    de linha não tem onde morar.
    """
    agent = await _get_agent_or_404(request, slug)
    if not _eh_cc(agent):
        raise HTTPException(status_code=409, detail="motor_sem_conversas")
    titulo = operacao.linha_unica(pedido.titulo)
    if not titulo:
        raise HTTPException(status_code=422, detail="titulo_vazio")
    nota = operacao.linha_unica(pedido.nota, _NOTA_MAX) if pedido.nota else ""
    db: GrupoBorgesDB = request.app.state.db
    session_id = await _atual_da_linha(request.app, agent)
    if session_id is None:
        raise HTTPException(status_code=409, detail="sem_conversa_atual")
    await db.estacionar_conversa(slug, session_id, titulo, nota or None, int(time.time() * 1000))
    operacao.avisar_estacionou(slug, session_id, titulo)
    return EstacionarResposta(id=session_id, titulo=titulo, nota=nota or None)


class OperacaoResposta(BaseModel):
    id: str | None
    session_id: str | None = None
    fase: Literal["estacionando", "religando", "pronta", "erro"] | None
    desde: int | None  # epoch ms da entrada na fase
    detalhe: str | None = None


def _operacao_resposta(slug: str, op: operacao.Operacao | None = None) -> OperacaoResposta:
    op = op or operacao.estado(slug)
    if op is None:
        return OperacaoResposta(id=None, fase=None, desde=None)
    return OperacaoResposta(id=op.id, session_id=op.session_id,
                            fase=op.fase, desde=op.desde, detalhe=op.detalhe)


@router.get("/{slug}/conversas/operacao", response_model=OperacaoResposta)
async def get_operacao(request: Request, slug: str) -> OperacaoResposta:
    """A fase da operação deste agente, para a tela mostrar os passos da espera."""
    await _get_agent_or_404(request, slug)
    return _operacao_resposta(slug)


class NovaPedido(BaseModel):
    forcar: bool = False
    operacao_id: str | None = None


class NovaResposta(OperacaoResposta):
    titulo: str | None = None
    nota: bool = False  # o agente estacionou a tempo


class _Falha(RuntimeError):
    """Passo da operação que não se cumpriu; o texto vai para a tela."""


#: As tarefas das operações vivem aqui: `create_task` sem referência pode ser
#: recolhido pelo coletor no meio do caminho.
_tarefas: set[asyncio.Task] = set()


def _url_da_api(request: Request) -> str:
    """Endereço da API por dentro da VPS, para o `curl` do agente.

    A porta é a que o uvicorn ocupa (`scope["server"]`), não a do cabeçalho:
    pelo `tailscale serve` o cabeçalho traz a `:3445`, que o agente não alcança
    sem identidade da tailnet.
    """
    settings = getattr(request.app.state, "settings", None)
    fixa = getattr(settings, "api_url_agentes", "") if settings is not None else ""
    if fixa:
        return fixa
    servidor = request.scope.get("server")
    porta = servidor[1] if servidor and servidor[1] else 8000
    return f"http://127.0.0.1:{porta}"


async def _ocioso(db: GrupoBorgesDB, slug: str) -> bool:
    agent = await db.get_agent(slug)
    return agent is None or not _esta_ocupado(agent)


async def _interromper(db: GrupoBorgesDB, slug: str, tmux_session: str) -> None:
    """Escape no pane. O turno interrompido não grava fim de turno no JSONL, então
    o `lifecycle_status` ficaria em `trabalhando` por até 5 min — e o `/clear`
    seguinte não depende dele. Limpa aqui, como o `/interromper` faz no caso
    do pedido devolvido à caixa."""
    resultado = await tmux_driver.interrupt(tmux_session)
    if not resultado.get("parado"):
        raise _Falha("não consegui interromper o agente")
    await db.clear_agent_lifecycle(slug)


async def _validar_ociosidade(
    db: GrupoBorgesDB, agent: dict, op: operacao.Operacao,
) -> claude_runtime.ClaudeRuntime | None:
    ocioso = await _ocioso(db, agent["slug"])
    runtime = await claude_runtime.read_runtime(agent["tmux_session"], agent["workspace_path"])
    if not ocioso or (runtime and runtime.status == "busy"):
        if not op.forcar:
            raise _Falha("ocupado")
        await _interromper(db, agent["slug"], agent["tmux_session"])
    return runtime


async def _estacionar_atual(
    app,
    agent: dict,
    op: operacao.Operacao,
    *,
    sessao_antes: str | None,
    ocupado: bool,
    url_base: str,
    para: str,
) -> str | None:
    """Passo comum da Nova e do Retomar: separa a nota e deixa o agente ocioso.

    Sessão confirmada pelo processo vivo não espera nada: a nota sai depois da
    troca (`_guardar_saida` / `_fechar_saida`). Sem confirmação, pede ao próprio
    agente e espera.
    Ocupado (só chega aqui com `forcar`): interrompe e segue sem a nota.
    """
    slug, tmux_session = agent["slug"], agent["tmux_session"]
    db = app.state.db
    if ocupado:
        await _interromper(db, slug, tmux_session)
        return sessao_antes
    if sessao_antes is None:
        return sessao_antes
    pasta = _pasta_no_app(app, agent)
    runtime = await _validar_ociosidade(db, agent, op)
    if pasta and runtime and runtime.session_id == sessao_antes:
        op.anotar = (pasta, sessao_antes)
        return sessao_antes

    op.aguardando = sessao_antes
    entrega = await tmux_driver.send_message(
        tmux_session, operacao.mensagem_de_estacionar(url_base, slug, para), limpar_campo=True,
    )
    if not entrega.delivered:
        motivo = entrega.message or entrega.outcome
        raise _Falha(f"o pedido de estacionar não chegou ao agente ({motivo})")

    async def estacionou() -> bool:
        return op.estacionou

    await operacao.esperar(estacionou, operacao.PRAZO_ESTACIONAR_S)
    sessao_antes = op.aguardando
    op.aguardando = None
    # Mandado no meio do turno, o `/clear` chega mas não vira comando.
    if not await operacao.esperar(lambda: _ocioso(db, slug), operacao.PRAZO_OCIOSO_S):
        await _interromper(db, slug, tmux_session)
    return sessao_antes


async def _guardar_saida(app, agent: dict, op: operacao.Operacao) -> None:
    """ANTES do comando da troca: marca a que sai, para não sumir do Histórico (F17).

    Sem título nem nota inventados: a lista segue a ordem de queda até o Haiku
    responder. Conversa sem fala não é marcada e continua escondida como curta.
    """
    if op.anotar is None:
        return
    pasta, sid = op.anotar
    db: GrupoBorgesDB = app.state.db
    slug = agent["slug"]
    try:
        if not await asyncio.to_thread(troca_claude.tem_fala, pasta, sid):
            return
        meta = (await db.conversa_meta_do_agente(slug)).get(sid) or {}
        op.titulo = await asyncio.to_thread(
            conversas.titulo_de, pasta, sid,
            nomes=conversas.nomes_do_agente(agent), meta=meta,
        )
        em_ms = int(time.time() * 1000)
        await db.estacionar_conversa(slug, sid, meta.get("titulo"), None, em_ms)
        op.provisorio = (em_ms, meta.get("titulo"), meta.get("nota"), meta.get("estacionada_em"))
    except Exception:  # noqa: BLE001 — guardar não pode impedir a troca
        logger.exception("conversas: não guardei a que sai de %s", slug)


async def _fechar_saida(app, agent: dict, op: operacao.Operacao) -> None:
    """Comando entregue: pede a nota ao Haiku. Nem entregue: desfaz a marca.

    Entrega incerta sem prova da troca deixa a marca, sem pedir nota.
    """
    if op.anotar is None or op.provisorio is None:
        return
    pasta, sid = op.anotar
    db: GrupoBorgesDB = app.state.db
    slug = agent["slug"]
    carimbo, *antes = op.provisorio
    if op.entrega == "sim":
        tarefa = asyncio.create_task(_anotar_saida(db, slug, pasta, sid, carimbo))
        _tarefas.add(tarefa)
        tarefa.add_done_callback(_tarefas.discard)
    elif op.entrega == "nao":
        try:
            await db.desfazer_estacionamento(slug, sid, carimbo, *antes)
        except Exception:  # noqa: BLE001
            logger.exception("conversas: não desfiz a marca de %s em %s", sid, slug)


def _entrega_de(resultado: tmux_driver.DeliveryResult) -> Literal["nao", "incerta", "sim"]:
    if resultado.delivered:
        return "sim"
    return "nao" if resultado.safe_to_resend else "incerta"


async def _anotar_saida(
    db: GrupoBorgesDB, slug: str, pasta: Path, sid: str, estacionada_em: int
) -> None:
    try:
        rapida = await troca_claude.nota_rapida(pasta, sid)
        if rapida is None:
            logger.warning("conversas: %s de %s ficou sem nota do Haiku", sid, slug)
            return
        await db.anotar_conversa(slug, sid, *rapida, estacionada_em)
    except Exception:  # noqa: BLE001 — ninguém espera esta tarefa
        logger.exception("conversas: nota de %s em %s falhou", sid, slug)


async def _renomear_nova(tmux_session: str, agent: dict) -> None:
    """A conversa nova nasce sem nome e sem `agent-name` (F1/M2). Ela recebe o do
    agente, que é o que o rodapé do card (`session_name`) mostra. Melhor esforço.

    O envio segura o lock de despacho do pane: mensagem do Rica não se mistura.
    """
    try:
        entrega = await tmux_driver.send_message(
            tmux_session, f"/rename {agent['name']}", limpar_campo=True,
        )
        if not entrega.delivered:
            motivo = entrega.message or entrega.outcome
            logger.warning("conversas: /rename em %s não confirmado (%s)", tmux_session, motivo)
    except Exception:  # noqa: BLE001 — a troca já está feita
        logger.exception("conversas: /rename em %s falhou", tmux_session)


async def _conduzir_nova(
    app, agent: dict, op: operacao.Operacao, *, ocupado: bool, url_base: str
) -> None:
    """Fluxo da F5: estacionar → ocioso → `/clear` → `/rename <agente>`."""
    db: GrupoBorgesDB = app.state.db
    slug, tmux_session = agent["slug"], agent["tmux_session"]
    try:
        sessao_antes = await _atual_da_linha(app, agent)
        sessao_antes = await _estacionar_atual(
            app, agent, op, sessao_antes=sessao_antes, ocupado=ocupado,
            url_base=url_base, para="nova",
        )

        if not op.estacionou and sessao_antes is not None:
            metas = await db.conversa_meta_do_agente(slug)
            op.titulo = await asyncio.to_thread(
                conversas.titulo_de,
                _pasta_no_app(app, agent),
                sessao_antes,
                nomes=conversas.nomes_do_agente(agent),
                meta=metas.get(sessao_antes),
            )

        operacao.avancar(op, "religando")
        pasta = _pasta_no_app(app, agent)
        if pasta is None:
            raise _Falha("a pasta de conversas deste agente não é só dele")
        id_antes_do_clear = await _atual_da_linha(app, agent) or sessao_antes
        ja_havia = await asyncio.to_thread(conversas.ids_na_pasta, pasta)
        nova: str | None = None

        async def nasceu() -> bool:
            nonlocal nova
            observada = await claude_runtime.runtime_for_agent(agent)
            confirmada = observada.session_id if observada is not None else None
            if confirmada is not None:
                if confirmada != id_antes_do_clear and confirmada not in ja_havia:
                    nova = confirmada
                return nova is not None
            # O primeiro JSONL pode existir antes de haver mensagens no banco.
            novas = await asyncio.to_thread(conversas.ids_na_pasta, pasta) - ja_havia
            if len(novas) > 1:
                raise _Falha("mais de uma conversa apareceu durante a troca")
            if novas:
                nova = novas.pop()
            return nova is not None

        # Também no lançador local (notebook/Arsenal): religar o agente a cada Nova
        # conversa caía na falha de arranque do Telegram do CC (19/12).
        # `/clear` puro. Com argumento (`/clear <título>`), o CC grava o comando
        # como primeira mensagem da conversa NOVA e o modelo lê o título velho
        # como se fosse pedido (F11). O título da que sai já mora na
        # `conversa_meta`, que vem antes do `custom-title` na ordem de queda.
        await _guardar_saida(app, agent, op)
        entrega = await tmux_driver.send_message(tmux_session, "/clear", limpar_campo=True)
        op.entrega = _entrega_de(entrega)
        # /clear pode redesenhar antes do recibo de entrega. A mudança do
        # UUID no pane confirma a operação mesmo quando o envio é incerto.
        if entrega.safe_to_resend:
            motivo = entrega.message or entrega.outcome
            raise _Falha(f"o /clear não chegou ao agente ({motivo})")

        if not await operacao.esperar(nasceu, operacao.PRAZO_CONVERSA_NOVA_S) or nova is None:
            if not entrega.delivered:
                motivo = entrega.message or entrega.outcome
                raise _Falha(f"o /clear não chegou ao agente ({motivo})")
            raise _Falha("o /clear foi enviado, mas a conversa nova não apareceu")
        op.entrega = "sim"
        operacao.registrar_troca(slug, sessao_antes, nova)
        await _gravar_anterior(db, slug, sessao_antes)
        # A troca já ocorreu: o chat não espera o nome, nem depende dele.
        await _publicar_troca(app, agent, op, de=sessao_antes, entrou=nova, motivo="nova")
        # `pronta` antes do nome: a tela já liberou, e outra troca não pode levar 409.
        operacao.avancar(op, "pronta")
        await _renomear_nova(tmux_session, agent)
    except _Falha as exc:
        operacao.avancar(op, "erro", str(exc))
    except Exception as exc:  # noqa: BLE001 — a fase nunca pode ficar presa em curso
        logger.exception("conversas: Nova conversa de %s falhou", slug)
        operacao.avancar(op, "erro", f"falha inesperada ({exc.__class__.__name__})")
    finally:
        op.aguardando = None
        await _fechar_saida(app, agent, op)


@router.post("/{slug}/conversas/nova", response_model=NovaResposta)
async def post_nova(request: Request, slug: str, pedido: NovaPedido | None = None):
    """Estaciona a conversa atual e abre uma nova na mesma linha.

    - 409 `ocupado`: agente no meio de um turno (com `forcar`, interrompe e
      segue sem a nota); `operacao_em_curso`; `desligado`; `motor_sem_conversas`.
    - Resposta síncrona com teto de 90 s. Passou disso, 202 com a fase em que
      está — a operação segue no servidor e a tela acompanha pelo `/operacao`.
    - 502 com `{fase: erro, detalhe}` quando um passo não se cumpre.
    """
    forcar = bool(pedido and pedido.forcar)
    agent = await _get_agent_or_404(request, slug)
    if not _eh_cc(agent):
        raise HTTPException(status_code=409, detail="motor_sem_conversas")
    try:
        vivas = await tmux_driver.list_session_names()
    except Exception as exc:  # noqa: BLE001 — sem inventário, o envio dirá
        logger.warning("conversas: inventário do tmux falhou na Nova conversa (%s)", exc)
    else:
        if agent["tmux_session"] not in vivas:
            raise HTTPException(status_code=409, detail="desligado")
    atual = operacao.estado(slug)
    if atual is not None and atual.fase in operacao.EM_CURSO:
        raise HTTPException(status_code=409, detail="operacao_em_curso")
    ocupado = _esta_ocupado(agent)
    if ocupado and not forcar:
        raise HTTPException(status_code=409, detail="ocupado")
    if slug in operacao.recarregando_mcp:
        raise HTTPException(status_code=409, detail=operacao.AVISO_RECARGA_MCP)
    try:
        op = operacao.comecar(slug, pedido.operacao_id if pedido else None)
        op.forcar = forcar
    except operacao.OperacaoEmCurso as exc:
        raise HTTPException(status_code=409, detail="operacao_em_curso") from exc

    tarefa = asyncio.create_task(
        _conduzir_nova(request.app, agent, op, ocupado=ocupado, url_base=_url_da_api(request))
    )
    return await _responder(slug, op, tarefa)


# ---------- F6: Retomar ----------


async def _subir_e_esperar(
    agent: dict, pasta: Path, resume_session_id: str | None, modelo: str | None = None
) -> str | None:
    """Sobe a linha e espera ela ficar pronta. `None` = pronta; senão, o motivo.

    Pronta = caixa de input vazia e, no `--resume`, ID pedido no registro
    do Claude ou no JSONL atualizado na largada. Diálogo de
    retomada na tela leva Escape — o único atalho seguro nos dois diálogos, ver
    `tmux_driver._MARCAS_DE_DIALOGO_DE_RETOMADA`. Os Escapes ficam espaçados:
    dois seguidos numa caixa vazia abrem o menu de voltar no histórico do CC.
    """
    tmux_session = agent["tmux_session"]
    try:
        await tmux_driver.boot_agent(tmux_session, resume_session_id, modelo)
    except tmux_driver.TmuxSessionBusyError:
        return "já havia um boot deste agente em curso"
    except (ValueError, libtmux_exc.LibTmuxException) as exc:
        return f"o boot falhou ({exc})"

    return await _esperar_linha(agent, pasta, resume_session_id)


async def _esperar_linha(
    agent: dict, pasta: Path, resume_session_id: str | None, *, no_pane: bool = False
) -> str | None:
    tmux_session = agent["tmux_session"]
    visto: dict[str, object] = {"estado": "ausente", "escapes": 0, "desde_escape": 99}

    async def pronta() -> bool:
        estado = await tmux_driver.estado_da_largada(tmux_session)
        visto["estado"] = estado
        visto["desde_escape"] = int(visto["desde_escape"]) + 1
        if estado == "dialogo":
            if (
                int(visto["escapes"]) < operacao.ESCAPES_NO_DIALOGO
                and int(visto["desde_escape"]) * operacao.PASSO_S >= operacao.ENTRE_ESCAPES_S
            ):
                await tmux_driver.send_named_key(tmux_session, "Escape")
                visto["escapes"] = int(visto["escapes"]) + 1
                visto["desde_escape"] = 0
            return False
        if estado != "pronta":
            return False
        if resume_session_id is None:
            return True
        runtime = await claude_runtime.runtime_for_agent(agent)
        if runtime is not None and runtime.session_id is not None:
            return runtime.session_id == resume_session_id
        if no_pane:
            return False  # A escrita no JSONL não prova a troca no processo vivo.
        return await asyncio.to_thread(conversas.mais_recente, pasta) == resume_session_id

    prazo = operacao.PRAZO_CONVERSA_NOVA_S if no_pane else operacao.PRAZO_LARGADA_S
    if await operacao.esperar(pronta, prazo):
        return None
    if visto["estado"] == "dialogo":
        return "a linha ficou parada num diálogo de retomada do Claude Code"
    if visto["estado"] == "pronta":
        return "a linha subiu, mas não na conversa pedida"
    return f"a linha não ficou pronta em {int(prazo)} s"


async def _retomar_no_pane(
    agent: dict, pasta: Path, anterior: str, alvo: str, *,
    op: operacao.Operacao, marcar_briefing: Callable[[], Awaitable[None]],
) -> bool:
    sessao = agent["tmux_session"]
    try:
        # Até um shell em primeiro plano grava em tasks/*.output. Dê tempo
        # para o Escape do turno forçado aparecer no registro antes de limpar.
        async def livre() -> bool:
            runtime = await claude_runtime.runtime_for_agent(agent)
            if runtime and runtime.status == "busy" and not op.forcar:
                raise _Falha("ocupado")
            return bool(runtime and runtime.session_id == anterior and runtime.status != "busy")

        if not await operacao.esperar(livre, 2.0):
            return False
        # chat:killAgents exige duas confirmações em até três segundos.
        async with asyncio.timeout(3):
            for tecla in ("C-x", "C-k") * 2:
                if not await tmux_driver.send_named_key(sessao, tecla):
                    return False
        if not await asyncio.to_thread(troca_claude.parar_shells, sessao, anterior):
            return False
        await marcar_briefing()
        entrega = await tmux_driver.send_message(sessao, f"/resume {alvo}", limpar_campo=True)
        op.entrega = _entrega_de(entrega)
        if entrega.safe_to_resend:
            return False
        return await _esperar_linha(agent, pasta, alvo, no_pane=True) is None
    except _Falha:
        raise
    except Exception as exc:  # noqa: BLE001 — falha no pane ainda permite o boot
        logger.warning("conversas: /resume em %s falhou (%s)", sessao, exc)
        return False


async def _conduzir_retomar(
    app,
    agent: dict,
    op: operacao.Operacao,
    *,
    alvo: str,
    st_alvo: os.stat_result,
    viva: bool,
    ocupado: bool,
    url_base: str,
) -> None:
    """Estaciona e tenta /resume na linha viva. Se preciso, religa com --resume.

    Falhou a subida, a linha volta na conversa de antes (`--continue`, com o
    JSONL dela tocado para ser o mais recente) e a resposta é erro legível —
    nunca linha morta calada.
    """
    db: GrupoBorgesDB = app.state.db
    slug, tmux_session = agent["slug"], agent["tmux_session"]
    try:
        pasta = _pasta_no_app(app, agent)
        if pasta is None:
            raise _Falha("a pasta de conversas deste agente não é só dele")
        sessao_antes = await _atual_da_linha(app, agent)
        if viva:
            sessao_antes = await _estacionar_atual(
                app, agent, op, sessao_antes=sessao_antes, ocupado=ocupado,
                url_base=url_base, para="retomar",
            )

        # Estacionar pode levar vários segundos: o alvo precisa continuar livre.
        try:
            await _livre_ou_409(app, agent, alvo, st_alvo)
        except HTTPException as exc:
            raise _Falha(str(exc.detail)) from exc
        operacao.avancar(op, "religando")
        # O gancho pode chegar antes da mudança do registro. Preserve o mtime
        # original inclusive se o /resume tocar o JSONL e for preciso religar.
        achada = await asyncio.to_thread(conversas.localizar, pasta, alvo)
        atividade_ms = achada[1].st_mtime_ns // 1_000_000 if achada else None

        async def marcar_briefing() -> None:
            operacao.tirar_briefing(slug, alvo)
            await db.marcar_retomada(slug, alvo, int(time.time() * 1000), atividade_ms)

        await _guardar_saida(app, agent, op)
        retomou = False
        if viva and sessao_antes:
            retomou = await _retomar_no_pane(
                agent, pasta, sessao_antes, alvo, op=op, marcar_briefing=marcar_briefing,
            )
        if not retomou:
            if viva and not op.forcar:
                await _validar_ociosidade(db, agent, op)
            await asyncio.to_thread(desligamento_deliberado.marcar, tmux_session)
            try:
                desligado = await tmux_driver.shutdown_agent(tmux_session)
                if desligado.get("scopes_resistiram"):
                    logger.warning(
                        "conversas: retomar em %s com scopes que resistiram: %s",
                        slug, desligado["scopes_resistiram"],
                    )
                await marcar_briefing()
                motivo = await _subir_e_esperar(agent, pasta, alvo, _modelo_de_largada(agent))
                if motivo is not None:
                    logger.warning("conversas: retomar %s em %s falhou: %s", alvo, slug, motivo)
                    raise _Falha(f"não consegui retomar a conversa: {motivo}; "
                                 + await _voltar_para_a_anterior(agent, pasta, sessao_antes))
            finally:
                await asyncio.to_thread(desligamento_deliberado.desmarcar, tmux_session)
        op.entrega = "sim"
        operacao.registrar_troca(slug, sessao_antes, alvo)
        if sessao_antes != alvo:
            await _gravar_anterior(db, slug, sessao_antes)
        await _publicar_troca(app, agent, op, de=sessao_antes, entrou=alvo, motivo="retomar")
        operacao.avancar(op, "pronta")
    except _Falha as exc:
        operacao.avancar(op, "erro", str(exc))
    except Exception as exc:  # noqa: BLE001 — a fase nunca pode ficar presa em curso
        logger.exception("conversas: Retomar em %s falhou", slug)
        operacao.avancar(op, "erro", f"falha inesperada ({exc.__class__.__name__})")
    finally:
        op.aguardando = None
        await _fechar_saida(app, agent, op)


async def _gravar_anterior(db: GrupoBorgesDB, slug: str, deixada: str | None) -> None:
    """Grava a conversa que a linha acabou de deixar, para o "Voltar pra anterior".

    No banco, não em memória: o atalho sobrevive a restart da API. Falhar
    aqui não desfaz a troca, que já aconteceu.
    """
    if deixada is None:
        return
    try:
        await db.gravar_anterior(slug, deixada, int(time.time() * 1000))
    except Exception:  # noqa: BLE001
        logger.exception("conversas: não gravei a anterior de %s", slug)


async def _publicar_troca(
    app, agent: dict, op: operacao.Operacao, *, de: str | None, entrou: str, motivo: str
) -> None:
    """Avisa o stream do chat que a linha trocou de conversa (F13).

    Antes da fase `pronta`: quando a tela vê `pronta` no `/operacao`, o evento
    já saiu. No Retomar, espera até `PRAZO_BRIEFING_S` o gancho da largada
    levar o briefing, que vai junto. Título e nota são da conversa que entra
    (a Nova não tem nenhum); `de_titulo` é o que a que saiu recebeu agora.
    """
    slug = agent["slug"]
    titulo: str | None = None
    nota: str | None = None
    briefing: str | None = None
    if motivo == "retomar":
        async def gancho_respondeu() -> bool:
            return operacao.briefing_entregue(slug, entrou)

        await operacao.esperar(gancho_respondeu, operacao.PRAZO_BRIEFING_S)
        briefing = operacao.tirar_briefing(slug, entrou)
        # A troca já aconteceu: sem título, o aviso sai do mesmo jeito.
        try:
            meta = (await app.state.db.conversa_meta_do_agente(slug)).get(entrou)
            titulo = await asyncio.to_thread(
                conversas.titulo_de,
                _pasta_no_app(app, agent),
                entrou,
                nomes=conversas.nomes_do_agente(agent),
                meta=meta,
            )
            nota = (meta or {}).get("nota") or None
        except Exception:  # noqa: BLE001
            logger.exception("conversas: título da retomada %s em %s", entrou, slug)
    op.session_id = entrou
    operacao.publicar_troca(
        slug,
        {
            "session_id": entrou,
            "operacao_id": op.id,
            "de": de,
            "de_titulo": op.titulo,
            "motivo": motivo,
            "titulo": titulo,
            "nota": nota,
            "briefing": briefing,
            "at": int(time.time() * 1000),
        },
    )


async def _voltar_para_a_anterior(
    agent: dict, pasta: Path, sessao_antes: str | None
) -> str:
    """Religa com `--continue` e diz em uma frase como a linha ficou.

    O `--resume` que falhou pode ter deixado o JSONL pedido como o mais recente
    da pasta, e é o mais recente que o `--continue` pega. Tocar o da conversa
    de antes devolve a linha a ela.
    """
    achada = conversas.localizar(pasta, sessao_antes) if sessao_antes else None
    if achada is not None:
        try:
            await asyncio.to_thread(os.utime, achada[0])
        except OSError as exc:
            logger.warning("conversas: não toquei o JSONL de %s (%s)", sessao_antes, exc)
    motivo = await _subir_e_esperar(agent, pasta, None)
    if motivo is None:
        return "a linha voltou na conversa anterior"
    logger.error("conversas: a volta com --continue em %s também falhou: %s", agent["tmux_session"], motivo)
    return f"e a linha também não voltou ({motivo}) — ligue o agente pelo botão Ligar"


@router.post("/{slug}/conversas/{session_id}/retomar", response_model=NovaResposta)
async def post_retomar(
    request: Request, slug: str, session_id: str, pedido: NovaPedido | None = None
):
    """Troca a conversa da linha por `session_id`: tenta /resume antes de religar.

    - 404: a conversa não é deste agente.
    - 409 `É a conversa atual…` / `Conversa aberta…` (🔒); `ocupado` (com
      `forcar`, interrompe e segue sem a nota); `operacao_em_curso`;
      `motor_sem_conversas`.
    - Agente desligado: não há o que estacionar, sobe direto na conversa pedida.
    - Mesmas respostas da Nova: 200 `pronta`, 502 `{fase: erro, detalhe}`, 202
      depois de 90 s com a operação seguindo no servidor.
    """
    forcar = bool(pedido and pedido.forcar)
    agent = await _get_agent_or_404(request, slug)
    if not _eh_cc(agent):
        raise HTTPException(status_code=409, detail="motor_sem_conversas")
    _, _, _, st = await _conversa_ou_404(request, slug, session_id)
    await _livre_ou_409(request.app, agent, session_id, st)
    try:
        viva = agent["tmux_session"] in await tmux_driver.list_session_names()
    except Exception as exc:  # noqa: BLE001 — sem inventário, trata como viva
        logger.warning("conversas: inventário do tmux falhou no Retomar (%s)", exc)
        viva = True
    atual = operacao.estado(slug)
    if atual is not None and atual.fase in operacao.EM_CURSO:
        raise HTTPException(status_code=409, detail="operacao_em_curso")
    ocupado = viva and _esta_ocupado(agent)
    if ocupado and not forcar:
        raise HTTPException(status_code=409, detail="ocupado")
    if slug in operacao.recarregando_mcp:
        raise HTTPException(status_code=409, detail=operacao.AVISO_RECARGA_MCP)
    try:
        op = operacao.comecar(slug, pedido.operacao_id if pedido else None)
        op.forcar = forcar
    except operacao.OperacaoEmCurso as exc:
        raise HTTPException(status_code=409, detail="operacao_em_curso") from exc

    tarefa = asyncio.create_task(
        _conduzir_retomar(
            request.app, agent, op, alvo=session_id, st_alvo=st, viva=viva, ocupado=ocupado,
            url_base=_url_da_api(request),
        )
    )
    return await _responder(slug, op, tarefa)


async def _responder(slug: str, op: operacao.Operacao, tarefa: asyncio.Task):
    """Segura a resposta até o teto de 90 s; a operação segue no servidor depois."""
    _tarefas.add(tarefa)
    tarefa.add_done_callback(_tarefas.discard)
    teto = operacao.TETO_RESPOSTA_S
    if tmux_driver.local_launcher_enabled():
        teto = min(teto, operacao.TETO_RESPOSTA_LOCAL_S)
    try:
        await asyncio.wait_for(asyncio.shield(tarefa), timeout=teto)
    except TimeoutError:
        pass

    corpo = NovaResposta(
        **_operacao_resposta(slug, op).model_dump(), titulo=op.titulo, nota=op.estacionou
    )
    if op.fase == "erro":
        if op.detalhe == "ocupado":
            raise HTTPException(status_code=409, detail="ocupado")
        return JSONResponse(status_code=502, content=corpo.model_dump())
    if op.fase in operacao.EM_CURSO:
        return JSONResponse(status_code=202, content=corpo.model_dump())
    return corpo


# ---------- F7: briefing de retorno ----------

#: Por quanto tempo depois do Retomar a largada ainda recebe o briefing.
VALIDADE_BRIEFING_MS = 10 * 60 * 1000


class BriefingResposta(BaseModel):
    briefing: str  # vazio = nada a dizer (não foi retomada agora, ou nada mudou)


async def _agente_da_linha(request: Request, slug: str) -> dict:
    """O agente pelo slug ou pela sessão tmux — o gancho só sabe a sessão (`#S`).

    São diferentes no Canário: slug `canarinho`, sessão `canario`.
    """
    db: GrupoBorgesDB = request.app.state.db
    agent = await db.get_agent(slug)
    if agent is None:
        agent = next((a for a in await db.list_agents() if a.get("tmux_session") == slug), None)
    if agent is None:
        raise HTTPException(status_code=404, detail=f"Agent {slug} não encontrado")
    return agent


@router.get("/{slug}/conversas/{session_id}/briefing", response_model=BriefingResposta)
async def get_briefing(request: Request, slug: str, session_id: str) -> BriefingResposta:
    """Chamado pelo gancho `SessionStart` (`scripts/briefing-retorno.sh`).

    Só fala com a conversa que o cockpit acabou de retomar: a `retomada_em`
    vale 10 min e é gasta na primeira chamada, saia texto ou não. `--continue`
    do Ligar comum chega igual ao gancho (`source: resume`, F1) e cai aqui sem
    marca: vazio.
    """
    agent = await _agente_da_linha(request, slug)
    pasta = _pasta_do_agente(request, agent) if _eh_cc(agent) else None
    achada = conversas.localizar(pasta, session_id) if pasta is not None else None
    if achada is None:
        raise HTTPException(status_code=404, detail="Conversa não encontrada")
    db: GrupoBorgesDB = request.app.state.db
    agora = time.time()
    marca = await db.consumir_retomada(
        agent["slug"], session_id, int(agora * 1000), VALIDADE_BRIEFING_MS
    )
    if marca is None:
        return BriefingResposta(briefing="")
    desde_ms = marca.get("atividade_em") or marca["retomada_em"]
    arquivos = await asyncio.to_thread(
        conversas.arquivos_de, *achada, cwd_padrao=agent.get("workspace_path")
    )
    texto = await asyncio.to_thread(
        briefing_retorno.montar, arquivos, desde=desde_ms / 1000, agora=agora
    )
    # O Retomar põe este texto no `conversa-trocada` do chat (F13).
    operacao.guardar_briefing(agent["slug"], session_id, texto)
    return BriefingResposta(briefing=texto)


# ---------- aquecimento do cache da lista ----------


async def pastas_do_catalogo(app):
    pastas = []
    for agent in await app.state.db.list_agents():
        if _eh_cc(agent) and agent.get("workspace_path"):
            pasta = _pasta_no_app(app, agent)
            if pasta is not None:
                pastas.append((agent["slug"], pasta))
    return pastas


async def voltar_por_copia(app, agent: dict, caminho: Path, ponto_id: str, corte: str) -> str:
    """`/voltar` até uma mensagem de canal: copia a conversa cortada e religa nela.

    O menu nativo não lista mensagem do Telegram. A cópia (`rewind.fork_ate`)
    deixa a original intacta e gravada como "anterior" — dá pra voltar pra ela.
    Falhou a cópia ou a subida, a linha religa na conversa de antes.
    """
    from services import checkpoints, rewind

    db: GrupoBorgesDB = app.state.db
    slug, tmux_session = agent["slug"], agent["tmux_session"]
    pasta = _pasta_no_app(app, agent)
    if pasta is None:
        raise rewind.RewindError("sem_conversa_atual")
    try:
        op = operacao.comecar(slug)
    except operacao.OperacaoEmCurso as exc:
        raise rewind.RewindError("troca_de_conversa_em_curso") from exc
    sessao_antes = caminho.stem
    try:
        operacao.avancar(op, "religando")
        await asyncio.to_thread(desligamento_deliberado.marcar, tmux_session)
        try:
            await tmux_driver.shutdown_agent(tmux_session)
            try:
                nova = await asyncio.to_thread(
                    rewind.fork_ate, sessao_antes, corte, agent["workspace_path"]
                )
            except rewind.RewindError:
                logger.warning("rewind: cópia de %s em %s falhou", sessao_antes, slug)
                await _voltar_para_a_anterior(agent, pasta, sessao_antes)
                raise
            # Antes de subir: a frota já lê o id novo no boot, e a cópia fica em disco
            # mesmo que a subida falhe.
            await asyncio.to_thread(checkpoints.registrar_copia, sessao_antes, nova)
            motivo = await _subir_e_esperar(agent, pasta, nova)
            if motivo is not None:
                logger.warning("rewind: subir %s em %s falhou: %s", nova, slug, motivo)
                await _voltar_para_a_anterior(agent, pasta, sessao_antes)
                raise rewind.RewindError("religar_falhou")
            operacao.registrar_troca(slug, sessao_antes, nova)
            await _gravar_anterior(db, slug, sessao_antes)
            await _publicar_troca(app, agent, op, de=sessao_antes, entrou=nova, motivo="voltar")
            operacao.avancar(op, "pronta")
            return nova
        finally:
            await asyncio.to_thread(desligamento_deliberado.desmarcar, tmux_session)
    except rewind.RewindError as exc:
        operacao.avancar(op, "erro", str(exc))
        raise
    except Exception:
        logger.exception("rewind: volta por cópia em %s falhou", slug)
        operacao.avancar(op, "erro", "falha inesperada")
        raise
