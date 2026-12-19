#!/usr/bin/env python3
"""Reconecta o Telegram quando há entregas pendentes mesmo com o poller vivo."""
import json
from pathlib import Path
import sys
import time
import urllib.request

import agentes as ag


def consultar(token):
    url = f"https://api.telegram.org/bot{token}/getWebhookInfo"
    with urllib.request.urlopen(url, timeout=10) as resposta:
        return json.load(resposta)["result"]["pending_update_count"]


def cuidar(a, consulta=consultar):
    token = ag.ler_env_arquivo(Path(a["state_dir"]) / ".env").get("TELEGRAM_BOT_TOKEN")
    if not token:
        return
    pendentes = consulta(token)
    marca = ag.ESTADO / (a["id"] + ".tg-parado")
    if pendentes == 0:
        marca.unlink(missing_ok=True)
        return
    agora = time.time()
    if not marca.exists():
        ag.ESTADO.mkdir(parents=True, exist_ok=True, mode=0o700)
        marca.write_text(str(agora))
        return
    if agora - float(marca.read_text()) < 60:
        return

    pane = ag.pane_vigia(a, silencioso=True)
    if not pane:
        return
    pendentes = consulta(token)
    if pendentes == 0:
        marca.unlink(missing_ok=True)
        return
    if not ag.vigiar_telegram(a, *pane, forcar=True):
        return
    time.sleep(20)
    resultado = "continua parado"
    if consulta(token) == 0:
        marca.unlink(missing_ok=True)
        resultado = "reconectado"
    ag.reconnect_log(a, f"telegram parado pendentes={pendentes} → {resultado}")


def main():
    for a in ag.AGENTES.values():
        try:
            if a.get("state_dir") and ag.do_cockpit(a) is True:
                cuidar(a)
        except Exception as exc:
            # Exceções do urllib podem incluir a URL com o token.
            print(f"{a['id']}: {type(exc).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
