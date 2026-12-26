"""Catálogo recuperável de resumos, independente do ledger de eventos do watcher."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path

from services import briefing_retorno, checkpoints, conversas
from services.conversas_cursor import CursorDesatualizado, codificar, decodificar, marca_arquivo

logger = logging.getLogger(__name__)
_LOTE_BYTES = 4 << 20
_RECONCILIACAO_S = 15


def _resumo(row) -> conversas._Resumo:
    dados = json.loads(row["resumo"])
    dados["arquivos"] = set(dados["arquivos"])
    return conversas._Resumo(**dados)


def _serializar(resumo: conversas._Resumo) -> str:
    dados = asdict(resumo)
    dados["arquivos"] = sorted(resumo.arquivos)
    return json.dumps(dados, ensure_ascii=False)


def _identidade(st):
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _identidade_row(row):
    return row["device"], row["inode"], row["tamanho"], row["mtime_ns"], row["ctime_ns"]


def _revisao(chaves) -> str:
    return hashlib.sha256(json.dumps(chaves).encode()).hexdigest()


class CatalogoConversas:
    def __init__(self, db):
        self.db = db
        self._prontos: set[tuple[str, str]] = set()
        self._mudancas: dict[tuple[str, str], int] = {}
        self._erros: dict[tuple[str, str], int] = {}
        self._acordar = asyncio.Event()
        self._parar = False
        self._task: asyncio.Task | None = None

    def acordar(self) -> None:
        self._acordar.set()

    def notificar(self, slug: str, pasta: Path) -> None:
        chave = (slug, str(pasta))
        self._prontos.discard(chave)
        self._mudancas[chave] = self._mudancas.get(chave, 0) + 1
        self.acordar()

    def iniciar(self, pastas) -> None:
        self._task = asyncio.create_task(self._run(pastas), name="conversas-catalogo")

    async def parar(self) -> None:
        self._parar = True
        self.acordar()
        if self._task is not None:
            await self._task

    async def _run(self, pastas) -> None:
        while not self._parar:
            self._acordar.clear()
            try:
                entradas = await pastas()
            except Exception:
                logger.exception("Catálogo de conversas: falha ao enumerar agentes")
                entradas = []
            await self._reconciliar_varios(entradas)
            try:
                await asyncio.wait_for(self._acordar.wait(), timeout=_RECONCILIACAO_S)
            except TimeoutError:
                pass

    def _inventario(self, slug: str, pasta: Path):
        metas = self.db._conversa_meta_do_agente(slug)
        self._herdar_do_checkpoint(slug, pasta, metas)
        agora = time.time()
        arquivos = [
            (sid, caminho, st)
            for sid, caminho, st in conversas._arquivos(pasta)
            if agora - st.st_mtime <= conversas.JANELA_SEGUNDOS or metas.get(sid, {}).get("estrela")
        ]
        arquivos.sort(key=lambda item: (item[2].st_mtime_ns, item[0]), reverse=True)
        with self.db._connect() as conn, conn:
            rows = {
                r["session_id"]: r
                for r in conn.execute(
                    """SELECT session_id, device, inode, tamanho, mtime_ns, ctime_ns, pronto
                    FROM conversa_catalogo WHERE slug=? AND pasta=?""",
                    (slug, str(pasta)),
                )
            }
            conn.execute(
                """DELETE FROM conversa_catalogo WHERE slug=? AND
                (pasta<>? OR session_id NOT IN (SELECT value FROM json_each(?)))""",
                (slug, str(pasta), json.dumps([sid for sid, _, _ in arquivos])),
            )
            pendentes = [
                (sid, caminho)
                for sid, caminho, st in arquivos
                if sid not in rows
                or not rows[sid]["pronto"]
                or _identidade(st) != _identidade_row(rows[sid])
            ]
            # Em repouso, nem o inventário periódico carrega resumos/arquivos.
            checkpoints = {
                row["session_id"]: row
                for row in conn.execute(
                    """SELECT * FROM conversa_catalogo WHERE slug=? AND pasta=?
                    AND session_id IN (SELECT value FROM json_each(?))""",
                    (slug, str(pasta), json.dumps([sid for sid, _ in pendentes if sid in rows])),
                )
            }
        return [(sid, caminho, checkpoints.get(sid)) for sid, caminho in pendentes]

    def _herdar_do_checkpoint(self, slug, pasta, metas) -> None:
        """A conversa segue depois do Checkpoint: nome do Rica, ⭐ e concluída seguem junto.

        Uma vez só (`herdou`): tirar a ⭐ depois vale.
        """
        novas = [
            sid for sid, _, _ in conversas._arquivos(pasta)
            if checkpoints.quantos(sid) and not metas.get(sid, {}).get("herdou")
        ]
        for sid in sorted(novas, key=checkpoints.quantos):
            de = next(iter(conversas.partes_de_antes(pasta, sid)), None)
            antes = metas.get(de, {})
            if any(antes.get(campo) for campo in ("renomeada", "estrela", "concluida")):
                self.db._herdar_conversa_meta(slug, de, sid)
                metas.update(self.db._conversa_meta_do_agente(slug))

    @staticmethod
    def _somar_partes(conn, slug, pasta, sid, resumo) -> None:
        """Turnos e começo da conversa inteira, como na lista."""
        antes = conn.execute(
            """SELECT SUM(json_extract(resumo, '$.turnos')) AS turnos,
                MIN(json_extract(resumo, '$.iniciada_em')) AS iniciada_em
            FROM conversa_catalogo WHERE slug=? AND pasta=? AND pronto=1
            AND session_id IN (SELECT value FROM json_each(?))""",
            (slug, str(pasta), json.dumps(conversas.partes_de_antes(pasta, sid))),
        ).fetchone()
        resumo.turnos += antes["turnos"] or 0
        resumo.iniciada_em = min(
            (i for i in (resumo.iniciada_em, antes["iniciada_em"]) if i is not None), default=None
        )

    async def reconciliar(self, slug: str, pasta: Path) -> None:
        await self._reconciliar_varios([(slug, pasta)])

    async def _reconciliar_varios(self, entradas) -> None:
        trabalhos = {}
        geracoes = {}
        falhas = {}
        for slug, pasta in entradas:
            if self._parar:
                return
            chave = (slug, pasta)
            geracoes[chave] = self._mudancas.get((slug, str(pasta)), 0)
            try:
                pendentes = await asyncio.to_thread(self._inventario, slug, pasta)
            except Exception:
                self._prontos.discard((slug, str(pasta)))
                self._erros[(slug, str(pasta))] = 1
                logger.exception("Catálogo de conversas: falha no inventário de %s", slug)
                continue
            if pendentes:
                self._prontos.discard((slug, str(pasta)))
            trabalhos[chave] = deque(pendentes)
            falhas[chave] = 0
        # Um lote por agente e por rodada, com checkpoints persistentes.
        while trabalhos and not self._parar:
            for chave, fila in list(trabalhos.items()):
                if self._parar:
                    return
                slug, pasta = chave
                estado = (slug, str(pasta))
                if not fila:
                    self._erros[estado] = falhas[chave]
                    if not falhas[chave] and self._mudancas.get(estado, 0) == geracoes[chave]:
                        self._prontos.add(estado)
                    del trabalhos[chave]
                    continue
                sid, caminho, row = fila.popleft()
                try:
                    row = await asyncio.to_thread(self._lote, slug, pasta, sid, caminho, row)
                except Exception as exc:
                    # Cada arquivo falha no máximo uma vez por reconciliação.
                    # O restante da fila continua, inclusive os lotes parciais.
                    falhas[chave] += 1
                    self._erros[estado] = falhas[chave]
                    logger.warning("Catálogo: falha ao indexar %s/%s (%s)", slug, sid, exc)
                    try:
                        await asyncio.to_thread(self._marcar_incompleto, slug, pasta, sid)
                    except Exception:
                        logger.exception("Catálogo: falha ao marcar %s/%s incompleto", slug, sid)
                    continue
                if not row["pronto"]:
                    fila.append((sid, caminho, row))

    def _marcar_incompleto(self, slug, pasta, sid):
        # Preserva resumo e offset para o próximo retry, mas não publica uma
        # ficha antiga de um arquivo cuja atualização falhou.
        with self.db._connect() as conn, conn:
            conn.execute(
                "UPDATE conversa_catalogo SET pronto=0 WHERE slug=? AND pasta=? AND session_id=?",
                (slug, str(pasta), sid),
            )

    def _lote(self, slug, pasta, sid, caminho, row):
        with caminho.open("rb") as arquivo:
            st = os.fstat(arquivo.fileno())
            achada = conversas.localizar(pasta, sid)
            if achada is None or (achada[1].st_dev, achada[1].st_ino) != (st.st_dev, st.st_ino):
                raise FileNotFoundError(caminho)
            marca = marca_arquivo(arquivo, st.st_size)
            resumo, offset = conversas._Resumo(), 0
            if row is not None and (st.st_dev, st.st_ino) == (row["device"], row["inode"]):
                igual = _identidade(st) == _identidade_row(row)
                cresceu = (
                    st.st_size > row["tamanho"]
                    and marca_arquivo(arquivo, row["tamanho"]) == row["marca"]
                )
                if igual or cresceu:
                    resumo, offset = _resumo(row), row["lido_ate"]
            inicio = offset
            pronto = True
            for linha, offset in conversas._iterar_linhas_completas(arquivo, inicio, st.st_size):
                conversas._absorver(resumo, linha)
                if offset - inicio >= _LOTE_BYTES and offset < st.st_size:
                    pronto = False
                    break
            if marca_arquivo(arquivo, st.st_size) != marca:
                raise OSError("JSONL mudou durante a indexação")
            final = os.fstat(arquivo.fileno())
            atual = conversas.localizar(pasta, sid)
            if atual is None or (atual[1].st_dev, atual[1].st_ino) != (st.st_dev, st.st_ino):
                raise FileNotFoundError(caminho)
            if final.st_size < st.st_size or (
                final.st_size == st.st_size and _identidade(final) != _identidade(st)
            ):
                raise OSError("JSONL mudou durante a indexação")
        dados = dict(
            slug=slug,
            session_id=sid,
            pasta=str(pasta),
            device=st.st_dev,
            inode=st.st_ino,
            mtime_ns=st.st_mtime_ns,
            ctime_ns=st.st_ctime_ns,
            atualizada_em=st.st_mtime_ns // 1_000_000,
            tamanho=st.st_size,
            lido_ate=offset,
            marca=marca,
            resumo=_serializar(resumo),
            pronto=int(pronto),
        )
        with self.db._connect() as conn, conn:
            conn.execute(
                """INSERT INTO conversa_catalogo (slug,session_id,pasta,device,inode,mtime_ns,ctime_ns,
                atualizada_em,tamanho,lido_ate,marca,resumo,pronto) VALUES (
                :slug,:session_id,:pasta,:device,:inode,:mtime_ns,:ctime_ns,:atualizada_em,
                :tamanho,:lido_ate,:marca,:resumo,:pronto)
                ON CONFLICT(slug,session_id) DO UPDATE SET pasta=excluded.pasta,
                device=excluded.device,inode=excluded.inode,mtime_ns=excluded.mtime_ns,
                ctime_ns=excluded.ctime_ns,atualizada_em=excluded.atualizada_em,
                tamanho=excluded.tamanho,lido_ate=excluded.lido_ate,marca=excluded.marca,
                resumo=excluded.resumo,pronto=excluded.pronto""",
                dados,
            )
        return dados

    def indexando(self, slug, pasta):
        return (slug, str(pasta)) not in self._prontos

    def erros_indexacao(self, slug, pasta) -> int:
        return self._erros.get((slug, str(pasta)), 0)

    def ficha(self, slug, pasta, session_id, meta, nomes, caminho, st):
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conversa_catalogo WHERE slug=? AND pasta=? AND session_id=?",
                (slug, str(pasta), session_id),
            ).fetchone()
        if (
            row is None
            and not meta.get("estrela")
            and time.time() - st.st_mtime > conversas.JANELA_SEGUNDOS
        ):
            return dict(
                conversas.ficha(caminho, st, session_id, meta=meta, nomes=nomes), indexando=False
            )
        valido = (
            row is not None
            and (st.st_dev, st.st_ino) == (row["device"], row["inode"])
            and (st.st_size > row["tamanho"] or _identidade(st) == _identidade_row(row))
        )
        resumo = _resumo(row) if valido else conversas._Resumo()
        with self.db._connect() as conn:
            self._somar_partes(conn, slug, pasta, session_id, resumo)
        pronto = valido and row["pronto"] and _identidade(st) == _identidade_row(row)
        titulo, origem = conversas._titulo(session_id, resumo, meta, nomes)
        return dict(
            titulo=titulo,
            titulo_origem=origem,
            turnos=resumo.turnos,
            iniciada_em=resumo.iniciada_em,
            indexando=not pronto,
        )

    def pagina(
        self,
        slug,
        pasta,
        *,
        nomes,
        metas,
        atual,
        anterior,
        agora,
        filtro,
        q,
        curtas,
        limite,
        cursor,
        cwd_padrao,
        prazo_pendencia=None,
    ):
        if prazo_pendencia is None:
            prazo_pendencia = time.monotonic() + briefing_retorno.ORCAMENTO_PENDENCIA_S
        contexto = ["lista", slug, str(pasta), filtro, conversas._normalizar(q or ""), curtas]
        estado = decodificar(cursor, contexto) if cursor is not None else None
        with self.db._connect() as conn:
            conn.execute("BEGIN")  # filtro e query keyset veem o mesmo snapshot WAL
            rows = conn.execute(
                """SELECT session_id, device, inode, tamanho, mtime_ns, ctime_ns, atualizada_em,
                    json_extract(resumo, '$.custom') AS custom,
                    json_extract(resumo, '$.ai') AS ai,
                    json_extract(resumo, '$.prompt') AS prompt,
                    json_extract(resumo, '$.primeira') AS primeira,
                    json_extract(resumo, '$.iniciada_em') AS iniciada_em,
                    json_extract(resumo, '$.turnos') AS turnos
                FROM conversa_catalogo
                WHERE slug=? AND pasta=? AND pronto=1 ORDER BY atualizada_em DESC, session_id DESC""",
                (slug, str(pasta)),
            ).fetchall()
            por_sid = {row["session_id"]: row for row in rows}
            partes = {
                sid: checkpoints.partes_de_antes(
                    sid, lambda s, quando: s in por_sid and conversas.parou_no_checkpoint(pasta, s, quando)
                )
                for sid in por_sid
            }
            # Retomada agora, a parte antiga é a conversa em uso: aparece mesmo tendo seguido em outra.
            continuadas = {antiga for antigas in partes.values() for antiga in antigas} - {atual}
            itens = []
            for row in rows:
                sid = row["session_id"]
                if sid in continuadas:
                    continue
                meta = metas.get(sid, {})
                if (
                    not meta.get("estrela")
                    and agora - row["mtime_ns"] / 1e9 > conversas.JANELA_SEGUNDOS
                ):
                    continue
                resumo = conversas._Resumo(
                    custom=row["custom"],
                    ai=row["ai"],
                    prompt=row["prompt"],
                    primeira=row["primeira"],
                    iniciada_em=min(
                        (i for s in (sid, *partes[sid]) if (i := por_sid[s]["iniciada_em"]) is not None),
                        default=None,
                    ),
                    turnos=sum(por_sid[s]["turnos"] for s in (sid, *partes[sid])),
                )
                titulo, origem = conversas._titulo(sid, resumo, meta, nomes)
                itens.append(
                    dict(
                        id=sid,
                        titulo=titulo,
                        titulo_origem=origem,
                        nota=meta.get("nota") or None,
                        atualizada_em=row["atualizada_em"],
                        iniciada_em=resumo.iniciada_em,
                        turnos=resumo.turnos,
                        bytes=row["tamanho"],
                        estrela=bool(meta.get("estrela")),
                        concluida=bool(meta.get("concluida")),
                        atual=sid == atual,
                        guardada=sid == anterior or conversas._guardada(meta),
                        bloqueada=False,
                        bloqueada_por=None,
                        _identidade=_identidade_row(row),
                        pendencia=None,
                    )
                )
            if filtro == "pendencia":
                # O filtro depende do estado do git, então é uma leitura separada
                # sobre os candidatos do catálogo, antes da paginação.
                candidatos, _ = conversas.filtrar(itens, filtro="todas", q=q, curtas=True)
                resumos = self._resumos_para(conn, slug, pasta, candidatos)
                self._enriquecer_pendencias(candidatos, resumos, cwd_padrao, agora, prazo_pendencia)
                if any(item["pendencia"] is None for item in candidatos):
                    raise briefing_retorno.PendenciasIndisponiveis(
                        "Não foi possível verificar todas as pendências no Git; tente novamente"
                    )
            visiveis, escondidas = conversas.filtrar(itens, filtro=filtro, q=q, curtas=curtas)
            chaves = [(c["atualizada_em"], c["id"]) for c in visiveis]
            if estado:
                fronteira = tuple(estado["chave"])
                restantes = [chave for chave in chaves if chave < fronteira]
                if estado["revisao"] != _revisao(restantes):
                    raise CursorDesatualizado("A lista mudou; reinicie a paginação")
            args = [slug, str(pasta), json.dumps([c["id"] for c in visiveis])]
            condicao = ""
            if estado:
                condicao = "AND (atualizada_em, session_id) < (?, ?)"
                args.extend(estado["chave"])
            args.append(limite + 1)
            ids = [
                r[0]
                for r in conn.execute(
                    f"""SELECT session_id FROM conversa_catalogo
                WHERE slug=? AND pasta=? AND session_id IN (SELECT value FROM json_each(?)) {condicao}
                ORDER BY atualizada_em DESC, session_id DESC LIMIT ?""",
                    args,
                )
            ]
            por_id = {c["id"]: c for c in visiveis}
            pagina = [por_id[sid] for sid in ids[:limite]]
            sem_pendencia = [item for item in pagina if item["pendencia"] is None]
            resumos_pagina = self._resumos_para(conn, slug, pasta, sem_pendencia)
        proximo = None
        if len(ids) > limite:
            ultimo = pagina[-1]
            fronteira = (ultimo["atualizada_em"], ultimo["id"])
            restantes = [chave for chave in chaves if chave < fronteira]
            proximo = codificar(contexto, dict(revisao=_revisao(restantes), chave=fronteira))
        self._enriquecer_pendencias(
            sem_pendencia, resumos_pagina, cwd_padrao, agora, prazo_pendencia
        )
        return pagina, escondidas, proximo

    @staticmethod
    def _resumos_para(conn, slug, pasta, itens):
        if not itens:
            return {}
        return {
            row["session_id"]: (_resumo(row), row["mtime_ns"] / 1e9)
            for row in conn.execute(
                """SELECT session_id, resumo, mtime_ns FROM conversa_catalogo
                WHERE slug=? AND pasta=? AND session_id IN (SELECT value FROM json_each(?))""",
                (slug, str(pasta), json.dumps([item["id"] for item in itens])),
            )
        }

    @staticmethod
    def _enriquecer_pendencias(itens, resumos, cwd_padrao, agora, prazo):
        for item in itens:
            resumo, ate = resumos[item["id"]]
            item["pendencia"] = briefing_retorno.pendencia(
                conversas._absolutos(resumo, cwd_padrao), ate=ate, agora=agora, prazo=prazo
            )

    def item_atual(
        self, slug, pasta, session_id, *, meta, nomes, cwd_padrao, agora, st, prazo_pendencia=None
    ):
        """Ficha rápida da atual, mesmo fora da janela ou ainda sem JSONL pronto."""
        with self.db._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conversa_catalogo WHERE slug=? AND pasta=? AND session_id=?",
                (slug, str(pasta), session_id),
            ).fetchone()
        valido = (
            st is not None
            and row is not None
            and (st.st_dev, st.st_ino) == (row["device"], row["inode"])
            and (st.st_size > row["tamanho"] or _identidade(st) == _identidade_row(row))
        )
        resumo = _resumo(row) if valido else conversas._Resumo()
        with self.db._connect() as conn:
            self._somar_partes(conn, slug, pasta, session_id, resumo)
        titulo, origem = conversas._titulo(session_id, resumo, meta, nomes)
        pendencia = None
        if valido and row["pronto"]:
            if prazo_pendencia is None:
                prazo_pendencia = time.monotonic() + briefing_retorno.ORCAMENTO_PENDENCIA_S
            pendencia = briefing_retorno.pendencia(
                conversas._absolutos(resumo, cwd_padrao),
                ate=st.st_mtime,
                agora=agora,
                prazo=prazo_pendencia,
            )
        return dict(
            id=session_id,
            titulo=titulo,
            titulo_origem=origem,
            nota=meta.get("nota") or None,
            atualizada_em=st.st_mtime_ns // 1_000_000 if st is not None else 0,
            iniciada_em=resumo.iniciada_em,
            turnos=resumo.turnos,
            bytes=st.st_size if st is not None else 0,
            estrela=bool(meta.get("estrela")),
            concluida=bool(meta.get("concluida")),
            atual=True,
            bloqueada=False,
            bloqueada_por=None,
            pendencia=pendencia,
        )
