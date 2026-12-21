"""Cursores opacos, autenticados e vinculados ao contexto da consulta."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets

_CHAVE = secrets.token_bytes(32)


class CursorInvalido(ValueError):
    pass


class CursorDesatualizado(ValueError):
    pass


def codificar(contexto: list, dados: dict) -> str:
    corpo = json.dumps([contexto, dados], separators=(",", ":"), ensure_ascii=False).encode()
    assinatura = hmac.digest(_CHAVE, corpo, "sha256")
    return base64.urlsafe_b64encode(assinatura + corpo).decode().rstrip("=")


def decodificar(cursor: str, contexto: list) -> dict:
    try:
        bruto = base64.b64decode(cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True)
        assinatura, corpo = bruto[:32], bruto[32:]
        if not hmac.compare_digest(assinatura, hmac.digest(_CHAVE, corpo, "sha256")):
            raise ValueError
        vinculo, dados = json.loads(corpo)
        if vinculo != contexto or not isinstance(dados, dict):
            raise ValueError
        return dados
    except (ValueError, TypeError, UnicodeError) as exc:
        raise CursorInvalido("Cursor inválido ou de outra consulta; reinicie a paginação") from exc


def marca_arquivo(arquivo, tamanho: int) -> str:
    """Amostras do prefixo que o cursor já observou, sem reler o histórico."""
    bloco = 4096
    arquivo.seek(0)
    inicio = arquivo.read(min(bloco, tamanho))
    arquivo.seek(max(0, tamanho // 2 - bloco // 2))
    meio = arquivo.read(min(bloco, tamanho))
    arquivo.seek(max(0, tamanho - bloco))
    fim = arquivo.read(min(bloco, tamanho))
    return hashlib.sha256(inicio + meio + fim).hexdigest()
