---
name: chat-do-cockpit
description: Mexer, consertar, testar e publicar o chat do Cockpit v2 — feed da conversa, stream SSE por agente, eco otimista do envio, fila, composer com voz/ditado, cartão de pergunta (ask_user) e o stream da frota. Usar quando o assunto for "o chat do cockpit", mensagem que some/duplica/demora, abrir conversa lenta, 4G, rolagem que pula, microfone/ditado, ou ao pegar o próximo item da varredura de 12/12.
---

# chat-do-cockpit

O chat é a tela que o Rica mais usa, no iPhone e muitas vezes no 4G. Tudo aqui
foi conserto medido; antes de mexer, ler o mapa e as armadilhas.

## Mapa (onde mora cada peça)

- **Stream da conversa** — `lib/spike/canario-stream-cache.ts` (uma conexão por agente+sessão, dividida por chat, voz, composer e cartão de pergunta; sem leitor pausa em 4 s, dados ficam 30 s) · `canario-stream-controller.ts` (replay, cursor `id > ?`, troca/rebobinar, geração) · `historico-do-stream.ts` (busca para trás por `before_id`).
- **Abertura** — `lib/preaquece-conversa.ts`: `JANELA_INICIAL` = 40 eventos pintam na hora; o resto até 300 vem por trás e entra no topo.
- **Feed** — `app/agente/[slug]/feed-da-conversa.tsx` → `components/feed/feed.tsx` (virtualizado, `@tanstack/virtual-core` 3.17.7) · `chave.ts` (`janelaDoFeed`: chaves estáveis e `anchorTo` só no render da inserção no topo) · `ancora.ts` · `use-seguir-o-fim.ts` (a mola) · `orfas-do-turno.ts`.
- **Eco otimista** — `usa-eco-otimista.ts` + `lib/spike/feed-com-eco.ts`: o classificador incremental vê só mensagens reais; as bolhas provisórias entram depois, com cache por uuid. Stores em `lib/eco-pendente.ts` e `lib/anexo-pendente.ts`.
- **Envio e fila** — `lib/envio.ts`, `controle-envio.ts`, `usa-envio.ts`, `components/shell/usa-envio-do-composer.ts`, `pendencias-de-envio.ts` (sem rede, sai sozinho quando a rede volta; idempotência no reenvio).
- **Voz do composer** — `components/shell/usa-voz-do-composer.ts`, `usa-gravador.ts`, `usa-gesto-de-voz.ts`, `linha-da-voz.tsx` (áudio guardado para ouvir/retranscrever; segurar = cronômetro, arrastar cancela, cadeado).
- **Frota ao vivo** — `lib/usa-frota-ao-vivo.ts` pede `/api/stream?projecao=atividade`; a API classifica em `apps/api/services/atividade_frota.py` (paridade com `lib/frota-activity.ts` via `fixtures/cockpit-v2/atividade-frota.json`). Sem o parâmetro, v1 e recibo de entrega recebem o evento completo.
- **Pensando e Parar** — `lib/turno-vivo.ts` compartilha conhecimento e identidade do turno entre feed e composer. Fim confirmado vence o estado antigo da frota; atividade posterior usa `task_events.id`, recuperado por `since_id` na reconexão. Horário de chegada de uma consulta não prova novo turno. O prazo local encerra mesmo com cursor maior de ferramenta; interrupção só vale para sua identidade e exige `parado=true`. Fim de subagente (`isSidechain` ou `is_sidechain`) não encerra o turno principal, tanto na projeção Python quanto no classificador TS. Testes: `components/shell/turno-chat.test.ts`.
- **API** — `apps/api/routers/agents.py` (`stream_agent_messages`: replay, `conversa-trocada`, `replay-start` com `rewind_id`; rota JSON `/{slug}/messages?before_id=&sessionId=`) · `apps/api/db/store.py`.

## Fluxo de entrega (o que funcionou nos pacotes 1–3)

1. Um item por vez: `git worktree add --detach /tmp/wt-<item> HEAD` e link simbólico dos `node_modules` (raiz, `apps/cockpit`, `packages/cockpit-core`) e de `apps/api/.venv`.
2. Codex `gpt-6.3-astra` high com `-c approval_policy=never -s danger-full-access`, prompt por stdin: teste vermelho antes, menor diff, teto de 300 linhas.
3. Subagente `code-review` com a barra **"uso normal, pior que o HEAD"**; achado volta ao MESMO Codex (`codex exec resume <id>`). Três rodadas no máximo.
4. `cherry-pick` no main → `pnpm test` (em `apps/cockpit`) + `npx tsc --noEmit` + pytest do stream → push.
5. Mudou `apps/api`: `systemctl --user restart cockpit-api` (porta **8002**, `/health`) ANTES do front. Front: `scripts/publicar-cockpit.sh`.
6. Arsenal: `ssh ricardo@100.91.105.22 'bash -lc "bash ~/ars-build.sh"'` (só o front); API lá à parte, demora ~20–40 s para voltar.

## Testes

- `cd apps/cockpit && pnpm test` · em 12/12 o main tinha **4 falhas que não são do chat** (3 em ordena-tropa, teto de 300 linhas em máquinas/tela-agente). Comparar contra esse número, não contra zero.
- API: `apps/api/.venv/bin/python -m pytest -q tests/test_messages_stream.py tests/test_stream_atividade.py`.
- Bytes da frota: `curl -sN "http://127.0.0.1:8002/api/stream?projecao=atividade&since_id=<max-50>" | wc -c` contra o mesmo sem o parâmetro (12/12: 6,5 KB × 89 KB).

## Antes de mexer

- Armadilhas medidas → `references/armadilhas.md`.
- O que a varredura de 12/12 achou e o que já saiu → `references/estado.md` (relatórios inteiros ao lado).
