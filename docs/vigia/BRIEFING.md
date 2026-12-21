# Briefing — vigia único da frota (doc de obra; sai quando virar skill)

Pedido do Rica, 21/12/2026: unificar os vigias de sessão num só, por máquina, com boa
prática, sem rotina paralela. D1 e D2 aprovados.

## O incidente que nenhum vigia pegou (21/12, 04h03 BRT)

Caseiro e Daniel subiram (`claude --continue --channels ...`) e o próprio Claude Code
abriu a tela de `/login` (OAuth 401 no boot). Tela de exemplo, capturada do pane:

```
  Login
  Browser didn't open? Use the URL below to sign in (c to copy)
https://claude.ai/oauth/authorize?...
  Paste code here if prompted
  >
  esc to cancel
```

O plugin do Telegram seguiu consumindo: as mensagens viraram `queue-operation enqueue`
no JSONL e nunca `dequeue`. Um `Escape` fechou a tela ("Login interrupted") e a fila
andou na hora. Ninguém pegou porque:

- `ze-shared/scripts/telegram-poller-watchdog.py` (VPS, timer 3 min) olha
  `pending_update_count` no Telegram — estava 0, a mensagem já tinha saído de lá.
- `ze-shared/scripts/watchdog-sessao-travada.py` (VPS, cron 5 min) só age com spinner.
- `maquina/fila_presa.py` (só Arsenal, timer 30 s) olha o sintoma certo, mas não roda
  na VPS e pula de propósito quando `prompt_texto()` não é `""` (tela aberta).
- `maquina/telegram_parado.py` (Arsenal) = mesma ideia do poller da VPS.

## O desenho

Um único `maquina/vigia.py`, um timer `vigia.timer` (30 s), mesmo código na VPS, no
Arsenal e no notebook. Lê os agentes de `agentes.json` (`ag.AGENTES`, já tem os sockets
`borges-*` da VPS). Por agente, por ciclo, **no máximo UMA ação**, sob `ag.trava(a)`.

Sintomas (cada um vira um módulo pequeno com função pura de detecção + teste):

1. **tela de login** — tela bate com o padrão acima → `Escape`. Seguro: só cancela.
2. **fila presa** — o `fila_presa.py` de hoje (enqueue sem dequeue no fim do JSONL,
   CC `idle`, ≥45 s). Com tela bloqueante DESCONHECIDA e fila presa: não aperta nada,
   grava prova e avisa o Rica (escada abaixo).
3. **Telegram parado** — `pending_update_count` > 0 com sessão ociosa: unificar
   `telegram_parado.py` + `telegram-poller-watchdog.py` (reload → `/mcp reconnect all`
   → avisa), preservando o patch do poller perdido do script da VPS.
4. **sessão travada** — portar o `watchdog-sessao-travada.py` (spinner + tokens + JSONL
   parado; Esc, Esc, ressuscitador `ze-shared/scripts/ressuscitar.sh`, avisa), com
   `desligados-de-proposito`, sessão sumida e `OUTRA_CONTA`. Comportamento igual, não
   melhorado.

Escada comum (estado por agente+incidente em `ag.ESTADO`, gravação atômica):
`Escape` → recarregar/reconectar (só sintoma 3) → ressuscitador (só sintoma 4) → avisar o
Rica UMA vez por incidente pelo Avisos da Tropa (`ze-shared/scripts/resumo`,
`registrar_evento(..., nivel="urgente")`). Incidente some quando o sintoma some.

Regras duras:
- **NUNCA `Enter`, nunca `Up`, nunca texto digitado** em tela que não seja o prompt
  vazio. Modal de limite de uso tem opção que COMPRA crédito.
- Turno em voo e sessão de fora do cockpit: não mexer (regra de `fab4118a`).
- Toda ação grava prova JSON (tela antes/depois, sintoma, passo, resultado) em
  `ag.ESTADO / "vigia"`. O `fila-presa-recolher` da VPS passa a ler daí.
- Só stdlib. Um agente com erro não para os outros.

## Entrega

- `maquina/vigia.py` + módulos + `vigia.service`/`vigia.timer` + testes
  (`python3 -m unittest`), com fixtures de tela: login, prompt vazio, prompt com texto,
  modal de limite de uso, spinner.
- `fila_presa.py`, `telegram_parado.py` e os timers deles saem (o vigia os substitui).
  Os dois scripts da VPS (`ze-shared/...`) ficam intocados: quem desliga é o Daniel
  depois do teste.
- README do `maquina/` atualizado (seção curta). Sem commit.
