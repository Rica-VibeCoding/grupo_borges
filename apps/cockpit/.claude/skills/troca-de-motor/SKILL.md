---
name: troca-de-motor
description: Troca de motor (família, modelo, esforço) dos agentes pelo cockpit — gaveta "Trocar motor", rota conduzida pelo servidor, confirmação pela statusline do Claude Code, diferenças VPS × Arsenal. Usar quando a troca falhar ("não confirmou em 60 s", modal aberto, esforço que não pega), ao mexer no código da troca, ou para trocar o motor de um agente por script.
---

# Troca de motor

**Tela:** chip do motor no composer → gaveta `?painel=motor` (`components/gaveta/painel-do-motor.tsx`, `escolha-do-motor.tsx`, `andamento-da-troca.tsx`). Regras sem rede na régua pura `components/shell/regua-da-troca.ts` (+ teste). Leitura compartilhada por aba: `components/shell/troca-de-motor-cliente.ts` (1 s andando, 5 s parada).

**Servidor:** `POST /api/agents/{slug}/troca-de-motor` `{familia, modelo, esforco, force}` → passos `conferida · turno_livre · gravada · desligado · subindo · confirmada`; `GET …/troca-de-motor/atual` (traz `tipo` `quente`/`boot` desde o passo `subindo`; a régua usa ele e só lê o texto dos passos sem ele). Executor: `_executar_troca_de_motor` em `apps/api/routers/agents.py`; tabela `troca_motor`. Prazo de confirmação 60 s; no boot, contados depois do "Boot disparado" (o boot do Arsenal chega a levar 40 s).

## Dois caminhos

- **Quente** (Anthropic → Anthropic com sessão viva): manda `/model` e depois `/effort` na sessão, sem religar. Modelo confirmado pelo que chegar primeiro: gancho `PostModelSwitch`, rodapé na tela ou `model.id` do JSON da statusline (lido a cada 0,25 s); esforço só fecha com o nível lido na statusline.
- **Boot** (outra família, ou agente desligado): desliga e sobe. VPS: `subir-frota.sh` (`FROTA_TROCA_ID`). Arsenal: `COCKPIT_LANCADOR` → `maquina/agentes.py --troca-motor-id=` (lê o card na API local). Confirmação pela statusline da sessão nova.

## Confirmação — o que vale como prova

- `~/.claude/statusline.sh` grava `/tmp/cc-status-<session_id>.json` (`model.id`, `effort.level`, `updated_at`). É o relato do próprio CC.
- **O `SessionStart` do CC (2.1.337) não traz `model`** — o gancho `ze-shared/hooks/sessao-iniciada-cockpit.py` nunca confirma boot. Não "consertar" esperando o gancho.
- Vincular pela sessão do runtime do agente (pid → `sessions/<pid>.json`), nunca por `pane` (`%0` se repete com socket por agente) nem por cwd (há sessões extras na mesma pasta).
- **Diálogo de conta.** Conversa retomada com outra credencial (`ANTHROPIC_AUTH_TOKEN`/`ANTHROPIC_API_KEY` do OpenCode ou do proxy × OAuth) abre "This session belongs to another account" (foco em `Exit Claude Code`) e depois "Copy this session to …?" (foco em `Go Back`). `tmux_driver.responder_dialogo_de_conta` copia e segue (D1/D2 do Rica, 10/12): `Down`+`Enter`, depois `Up`+`Enter`. **Esc na 1ª tela FECHA o CC.** Vale na troca e no Ligar; no Retomar (`--resume <id>`) não, porque a cópia ganha outro ID. Com o diálogo, a troca de família leva ~50 s. O rodapé das duas telas se casa sem diferenciar maiúscula: no 2.1.347 virou "enter to confirm · esc to exit" e o Canário ficou dois dias parado no aviso (14/12); sintoma no Nova = "o canal não conseguiu verificar o campo de mensagem".
- O modal "Switch model?" não deveria mais aparecer: o hook `PreModelSwitch` com `permissionDecision: "allow"` no `~/.claude/settings.json` da VPS, do Arsenal e do notebook (desde 23/12) pula a pergunta (doc oficial: hooks › PreModelSwitch; medido 10/12 no CC 2.1.341, com controle sem o hook mostrando o modal). Modal de volta na tela = o hook sumiu do settings daquela máquina.
- Rede de segurança se ele aparecer: `services/pergunta_motor.py` aceita qualquer rodapé de uma linha curta com enter/esc/confirm/cancel, sem diferenciar maiúscula — o texto mudou no 2.1.337 e no 2.1.341.
- `/model` grava o modelo como padrão no `~/.claude/settings.json` mesmo com `--setting-sources ""`: teste descartável de troca suja o `"model"` da máquina; conferir e voltar depois.

## Gaveta

- Ao trocar de família, a gaveta marca o último modelo usado NAQUELA família: `motor.ultimo_por_familia` do painel. Fonte: o mais recente entre trocas encerradas com o último passo `ok` (`modelo_confirmado`) e a tabela `agent_motor_ultimo_modelo`, que guarda o modelo VIVO da sessão (statusline, senão `state_model`) quando o executor sai da família — cobre o `/model` dado fora da gaveta. Anthropic sem histórico cai no `model_default` só se ele resolver no catálogo. Ordem: atual (se no catálogo) → último da família → recomendado.
- Recarregar MCP responde 202 e segue no servidor (`services/mcp_recarga.py`; andamento em `GET …/mcp/reload/atual`, só em memória). Até o resultado do `/mcp reconnect all` aparecer na tela (linha `⎿`; teto de 15 s), tudo que escreve na sessão ou a derruba recebe 409; a mensagem volta como recusa que o composer reenvia sozinho, e o `/interromper` fica livre. O reconnect só tenta quem está fora (2.1.357): o saudável não grava linha, então vale o último evento de conexão do processo vivo em `~/.cache/claude-cli-nodejs/<pasta>/mcp-logs-<servidor>/<carimbo do processo>.jsonl` — "Voltou" (conectou no reconnect), "Conectado" (antes, sem queda), "Falhou" ou "Sem confirmação". Formato interno do CC: pode mudar de versão.
- Recarregar MCP com o "Switch model?" aberto na tela volta 409 `pergunta_motor_aberta` (checado antes do `/mcp` e de novo antes do Enter) e o painel cita a pergunta — o Enter do reload responderia a pergunta. A recarga pendente fica no `sessionStorage` (`mcp-reload-pendente:<slug>`), então o botão volta depois de fechar a gaveta para responder.
- As rotas velhas `PATCH /motor-familia` e `POST /aplicar-motor` NÃO são lixo: o menu de motor do terminal (`ze_claude/ze-shared/scripts/ze-gramatica.sh`) chama as duas.

## Arsenal × VPS

- Arsenal troca entre as três famílias desde 06/12. O motor sai do card no `--exec` do `maquina/agentes.py` (`preparar_largada`): ambiente do processo e flags lidos numa vez só. Card ou chave ilegível mantém o ambiente do agente e registra em `~/.local/state/cockpit-maquina/boot.log`.
- OpenCode no Arsenal: a chave fica em `~/.config/cockpit-maquina/opencode.env` (modo 600) e é a mesma para todos. Codex: `claude-code-proxy.service` do usuário em `:18765`, com login próprio (`claude-code-proxy codex auth device`; o código vale 5 min). Não copiar o `auth.json` da VPS, porque um token renovado derruba o outro.
- O `~/.claude/settings.json` do Arsenal fixa `CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000` e vence o ambiente: lá todo motor compacta em 250k.
- O `agentes.py` em uso é a cópia em `~/.local/share/cockpit-maquina/`: mudou no repo, rodar `install -m644 maquina/agentes.py` para lá.
- Agentes do Arsenal: o id `note` aparece como **Arsenal** na tela — falar pelo nome (`maquina/README.md`).
- Levar mudança ao Arsenal: `~/ars-build.sh` (rebase da branch `arsenal` + build do front) e `systemctl --user restart cockpit-api` (a API leva ~20 s para responder).
- Levar mudança só de API ao notebook (`ricardo@100.116.209.95`, branch `notebook-local`): `git fetch && git cherry-pick <hash>` e `systemctl --user restart cockpit-api`. Lá a troca quente fecha em menos de 1 s (medido 23/12).

## Armadilhas

- **Máquina nova precisa dos DOIS ganchos** no `~/.claude/settings.json`: `PreModelSwitch` (allow) e `PostModelSwitch` (`sessao-iniciada-cockpit.py`). Sem o primeiro, a pergunta cobre a caixa e o envio gasta os 6 s do teto ("tmux Enter sem confirmação" no log). O notebook ficou sem os dois até 23/12 e toda troca quente real caía em 60 s com o modelo já trocado.
- Mudou o rodapé do `statusline.sh`? Conferir `_CC_MODEL_STATUSLINE` em `tmux_driver.py`: esforço e conta entre o modelo e o relógio cegaram a leitura da tela (23/12).
- "Não confirmou em 60 s" com o agente certo no ar = confirmação, não troca: conferir `/tmp/cc-status-<sid>.json` antes de religar.
- Troca que religou à toa: o runtime não achou a sessão (registro `sessions/<pid>.json`) e o executor tratou como desligado.
- Gaveta só mostra recibo de sucesso para a aba que viu a troca andar; falha continua aparecendo.

- Buracos conhecidos, aceitos por serem raros (revisão do Codex, 06/12): família gravada pelo menu do terminal (`PATCH /motor-familia`) com statusline muda faz a gaveta tentar troca QUENTE no processo de outra família; chave nova do OpenCode no Arsenal para no "aprovar chave" do CC (a VPS pré-aprova no `subir-frota.sh`, o `agentes.py` não).

## Operar por script

```bash
curl -s -X POST 127.0.0.1:8002/api/agents/<slug>/troca-de-motor -H 'content-type: application/json' \
  -d '{"familia":"anthropic","modelo":"opus","esforco":"medium","force":false}'
curl -s 127.0.0.1:8002/api/agents/<slug>/troca-de-motor/atual
```

Testes: `apps/api/.venv/bin/python -m pytest apps/api/tests/test_agent_troca_motor.py apps/api/tests/test_pergunta_motor.py apps/api/tests/test_local_telemetry.py -q`; front `node --test apps/cockpit/components/shell/regua-da-troca.test.ts`. Teste de tela: Canário com `browser-harness`, um caso quente na VPS e um boot no Arsenal.
