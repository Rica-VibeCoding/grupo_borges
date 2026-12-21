"""Amostragem do watchdog da VPS, independente do timer de 30 segundos."""
import hashlib
import re

CICLO = 300
SPINNER = re.compile(r"\d+s\s*·\s*↓|esc to interrupt")
TOKENS = re.compile(r"↓\s*([\d.]+)([km])?\s*tokens", re.I)
VOLATIL = re.compile(r"(\d+s\s*·\s*↓|esc to interrupt|\[[█░▰▱]+\]|/rc\s*$)")
MODAIS = ("How is Claude doing", "limit reached", "usage limit", "Do you want to proceed")


def modal(tela):
    return next((m for m in MODAIS if m.lower() in tela.lower()), None)


def travada(ant, tela, parado, agora):
    if not SPINNER.search(tela):
        return {}
    if ant and agora - ant["quando"] < CICLO:
        return ant
    linhas = [l for l in tela.splitlines() if not VOLATIL.search(l)]
    sig = hashlib.sha1("\n".join(linhas).encode()).hexdigest()[:16]
    tok = 0
    for valor, unidade in TOKENS.findall(tela):
        try:
            tok += float(valor) * (1000 if unidade.lower() == "k" else 1)
        except ValueError:
            continue
    pendurada = parado is not None and parado > 600
    if not pendurada and (sig != ant.get("sig") or tok > ant.get("tok", -1)):
        ant = {"strikes": -1}
    return dict(ant, quando=agora, sig=sig, tok=tok, strikes=ant.get("strikes", 0) + 1)


def ausente(estado, deliberado, agora):
    if deliberado or not estado.get("viva"):
        return {}
    return {"viva": True, "sumiu": estado.get("sumiu", agora)}
