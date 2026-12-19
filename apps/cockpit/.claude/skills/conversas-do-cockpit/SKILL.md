---
name: conversas-do-cockpit
description: Lista de conversas do agente no cockpit — Nova conversa, Retomar ("Continuar esta"), estacionar (título + nota), briefing de retorno, trava 🔒 "Em uso em outro lugar", estrela/concluída/excluir. Usar quando o Rica falar de puxar conversa antiga, botão de continuar sumido, troca de conversa lenta, agente que voltou na conversa errada, ou Telegram/MCP que caiu depois de trocar de conversa.
---

# conversas-do-cockpit

Desenho completo e histórico das fases: `docs/conversas/PLANO.md` (ler só quando for mexer no desenho).

## Mapa

- API: `apps/api/routers/conversas.py` — lista `GET /{slug}/conversas`, leitura `/{id}/leitura`, `POST /nova`, `POST /{id}/retomar`, `POST /estacionar` (o `scripts/estacionar.sh` chama), `GET /operacao` (fase da troca, a tela consulta a cada 2 s), `GET /{id}/briefing` (gancho SessionStart).
- `services/conversas.py` (lista, trava), `services/operacao_conversa.py` (fases e prazos), `services/troca_claude.py` (nota pelo Haiku, `/resume` na sessão, limpeza de tarefas em segundo plano).
- Sessão viva: `services/claude_runtime.py` lê o `~/.claude/sessions/<pid>.json` do processo no pane (formato interno do CC: pode mudar de versão).

## Como a troca funciona (desde 17/12/2026)

1. **Estacionar:** o Haiku (`claude -p --safe-mode`, sem ferramentas, sem sessão gravada, segredos mascarados, prazo 20 s) escreve título ≤6 palavras e nota ≤200 caracteres lendo o fim do JSONL — ~3 s. Só roda com a sessão confirmada pelo processo vivo; senão pede ao próprio agente (~30 s no Opus).
2. **Retomar:** para tarefas em segundo plano da conversa que sai (regra do Rica: morrem na troca) e manda `/resume <id>` na sessão viva — MCPs e bot do Telegram não reiniciam. Medido: 8 s no Fluyt Pós. Falha técnica do `/resume` ou tarefa que não dá pra parar com segurança → caminho antigo (derruba e sobe com `--resume <id>`).
3. Agente ocupado sem `forcar` → 409 `ocupado`, nunca derruba. Relaunch recusa 409 `operacao_em_curso` durante uma troca.

## Armadilhas

- **"Continuar esta" sumiu / "Em uso em outro lugar":** conversa escrita há menos de 120 s (`ESCRITA_RECENTE_SEGUNDOS`) que não é a atual fica 🔒. Religar o agente escreve no JSONL e trava a conversa por 2 min. Esperar e reabrir.
- **Telegram não volta depois de religar:** o CC guarda falha de plugin por 15 min entre processos e pula o plugin. `/mcp reconnect all` resolve (o Recarregar do painel de MCP já manda). No Arsenal a Nova conversa religa o processo, e o vigia de `maquina/agentes.py` manda `/mcp reconnect plugin:telegram:telegram` sozinho; o resultado fica em `~/.local/state/cockpit-maquina/reconnect.log`.
- **Mensagem chega e não vira turno depois da troca:** o CC às vezes deixa a fila parada (`enqueue` sem `dequeue` no fim do JSONL, agente ocioso; Bambu, 17/12). No Arsenal e no notebook, `maquina/fila_presa.py` (timer `fila-presa.timer`, 30 s) manda Esc, só com o agente ocioso, e grava a prova em `~/.local/state/cockpit-maquina/fila-presa/`; até 19/12 ele mirava `=sessao` em vez do pane e nunca agiu. A VPS recolhe só a do Arsenal, a cada 10 min (`daniel/scripts/fila-presa/recolher.sh`, timer de usuário `fila-presa-recolher.timer`) e avisa o Daniel. Up/Enter não entram: com a fila vazia, reenviariam a mensagem velha do histórico. Detalhe: `ze-shared/memory/shared_mensagem_no_meio_do_turno_nao_vira_turno.md`.
- **`NO_COLOR=1` no ambiente do agente** pode impedir o driver de ver a caixa vazia e empurrar o Retomar para o caminho de religar (os agentes do Arsenal tiram a variável).

## Testar e publicar

- `cd apps/api && .venv/bin/python -m pytest -q tests/test_conversas_*.py`
- Na tela: Canário no Arsenal, agente pouco usado (Fluyt Pós), cronometrar do clique ao cartão "Conversa retomada" e conferir que o PID do claude não mudou.
- Publicar: restart do `cockpit-api` na VPS (porta 8002) e, no Arsenal, `bash ~/ars-build.sh` + restart do `cockpit-api` de lá.
