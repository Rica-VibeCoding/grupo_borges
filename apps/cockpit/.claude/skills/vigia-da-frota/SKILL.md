---
name: vigia-da-frota
description: Vigia único das sessões da frota (maquina/vigia.py, vigia.timer a cada 30 s) na VPS, no Arsenal e no notebook. Usar quando um agente ficar mudo, com fila presa, preso na tela de login, com spinner sem progresso ou com o Telegram parado; quando chegar aviso urgente da rotina "vigia"; ou para mudar, publicar, desligar ou conferir o vigia.
---

# Vigia da frota

Uma ronda a cada 30 s, no máximo uma ação por agente, sob a trava do `agentes.py`.

| Sintoma | Quando age | O que faz |
|---|---|---|
| Tela de login (OAuth 401) | qualquer status | `Escape`; continuou, avisa |
| Fila presa (`enqueue` sem `dequeue`) | ocioso, 45 s parado | `Escape`; continuou ou há tela bloqueante, avisa |
| Telegram parado | ocioso, pendência há 60 s | `/reload-plugins` → `/mcp reconnect all` → avisa |
| Spinner sem progresso | conferido a cada 5 min | `Escape` duas vezes → `ressuscitar.sh` → avisa |
| Sessão sumida | 5 min fora, sem desligamento de propósito | `ressuscitar.sh` |
| Patch do poller perdido no plugin | toda ronda | avisa |

## Conferir

```bash
systemctl --user list-timers vigia.timer
journalctl --user -u vigia.service --since -10min
ls -t ~/.local/state/cockpit-maquina/vigia/ | head
```

Cada ação grava uma prova JSON ali: tela antes e depois, sintoma, passo e resultado.
O estado por agente fica em `~/.local/state/cockpit-maquina/<id>.vigia.json`.

## Mudar e publicar

1. Código e testes em `grupo_borges/maquina/`: `python3 -m unittest test_vigia`.
2. O que roda é a cópia em `~/.local/share/cockpit-maquina/`. Copiar `vigia*.py` e `agentes.py`
   juntos (o vigia usa funções dele) nas três máquinas. O timer pega na ronda seguinte.
3. Desligar: `systemctl --user disable --now vigia.timer`.

## Regras duras

- **Nunca `Enter`, `Up` ou texto fora do prompt vazio.** O modal de limite de uso tem opção que compra crédito. O único `Enter` é o dos dois comandos fixos do Telegram, com o prompt conferido antes.
- Não mexe em sessão que não nasceu pelo cockpit. Fila e Telegram, só com o Claude ocioso.
- Agente desligado pelo cockpit leva carimbo em `~/.claude/channels/.desligados-de-proposito.json` e não é religado.

## Diferença por máquina

- **VPS:** completo.
- **Arsenal:** não religa sessão, porque o `ressuscitar.sh` tem os caminhos da VPS cravados. Avisa, com chave em `~/.config/avisos-tropa/env`.
- **Notebook:** não religa nem avisa. Decisão do Rica (23/12/2026): é só reserva do Arsenal, não copiar a chave.
