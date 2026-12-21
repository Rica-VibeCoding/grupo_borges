"""Paginação reversa do JSONL com fronteiras de linhas e turnos completos."""

from __future__ import annotations

import copy
import hashlib
import os
import threading
import time
from collections import OrderedDict

from services import conversas
from services.conversas_cursor import CursorDesatualizado, CursorInvalido, codificar, marca_arquivo

# A busca pela fala que antecede uma resposta pode atravessar várias janelas.
# Guardamos esse estado no servidor (inclusive um bloco de texto já limpo),
# para que o cursor permaneça curto e nada interno seja enviado ao cliente.
_TTL = 1800
_MAX_CURSORES = 512
_cursores: OrderedDict = OrderedDict()
_trava = threading.Lock()


def _guardar(contexto, estado):
    token = hashlib.sha256(codificar(list(contexto), estado).encode()).hexdigest()
    with _trava:
        _cursores[token] = (time.monotonic() + _TTL, contexto, copy.deepcopy(estado))
        _cursores.move_to_end(token)
        while len(_cursores) > _MAX_CURSORES:
            _cursores.popitem(last=False)
    return token


def _recuperar(contexto, token):
    with _trava:
        registro = _cursores.get(token)
        if registro is None or registro[0] < time.monotonic() or registro[1] != contexto:
            raise CursorInvalido("Cursor de leitura inválido ou expirado; reinicie a leitura")
        _cursores.move_to_end(token)
        return copy.deepcopy(registro[2])


class _Janela:
    def __init__(self, arquivo):
        self.arquivo = arquivo
        self.lidos = 0
        self.inicio = 0
        self.bloco = b""

    def _ler(self, inicio, tamanho):
        self.arquivo.seek(inicio)
        dados = self.arquivo.read(tamanho)
        self.lidos += len(dados)
        return dados

    def linha(self, fim, scan):
        """(início da linha, bytes, scan). None indica janela esgotada.

        `fim` é exclusivo e inclui o LF. `scan` exclui esse LF e anda
        para trás mesmo quando um único registro ocupa várias janelas.
        """
        while scan > 0:
            if not self.inicio < scan <= self.inicio + len(self.bloco):
                restante = conversas.LEITURA_MAX_BYTES - self.lidos
                if restante <= 0:
                    return None, None, scan
                tamanho = min(conversas._BLOCO_DO_FIM, scan, restante)
                self.inicio = scan - tamanho
                self.bloco = self._ler(self.inicio, tamanho)
            quebra = self.bloco.rfind(b"\n", 0, scan - self.inicio)
            if quebra >= 0:
                inicio = self.inicio + quebra + 1
                break
            scan = self.inicio
        else:
            inicio = 0
        tamanho = max(0, fim - 1 - inicio)
        if self.inicio <= inicio and inicio + tamanho <= self.inicio + len(self.bloco):
            linha = self.bloco[inicio - self.inicio : inicio - self.inicio + tamanho]
        else:
            # Uma linha maior que a janela só é materializada depois de localizar
            # seu começo. Nunca interpretamos um fragmento como uma mensagem.
            if tamanho > conversas.LEITURA_MAX_BYTES:
                prefixo = self._ler(inicio, min(tamanho, conversas._BLOCO_DO_FIM))
                if conversas._MARCA_USER.search(prefixo) and conversas._MARCA_TOOL_RESULT.search(
                    prefixo
                ):
                    return inicio, b"", None
            linha = self._ler(inicio, tamanho)
        return inicio, linha, None


def _identidade(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def _validar(arquivo, estado, caminho):
    st = os.fstat(arquivo.fileno())
    original = estado["arquivo"]
    atual = _identidade(st)
    if (
        atual[:2] != original[:2]
        or atual[2] < original[2]
        or (atual[2] == original[2] and atual != original)
        or marca_arquivo(arquivo, original[2]) != estado["marca"]
    ):
        raise CursorDesatualizado("O JSONL foi alterado ou truncado; reinicie a leitura")
    try:
        nome = caminho.lstat()
    except OSError as exc:
        raise CursorDesatualizado("O JSONL foi removido; reinicie a leitura") from exc
    if caminho.is_symlink() or _identidade(nome)[:2] != atual[:2]:
        raise CursorDesatualizado("O JSONL foi substituído; reinicie a leitura")


def ler_pagina(caminho, st, limite, *, slug, session_id, cursor):
    contexto = (slug, session_id, str(caminho))
    estado = _recuperar(contexto, cursor) if cursor is not None else None
    mensagens = []  # da mais recente para a mais antiga
    try:
        with conversas._abrir_binario(caminho) as arquivo:
            if estado is None:
                real = os.fstat(arquivo.fileno())
                if _identidade(real)[:2] != _identidade(st)[:2]:
                    raise CursorDesatualizado("O JSONL foi substituído; reinicie a leitura")
                fim = real.st_size
                arquivo.seek(max(0, fim - 1))
                parcial = fim > 0 and arquivo.read(1) != b"\n"
                estado = dict(
                    arquivo=_identidade(real),
                    marca=marca_arquivo(arquivo, fim),
                    pos=fim,
                    busca=fim,
                    scan=None,
                    seguro=None,
                    grupo=None,
                    parcial=parcial,
                )
            _validar(arquivo, estado, caminho)
            janela = _Janela(arquivo)
            while len(mensagens) < limite and janela.lidos < conversas.LEITURA_MAX_BYTES:
                pos = estado["pos"]
                if estado["seguro"] is not None and pos <= estado["seguro"]:
                    if estado["grupo"] is not None:
                        mensagens.append(estado["grupo"][0])
                        estado["grupo"] = None
                    estado.update(seguro=None, busca=pos, scan=None)
                    continue
                if not pos:
                    break
                procurando = estado["seguro"] is None
                fim = estado["busca"] if procurando else pos
                if fim == 0:
                    estado.update(seguro=0, scan=None)
                    continue
                scan = estado["scan"]
                if scan is None:
                    scan = fim if estado["parcial"] else fim - 1
                inicio, linha, scan = janela.linha(fim, scan)
                estado["scan"] = scan
                if inicio is None:
                    break
                if estado["parcial"]:
                    # Ignore a linha que ainda estava sendo gravada no snapshot.
                    estado.update(pos=inicio, busca=inicio, parcial=False)
                    continue
                achada = conversas._mensagem(linha)
                if procurando:
                    if achada and achada[0]["papel"] == "rica":
                        if conversas.eh_pedido_do_cockpit(achada[0]["texto"]):
                            estado.update(pos=inicio, busca=inicio)
                        else:
                            estado["seguro"] = inicio
                    else:
                        estado["busca"] = inicio
                    continue
                if achada is None:
                    estado["pos"] = inicio
                    continue
                mensagem, resposta = achada
                # Byte inicial do registro no mesmo arquivo. Duas falas iguais
                # continuam distintas; um append não muda a identidade anterior.
                mensagem["id"] = hashlib.sha256(
                    f"{session_id}:{estado['arquivo'][0]}:{estado['arquivo'][1]}:{inicio}".encode()
                ).hexdigest()
                grupo = estado["grupo"]
                if grupo is not None:
                    if resposta is not None and grupo[1] == resposta:
                        grupo[0]["texto"] = conversas._cortar(
                            mensagem["texto"] + "\n\n" + grupo[0]["texto"]
                        )
                        # A identidade da resposta agrupada vem do primeiro bloco.
                        grupo[0]["id"] = mensagem["id"]
                        estado["pos"] = inicio
                        continue
                    mensagens.append(grupo[0])
                    estado["grupo"] = None
                    if len(mensagens) == limite:
                        # A linha que encerrou o grupo ainda pertence à próxima página.
                        break
                mensagem["texto"] = conversas._cortar(mensagem["texto"])
                if resposta is not None:
                    estado["grupo"] = [mensagem, resposta]
                else:
                    mensagens.append(mensagem)
                estado["pos"] = inicio
            _validar(arquivo, estado, caminho)
    except OSError as exc:
        raise CursorDesatualizado("O JSONL não está disponível; reinicie a leitura") from exc
    proximo = _guardar(contexto, estado) if estado["pos"] > 0 or estado["grupo"] else None
    return list(reversed(mensagens)), proximo
