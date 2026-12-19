#!/usr/bin/env python3
"""Destrava a fila do Claude Code que parou depois de uma troca de conversa.

Bambu, 17/12: depois do Retomar, a mensagem do Telegram entrou na fila
(`queue-operation` enqueue no JSONL) e nunca virou turno, com o agente ocioso,
até o Rica desligar e ligar. Este vigia roda pelo timer `fila-presa.timer`:
acha a fila parada e manda Esc, que encerra um turno fantasma sem perder a
fila. Up/Enter ficaram de fora: com a fila vazia, o Up puxa o histórico e o
Enter reenviaria a mensagem velha. Cada caso vira um arquivo de prova em
`~/.local/state/cockpit-maquina/fila-presa/`, que o Daniel recolhe para achar
o destravar certo.
"""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import agentes as ag  # noqa: E402

PROVAS = ag.ESTADO / "fila-presa"
#: Sem nada escrito no JSONL há esse tempo, com enqueue sem dequeue no fim.
PARADA_S = 45


def fila_parada(caminho):
    """Enqueues sem dequeue no FIM do JSONL; o que vem antes de outra linha não conta.

    Uma troca deixa enqueue órfão no meio da conversa que saiu; quando ela volta,
    o /resume escreve depois dele, e assim ele deixa de estar no fim.
    """
    presos = []
    for linha in ag.linhas_reversas(caminho):
        try:
            d = json.loads(linha)
        except ValueError:
            continue
        if d.get("type") != "queue-operation":
            break
        if d.get("operation") != "enqueue":
            return []
        presos.append(d)
    return presos


def idade(ts):
    quando = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return (datetime.now(timezone.utc) - quando).total_seconds()


def tela(a):
    r = ag.tmux(a, "capture-pane", "-p", "-e", "-t", ag.alvo(a) + ":")
    return r.stdout if r.returncode == 0 else ""


def andou(caminho, tamanho):
    return caminho.stat().st_size != tamanho


def claude_ocioso(a):
    r = ag.tmux(a, "display-message", "-p", "-t", ag.alvo(a) + ":", "#{pane_pid}")
    if r.returncode or not r.stdout.strip().isdigit():
        return
    pane_pid = int(r.stdout.strip())
    pid, dados = ag.processo_claude(pane_pid)
    if pid is None or dados.get("status") != "idle":
        return
    return pane_pid, pid, dados.get("sessionId")


def cuidar(a):
    inicial = claude_ocioso(a)
    if not inicial:
        return
    sessao = inicial[2]
    caminho = ag.arquivo_sessao(sessao)
    if caminho is None or time.time() - caminho.stat().st_mtime < PARADA_S:
        return
    presos = fila_parada(caminho)
    if not presos or min(idade(p["timestamp"]) for p in presos) < PARADA_S:
        return
    # Um caso por fila parada: preso de vez, não repete o Esc a cada 30 s.
    marca = PROVAS / f".{sessao}-{presos[-1]['timestamp'].replace(':', '')}"
    if marca.exists():
        return
    if ag.prompt_texto(tela(a)) != "":
        return  # alguém digitando ou diálogo aberto: não mexer

    passos, tamanho = [], caminho.stat().st_size
    with ag.trava(a):
        if claude_ocioso(a) != inicial:
            return
        antes = tela(a)
        if ag.prompt_texto(antes) != "" or marca.exists():
            return
        if time.time() - caminho.stat().st_mtime < PARADA_S or fila_parada(caminho) != presos:
            return
        ag.tmux(a, "send-keys", "-t", ag.alvo(a) + ":", "Escape")
    passos.append("Escape")
    time.sleep(8)
    resultado = "destravou" if andou(caminho, tamanho) else "continua presa"

    PROVAS.mkdir(parents=True, exist_ok=True, mode=0o700)
    marca.touch()
    agora = datetime.now().strftime("%Y%m%dT%H%M%S")
    (PROVAS / f"{agora}-{a['id']}.json").write_text(json.dumps({
        "agente": a["id"],
        "sessao": sessao,
        "status_cc": "idle",
        "presos": presos,
        "passos": passos,
        "resultado": resultado,
        "tela_antes": antes[-4000:],
        "tela_depois": tela(a)[-4000:],
    }, ensure_ascii=False, indent=1))


def main():
    for a in ag.AGENTES.values():
        try:
            if ag.do_cockpit(a) is True:
                cuidar(a)
        except Exception as exc:  # um agente com problema não para os outros
            print(f"{a['id']}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    main()
