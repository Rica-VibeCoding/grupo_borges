"""Reconhece só o formulário ativo, nunca um /login no histórico."""
import re

# As duas telas do /login: o link do OAuth e o menu "Select login method" (21/12).
LOGIN = re.compile(
    r"^\s*Login\s+(?:"
    r"Browser didn't open\? Use the URL below to sign in.*?"
    r"https://claude\.ai/oauth/authorize\?[^❯]*?Paste code here if prompted\s*>"
    r"|(?:Your login expired\. Sign in again to continue\.\s+)?Select login method:[^─]*?"
    r")\s*esc to cancel\s*\Z", re.M | re.S
)


def login(tela):
    return bool(LOGIN.search(tela))
