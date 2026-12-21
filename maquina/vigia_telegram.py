"""Pendências por bot e guarda do patch comum à máquina."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import urllib.request

PLUGIN = Path.home() / ".claude/plugins/cache/claude-plugins-official/telegram"
VERSAO = r"\d+\.\d+\.\d+"
COMANDOS = ("/reload-plugins", "/mcp reconnect all")


def consultar(token):
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getWebhookInfo", timeout=10) as r:
        return json.load(r)["result"]["pending_update_count"]


def parado(anterior, token, pendentes, agora):
    if not pendentes:
        return {}
    bot = hashlib.sha256(token.encode()).hexdigest()[:16]
    if anterior.get("bot") != bot:
        anterior = {}
    estado = dict(anterior, bot=bot, pendentes=pendentes)
    if pendentes < anterior.get("pendentes", 0) or "desde" not in estado:
        estado["desde"] = agora
    return estado


def server_ativo():
    try:
        args = subprocess.run(["ps", "-eo", "args"], capture_output=True, text=True, timeout=5).stdout
        versoes = re.findall(r"/claude-plugins-official/telegram/(" + VERSAO + ")", args)
    except (OSError, subprocess.SubprocessError):
        versoes = []
    if not versoes:
        versoes = [p.name for p in PLUGIN.glob("*") if re.fullmatch(VERSAO, p.name)]
    if versoes:
        return PLUGIN / max(versoes, key=lambda v: tuple(map(int, v.split(".")))) / "server.ts"


def patch_perdido(fonte):
    if fonte is None:
        return ["server.ts ausente ou ilegível"]
    return [motivo for marca, esperada, motivo in (
        ("attempt >= 20", True, "faltou a tolerância ao 409"),
        ("60000", True, "faltou o backoff de 60s"),
        ("POLLING_BUDGET", False, "voltou o teto de tentativas"),
    ) if (marca in fonte) != esperada]
