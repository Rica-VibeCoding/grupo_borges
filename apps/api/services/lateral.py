"""Caixa local compartilhada com o mod pergunta-lateral do Claude Code."""
from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

ESPERA_POST_S = 20
PRAZO_RESPOSTA_S = 90
_VALIDADE_VIVO_S = 30
_RETENCAO_S = 600
_RETENCAO_RESULTADO_S = 60
log = logging.getLogger(__name__)


@contextmanager
def _travar(caixa: Path) -> Iterator[None]:
    # A trava cobre a publicação e o consumo, nunca a espera pelo mod.
    fd = os.open(caixa / ".api.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as arquivo:
        fcntl.flock(arquivo, fcntl.LOCK_EX)
        yield


def _mtime(arquivo: Path) -> float | None:
    try:
        info = arquivo.lstat()
    except FileNotFoundError:
        return None
    return info.st_mtime if stat.S_ISREG(info.st_mode) else None


def _gravar_json(arquivo: Path, dados: dict[str, str | bool]) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=arquivo.parent, suffix=".tmp", delete=False
    ) as temporario:
        caminho = Path(temporario.name)
        try:
            json.dump(dados, temporario, ensure_ascii=False)
            temporario.flush()
            caminho.replace(arquivo)
        finally:
            caminho.unlink(missing_ok=True)


def iniciar(caixa: Path, sid: str, id: UUID, pergunta: str, imagem: str | None = None) -> str | None:
    if not caixa.is_dir():
        return "mod_ausente"
    with _travar(caixa):
        arquivo = caixa / f"{sid}.{id}.pergunta"
        final = arquivo.with_suffix(".resultado")
        entregue = _mtime(final)
        agora = time.time()
        if entregue is not None:
            if agora - entregue < _RETENCAO_RESULTADO_S:
                return None
            arquivo.unlink(missing_ok=True)
            arquivo.with_suffix(".resposta").unlink(missing_ok=True)
            final.unlink(missing_ok=True)
        vivo = _mtime(caixa / f"{sid}.vivo")
        if vivo is None or agora - vivo >= _VALIDADE_VIVO_S:
            return "mod_ausente"

        if arquivo.exists() or arquivo.with_suffix(".resposta").exists():
            return "lateral_em_curso"
        for pendente in caixa.glob(f"{sid}.*.pergunta"):
            enviada = _mtime(pendente)
            if (enviada is not None and agora - enviada < PRAZO_RESPOSTA_S
                    and _mtime(pendente.with_suffix(".resposta")) is None):
                return "lateral_em_curso"
        dados = {"pergunta": pergunta}
        if imagem is not None:
            dados["imagem"] = imagem
        _gravar_json(arquivo, dados)
    return None


def ler_historico(caixa: Path, sid: str) -> list[dict[str, str | bool]]:
    arquivo = caixa / f"{sid}.historico.json"
    if _mtime(arquivo) is None:
        return []
    try:
        return json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []


def consultar(caixa: Path, sid: str, id: UUID) -> dict[str, str | bool] | None:
    if not caixa.is_dir():
        return None
    with _travar(caixa):
        pergunta = caixa / f"{sid}.{id}.pergunta"
        final = pergunta.with_suffix(".resultado")
        entregue = _mtime(final)
        if entregue is not None:
            if time.time() - entregue >= _RETENCAO_RESULTADO_S:
                return None
            try:
                return json.loads(final.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return None

        enviada = _mtime(pergunta)
        if enviada is None:
            return None

        resposta = pergunta.with_suffix(".resposta")
        respondida = _mtime(resposta)
        if respondida is not None and respondida - enviada <= PRAZO_RESPOSTA_S:
            try:
                dados = json.loads(resposta.read_text(encoding="utf-8"))
                if (
                    not isinstance(dados, dict)
                    or not isinstance(dados.get("ok"), bool)
                    or not isinstance(dados.get("texto"), str)
                ):
                    raise ValueError("resposta inválida")
                resultado = {"estado": "respondida", "ok": dados["ok"], "texto": dados["texto"]}
                if isinstance(dados.get("quando"), str):
                    resultado["quando"] = dados["quando"]
            except FileNotFoundError:
                return None
            except ValueError:
                resultado = {"estado": "falhou", "texto": "O mod enviou uma resposta inválida."}
        elif time.time() - enviada >= PRAZO_RESPOSTA_S:
            resultado = {"estado": "falhou", "texto": "A resposta lateral não chegou em 90 segundos."}
        else:
            return {"estado": "pensando"}

        _gravar_json(final, resultado)
        pergunta.unlink(missing_ok=True)
        resposta.unlink(missing_ok=True)
        return resultado


def faxinar(caixa: Path) -> None:
    if not caixa.is_dir():
        return
    with _travar(caixa):
        agora = time.time()
        for arquivo in caixa.iterdir():
            if arquivo.suffix == ".resultado":
                entregue = _mtime(arquivo)
                if entregue is not None and agora - entregue >= _RETENCAO_RESULTADO_S:
                    # Completa a limpeza se o processo caiu depois de gravar o resultado.
                    arquivo.with_suffix(".pergunta").unlink(missing_ok=True)
                    arquivo.with_suffix(".resposta").unlink(missing_ok=True)
                    arquivo.unlink(missing_ok=True)
            elif arquivo.name == "fotos" and not arquivo.is_symlink() and arquivo.is_dir():
                for foto in arquivo.glob("*.jpg"):
                    mtime = _mtime(foto)
                    if mtime is not None and agora - mtime > _RETENCAO_S:
                        foto.unlink(missing_ok=True)
            elif arquivo.suffix in {".pergunta", ".resposta", ".vivo", ".tmp"}:
                mtime = _mtime(arquivo)
                if mtime is not None and agora - mtime > _RETENCAO_S:
                    arquivo.unlink(missing_ok=True)


async def faxinar_periodicamente(caixa: Path) -> None:
    while True:
        try:
            await asyncio.to_thread(faxinar, caixa)
        except OSError:
            log.exception("Não foi possível limpar a caixa da pergunta lateral")
        await asyncio.sleep(60)
