# DATA-CONTRACT.md — payload → tela, do Cockpit v2

> Passo 2 da ordem em `cockpit-v2-fusao.md`. Contrato de **dados**, não de estilo
> (estilo em `cockpit-v2-estetica.md`). Quem escreve renderer lê isto primeiro.
>
> Tudo aqui foi lido do código, não da memória — escrito em 2026-07-30 contra o
> v1, conferido contra o v2 em 2026-10-02. Fonte: `packages/cockpit-core/src/render-items.ts`;
> o que só o feed v2 faz está em `apps/cockpit/lib/spike/render-items-incremental.ts`
> e `apps/cockpit/app/agente/[slug]/feed-da-conversa.tsx`. As fixtures em
> `fixtures/cockpit-v2/familias/` são a prova.

---

## 1. O ativo real chama `buildRenderItems`

A fusão fala em documentar "a assinatura do `convertMessage`". **Essa função não
existe no nosso código** — é nome de slot do `assistant-ui`, e só passará a existir
se o spike do passo 5 aprovar a biblioteca — e o spike reprovou (§5.1). O que existe,
e é o que o v2 usa, é um pipeline de **funções puras sem React** em
`packages/cockpit-core/src/render-items.ts`:

```ts
buildRenderItems(messages: MessagePayload[]): RenderItem[]
buildToolResultLookup(messages: MessagePayload[]): ToolResultLookup   // Map<tool_use_id, {content, isError, rich?}>
buildSidechainRoots(messages: MessagePayload[]): Map<string, string>
coalesceSidechainGroups(items: RenderItem[]): RenderItem[]
mergeAskUserItems(items: RenderItem[], askUserByRequestId: Map<string, AskUserEntry> | undefined): RenderItem[]
deriveSubagentStatusesFromMessages(messages: MessagePayload[]): Map<string, SubagentStatusEntry>
```

### A ordem de composição é parte do contrato

Copiada do consumidor real do v2 (`render-items-incremental.ts` e o `useMemo` de
`itens` em `feed-da-conversa.tsx`). Trocar a ordem muda o resultado e **quebra o
feed sem dar erro**:

```ts
const lookup = buildToolResultLookup(messages);   // Map<tool_use_id, {content, isError, rich?}>, passado aos renderers

// 1. classifica a cauda e FILTRA antes de agrupar — item sem conteúdo não desenha nada
const crus = buildRenderItems(cauda).filter(temConteudoVisivel);

// 2. uma passada: run de `sidechain-group` → coalesceSidechainGroups;
//    run de linha de trabalho → agrupaFerramentas (vira `grupo-ferramentas`)

// 3. o que só o app sabe, nesta ordem
dobraPedidosDoCockpit → poeMarco → + linha-viva → + delegacao → poeTrocaEmAndamento
```

Filtrar antes de agrupar é obrigatório: um item vazio no meio de uma corrida a
quebra em duas. `coalesceSidechainGroups` colapsa **runs consecutivos**: um grupo
isolado fica como está, dois ou mais viram um `sidechain-cluster` com contagem
agregada.

`mergeAskUserItems` e `deriveSubagentStatusesFromMessages` existem no core, mas
o v2 **não os chama**: `ask-user` não chega ao feed v2, e o `case 'ask-user'` de
`corpo-do-item.tsx` está morto. A seção abaixo vale para quem religar.

### ⚠️ Discrepância entre comentário e código, já verificada

O comentário no tipo `RenderItem` diz que o `ask-user` é *"ordenado por
`created_at_ms` **entre os items do feed**"*. **A implementação não faz isso** —
ela faz `[...items, ...askItems]`: os `ask-user` pendentes são ordenados só **entre
si** e anexados **no fim** da lista.

Quem reimplementar seguindo o comentário vai intercalar por timestamp, produzir uma
ordem diferente da atual e falhar o checklist de equivalência achando que o
checklist está errado. **O código vale, o comentário não.**

---

## 2. `RenderItem` — os onze tipos do core

União fechada. Renderer novo entra como caso de um destes, nunca como tipo novo
sem passar pelo contrato (o que nasce no app vai na §2.1):

| kind | o que é | campos que o renderer usa |
|---|---|---|
| `user` | mensagem do Rica | `text`, `enfileirada?` |
| `user-internal` | entrada que não é do Rica (hook, sistema) | `text` |
| `synthetic` | mensagem fabricada pelo CC | `syntheticKind`, `rawText` |
| `channel` | veio de Telegram/WhatsApp | `raw` (envelope ainda cru) |
| `assistant` | resposta do agente | `parts: ContentPart[]` |
| `meta-decision` | decisão de roteamento/modelo | `text` |
| `chip` | **linha única colapsada** — o cavalo de batalha | `chip{icon,label,summary,accent}`, `expandBody`, `classifierKind`, `tone` |
| `sidechain-group` | um subagente | `rootUuid`, `count`, `durMs`, `parentUuids` |
| `sidechain-cluster` | 2+ subagentes consecutivos | `groups[]`, `subagentCount`, `totalDurMs` |
| `compact-summary` | resumo do `/compact`, cartão fechado | `text`, `compactMeta?` |
| `ask-user` | pergunta do MCP `ask-user` | `entry` — **não vem do JSONL**, vem do evento SSE `ask_user` (o v2 não o escuta, §1) |

### 2.1 `ItemDoFeed` — o que nasce no app

`ItemDoFeed` (`components/feed/grupo-ferramentas.ts`) é `RenderItem` mais seis
kinds que nascem no app, **nunca** no classificador: `grupo-ferramentas`,
`linha-viva`, `delegacao`, `pedido-do-cockpit`, `marco-da-troca`,
`troca-em-andamento`. O `grupo-ferramentas` junta a run de 2+ linhas de trabalho
(`chip` de tool ∪ `assistant` só de `tool_use` — régua em `ehLinhaDeTrabalho`);
uma linha isolada fica como está. Kind novo entra aqui ou no core, não solto num
componente.

### O `kind: 'queued'` do stream não ganha item próprio (tropa_task e615c350)

`MessagePayload.kind` tem um sexto valor além dos cinco de chat: `queued`, o
`queue-operation`/`enqueue` que o CLI grava quando a mensagem chega com o turno
rodando. Vem com `message: null` e o texto solto em `content`.

Ele **não** ganha `RenderItem` próprio. `buildRenderItems` o normaliza
para uma entrada de usuário e deixa o pipeline de sempre classificar — envelope
de canal, task-notification e chip de skill têm de casar igual nas duas
passagens, senão a frase muda de forma quando a fila drena. A bolha nasce na
posição em que o Rica digitou e ganha `enfileirada: true` enquanto o turno não a
consumiu.

Sair da fila tem **dois** caminhos, e os dois estão cobertos em
`resolucaoDaFila`:

- **turno novo** — o CLI regrava a frase como `user`. Esse eco é DESCARTADO
  (uma entrega, uma bolha). 1680 de 2443 enfileiramentos do corpus local.
- **mesmo turno** — o CLI grava `queue-operation remove` e **nenhuma** linha
  `user` (medido no canário, 07/08). O `remove` não é canonizado pelo back, então
  quem tira a marca é o `stop_reason: 'end_turn'` do turno.

O `end_turn` tira a marca mas **não** fecha a janela do eco: na drenagem em turno
novo o eco chega depois dele.

O `chip` **não** é o item que toda execução vira: ele só nasce quando o
`tool_result` casado passa de 300 caracteres (`chat-payload-classifier.ts`) — 18 de
148 execuções na conversa medida em 02/08. O resto fica `assistant` com parts
`tool_use`. Os dois caminhos desenham a mesma `LinhaExecucao`, via `Execucao`
(`components/feed/execucao.tsx`). **É nessa linha que o "amei" do Rica se
decide** — 82% dos blocos gravados são `tool_use`/`tool_result`, contra 18% de
prosa.

---

## 3. Envio: a função única

> **No v2 (02/10):** o envio mora em `apps/cockpit/lib/usa-envio.ts`
> (`usaEnvio(agentSlug)`), com as fases em `lib/envio.ts`; o `useAgentSend` do v1
> não foi portado. Texto, voz e imagem batem em `/input`, `/voice` e `/image`,
> todos existentes no back. O texto abaixo é o ponto de partida de 30/07, lido no
> v1 — vale pelo raciocínio, não pelos nomes.

A fusão pede "a função única `sendText(slug, texto)` que composer e voz
compartilham". No v1 ela estava escrita em `apps/web/lib/use-agent-send.ts`
(120 linhas):

```ts
useAgentSend(slug: string, agentName: string): {
  sending: boolean;
  sendText:  (text: string, options?: { fresh?: boolean }) => Promise<void>;
  sendImage: (file: File, caption?: string) => Promise<void>;
  sendVoice: (blob: Blob) => Promise<void>;
}
```

Os três caminhos já convergem: cada um bate no seu endpoint, todos checam
`res.tmux_delivered` e caem no mesmo tratamento de erro. O que o v2 herda de graça:

- **`tmux_delivered: false` não basta para afirmar falha** — o driver pode ter
  colado e acionado Enter sem conseguir observar o resultado. O cliente trata
  essa ausência de prova como `nao-confirmado`.
- **HTTP 409 do endpoint de texto preserva o desfecho do driver**: `refused`
  prova que o pane não foi tocado; `uncertain` significa que o texto pode ter
  entrado. O formato está detalhado na §3.1.
- `sendText` **repropaga** a exceção depois de mostrar o toast, de propósito: quem
  chama precisa marcar a mensagem otimista como `error`.

---

## 3.1 ⚠️ Correção da §3 — portar `useAgentSend` como está carrega um defeito (Pavan, 30/07)

A §3 acima manda portar. **Porte a estrutura, não o comportamento de confirmação** — ele era a
causa provável do texto que ficava pendurado no input de um agente sem ter sido submetido.

> **Hoje (02/10):** o driver já prova a submissão — `send_message` em
> `apps/api/services/tmux_driver.py` tenta o Enter até 3 vezes e só dá `delivered`
> com prova no pane; o `/input` está em `@router.post("/{slug}/input")` de
> `routers/agents.py`. Os números de linha abaixo são de 30/07.

**O que o código prova, nos dois lados:**

- `apps/api/routers/agents.py:1973` e `:1978` — o caminho feliz devolve
  `InputResponse(tmux_delivered=True, ...)` **literal**. Quando o driver falha, o endpoint
  levanta **409**, não devolve `false`. Logo `tmux_delivered` **nunca chega `false` num 200**,
  e o ramo `firePaneWarn()` de `use-agent-send.ts:57` é **código morto**.
- `apps/api/services/tmux_driver.py:425` — a entrega é
  `send-keys C-u` → `load-buffer` → `paste-buffer -d -p` → **espera 150 ms** → `send-keys Enter`.
  O `True` é emitido depois da colagem. **Ninguém verifica que o Enter submeteu.**

**Consequência:** o painel canta *"enviado pro Daniel"* pela colagem, não pelo envio. Se o
Enter cair num modal, num overlay ou numa pane que reagiu tarde, o texto fica no input, o
agente nunca o vê, e a tela do Rica afirma que entregou. Isso é **mentira de UI** pela §9 da
estética — e das piores, porque a mentira é sobre a única coisa que o painel existe para fazer.

Bate com a evidência: as quatro aparições de texto pendurado em 30/07 saíram do
`POST /api/agents/{slug}/input` do próprio cockpit (39 ao daniel, 7 ao hiro), de dispositivos
conhecidos do Rica. **Nunca foi fantasma — era envio real que não submeteu, com a UI dizendo
que sim.**

### Contrato do envio no v2 — confirmação é por OBSERVAÇÃO, não por promessa

A prova de que a mensagem entrou é **observação no stream**: o eco `user` **ou** o item
`queued` (o recibo de que entrou na fila do agente ocupado — `lib/envio.ts`). O 200 prova
colagem, o eco prova submissão. O recibo da fila do servidor (`enfileirada: true` na
resposta do `/input`) também confirma, direto, sem passar por `aceito` — o back ainda não
o emite (`cockpit-v2-composer.md` §10).

```ts
type FaseEnvio =
  | 'ocioso'
  | 'enviando'      // POST em voo
  | 'aceito'        // 200 do back: colou. NÃO é "entregue" — o eco ainda não voltou
  | 'confirmado'    // o texto reapareceu no stream: o agente recebeu. ÚNICO estado feliz
  | 'nao-confirmado' // o prazo estourou ou a resposta se perdeu: pode ter sido entregue
  | 'falhou';       // recusa comprovada ou outra rejeição HTTP
```

- **`aceito` é estado de espera, e a tela precisa mostrar isso** — não pode parecer sucesso.
- **`nao-confirmado` não é erro, é incerteza observável**: a entrega pode ter acontecido,
  mas o painel não conseguiu prová-la. A tela manda conferir o chat e avisa que mandar de
  novo pode duplicar. O novo envio é **decisão do Rica**, nunca automática.
- **`falhou` exige sinal negativo real**: `delivery_outcome: 'refused'` ou outra
  rejeição HTTP que aconteceu antes de uma entrega possível. Ausência de eco,
  perda da resposta, `tmux_delivered=false` e `delivery_outcome: 'uncertain'`
  não bastam.
- **`confirmado` é o único estado que pode cantar sucesso.**

O botão Encerrar continua enviando `/encerrar` ao `POST /api/agents/{slug}/input`.
A API lê só o ritual da frota em `ze-shared/.claude/commands/encerrar.md` (na VPS
e na montagem sshfs do notebook) e junta o adendo do agente: o
`encerrar_adendo_path` do cadastro ou, sem ele, `<workspace>/.claude/encerrar-adendo.md`.
Remove o cabeçalho YAML e entrega tudo como texto ao tmux. Isso atende também
o Codex nativo, sem comando de barra, e as sessões Claude Code que ainda não
conhecem o comando. Adendo declarado e ausente sai marcado no texto e no log. Ritual
indisponível recusa antes da entrega com 409 `encerrar_ritual_indisponivel`.
Outros comandos, como `/compact`, continuam literais.

Quando o driver não confirma a entrega, `POST /api/agents/{slug}/input` responde
409 com `detail` estruturado:

```json
{
  "detail": {
    "code": "agent_pane_unavailable",
    "delivery_outcome": "refused",
    "reason": "input_ocupado_ou_travado",
    "safe_to_resend": true
  }
}
```

`delivery_outcome` é `refused` ou `uncertain`; `safe_to_resend` só é verdadeiro
no primeiro caso. O cliente mantém o texto ou eco otimista no segundo caso e
avisa sobre risco de duplicação. O `GET /api/agents/{slug}/painel` expõe os
mesmos campos em `canal_entrega`; a tela só pode afirmar “não entrou” quando
`safe_to_resend` for verdadeiro.

`idempotency_key` ainda é apenas validada nesse endpoint. Deduplicação real
depende de registro persistente e regra de concorrência e não deve ser inferida
do campo presente na requisição.

O prazo entre `aceito` e `nao-confirmado` **não é mais 12 s**. Os 12 s (`PRAZO_ECO_MS`,
`lib/envio.ts`) saíram de uma amostra local de 30/07 com pior caso de 1,434 s; o eco real,
medido em 15/08, leva **18,9 s**. Hoje os 12 s são só a cadência do reexame, e quem decide o
alarme é o teto da pendência otimista — **45 s** (`PRAZO_CC_MS`, `lib/eco-pendente.ts`). A
conta está em `armarPrazo`, em `lib/usa-envio.ts`.

Vale para os três caminhos — texto, imagem e voz —, porque os três compartilham a mesma
promessa falsa hoje.

---

## 4. Protocolo SSE — o que o front recebe

Só a frota do v2 abre `/api/stream?projecao=atividade`. Cada evento leva
`id`, `agent_slug` e `kind`. Para `jsonl:user`, `jsonl:assistant` e `jsonl:system`,
`activity` indica `trabalhando`, `ocioso` ou `null` (preserva o estado). Nos demais
eventos, o cockpit decide pelo `kind`. O detalhe opcional `detail` tem até 160
caracteres. Sem o parâmetro, o v1 e os recibos de entrega recebem o evento
completo, inclusive `payload`.

Eventos que o v2 escuta, em `lib/spike/canario-stream-controller.ts`:

```
replay-start  →  N × message  →  replay-end  →  live: message | heartbeat | session-reset | conversa-trocada
```

- O back também emite `ask_user`, `subagent_status` e `error`. O v2 **não escuta**
  os dois primeiros; `error` cai no `onerror`, que reconecta.
- Cursor de reconexão é o `id` do payload: reabre com `since_id=<último id>`. As
  mensagens não levam `id:` de SSE — `Last-Event-ID` só vale em `/api/stream`.
- Estados: `connecting | replaying | live | reconnecting`.
- **`heartbeat` é sinal de vida, não dado.** 35 s sem evento nenhum →
  `reconnecting`.

### Parâmetros de corte — opt-in, o v1 não passa nenhum

- `maxResultChars=N` — corta resultado de ferramenta acima de N caracteres e
  zera o base64 de imagem (`_corta_resultados_grandes`, 09/08).
- `enxuto=1` — tira `signature` dos blocos `thinking` (o bloco fica, com o
  texto) e `message.usage` (28/09, `services/feed_enxuto.py`). Nenhuma tela do
  feed lê as duas chaves; tokens e cota vêm do `GET /painel`. Replay de 300
  mensagens: −16% a −23% de bytes. `tool_use_result` **não** é tocado — os
  renderers ricos leem a forma estruturada.

O v2 passa os dois (`canario-stream-controller.ts`). Renderer novo que precise
de `usage` ou `signature` tira o `enxuto` da URL antes — não lê campo ausente.

Números do baseline (sessão `pavan`, medidos, ver `fixtures/cockpit-v2/README.md`):
replay de **15,9 MB em 3.080 eventos**, com o servidor gastando **202 ms**. O custo
não está no back — está no cliente. Qualquer arquitetura de front que refaça
trabalho por chunk perde.

---

## 5. A matriz payload → renderer: 52 famílias gravadas

Em `fixtures/cockpit-v2/familias/`, uma por arquivo, redigidas (sem dado privado) e
versionadas. Nomes são o contrato:

| prefixo | quantas | o que é |
|---|---|---|
| `bloco__*` | 3 | `text` (330 ocorrências), `thinking` (804), `tool_result` (1.499) |
| `borda__*` | 2 | os dois casos que quebram implementação ingênua |
| `tool__*` | 23 | uma por tool vista, de `Bash` a `mcp__supabase_geral__execute_sql` |
| `result__*` | 24 | as formas distintas de `tool_use_result`, nomeadas pelas chaves |

**As duas bordas são obrigatórias em qualquer renderer novo**, e apareceram sem
ninguém procurar:

- `borda__content_none` — **199 eventos com `message: null`** (e `tool_use_result:
  null`). O classificador suprime: não vira item.
- `borda__content_string` — **87 com `content` como string** em vez de array

Ler `familias/_indice.json` para a contagem de ocorrências de cada família: ela diz
o que é comum e o que é cauda longa, e portanto em que ordem construir.

Regra de manutenção: **renderer novo entra com a família correspondente citada**.
Se a família não existe nas fixtures, ela é gravada antes — nunca se escreve
renderer contra payload imaginado. Fluxo na skill `novo-renderer`.

---

## 5.1 A conversão para o `assistant-ui` — contrato do spike

> ⚠️ **HISTÓRICO — o spike reprovou** (G1: 33,4 ms sem a lib contra 400–724,9 com
> ela; ver o cabeçalho de `components/feed/feed.tsx`). Esta seção não vale. O rico
> chega ao feed por `ToolResultLookup.rich`; o corte de 300 está em
> `chat-payload-classifier.ts`.

Só vale se o spike do passo 5 passar. Se cair para shadcn-only, esta seção morre
inteira e nada mais do contrato se mexe — que é o ponto de ela estar isolada aqui.

**A ponte é de `RenderItem`, não de `MessagePayload`.** O classificador é o ativo
(528 linhas que já sabem linearizar payload do Claude Code); a biblioteca é só quem
desenha. Então:

```
MessagePayload[] → buildRenderItems → RenderItem[] → toThreadMessages → ThreadMessageLike[]
```

Assinatura do alvo, **copiada do pacote instalado**
(`@assistant-ui/core@0.3.1`, `dist/runtime/utils/thread-message-like.d.ts:9`) — não
de documentação, não de memória:

```ts
type ThreadMessageLike = {
  readonly role: "assistant" | "user" | "system";
  readonly content: string | readonly (TextMessagePart | ReasoningMessagePart | … |
    { readonly type: "tool-call"; readonly toolName: string; readonly args?: ReadonlyJSONObject;
      readonly result?: any; readonly isError?: boolean; … } |
    { readonly type: `data-${string}`; readonly data: any })[];
  readonly id?: string;
  readonly createdAt?: Date;
  readonly status?: MessageStatus;
};
```

### A regra que resolve os nove `kind`

A lib modela nativamente texto, raciocínio e chamada de ferramenta. **Tudo o que ela
não modela vai como part `data-*`**, que é o canal declarado dela para dado de
terceiro, e o desenho fica com renderer nosso:

| `RenderItem.kind` | vira |
|---|---|
| `user`, `user-internal` | `role: 'user'`, part de texto (`user-internal` marcado em `data-internal`) |
| `assistant` | um part por `ContentPart`: texto → `TextMessagePart`, thinking → `ReasoningMessagePart`, tool → `tool-call` |
| `chip` de tool | `{ type: 'tool-call', toolName, args, result, isError }` |
| `synthetic`, `channel`, `meta-decision`, `chip` não-tool | `data-*` (`data-synthetic`, `data-channel`, `data-meta`, `data-chip`) |
| `sidechain-group`, `sidechain-cluster` | `data-sidechain` |
| `ask-user` | `data-ask-user`, com `id = entry.request_id` |

⚠️ **A tabela nasceu com nove `kind` e o union tem dez.** O décimo é `ask-user`, e a
falha é deste contrato, não de quem implementou: o Daniel achou a lacuna ao escrever
a ponte e **parou para pedir ratificação** em vez de decidir sozinho, que é
exatamente o comportamento que a mitigação do ownership §5.3 pede. Ratificado —
`data-ask-user` é a aplicação correta da regra declarada.

Ele não sai de `buildRenderItems`; entra por `mergeAskUserItems`, a partir do evento
SSE `ask_user`. Logo **não aparece no caminho que o gate mede** — mas o `switch` é
exaustivo, e deixá-lo de fora quebraria a build.

Duas razões para isso não ser preferência de estilo:

1. **O `tool-call` nativo tem `result` e `isError`.** Isso encaixa exatamente no
   achado da matriz de renderers: hoje o `tool_use_result` rico chega e é descartado,
   e o que decide virar chip é o corte de 300 caracteres em
   `chat-payload-classifier.ts:216`. A lib aceita o payload que já temos.
2. **`data-*` é o plano de fuga barato.** Se o gate reprovar a biblioteca, cada
   `data-x` já é um componente nosso recebendo um objeto nosso — vira renderer direto,
   sem desmontar conversão.

### `id` é obrigatório e estável — e é requisito de gate, não de estilo

Todo `ThreadMessageLike` sai com `id` **presente e estável entre flushes**. A fonte é
a mesma que o classificador já usa em `chat-payload-classifier.ts:237`:

```ts
id = payload.uuid || String(payload.id)   // uuid vazio é caso real, não hipótese
```

Por que isso está no contrato e não no code review: `id` ausente ou instável faz a
lista **remontar o item**, e remontagem estoura o G4 do gate — que reprovaria a
biblioteca por culpa da conversão. É o mesmo modo de falha do achado M3 da auditoria
do probe: o defeito só aparece na medição, e a culpa cai no lugar errado.

O que **não** entra nesta ponte: virtualização, store e composer. São objeto do
spike, medidos pelo gate, não fixados aqui.

### O resumo do chip de tool é derivável, e fica derivável

A ponte emite `{toolName, args, result, isError}` e **não** carrega `chip.summary` nem
`chip.icon`. Isso é deliberado: o resumo é `truncate(firstLine(corpo), 80)` do
classificador, então quem desenhar a linha aplica a mesma função sobre o `result` que
já recebeu — em vez de a conversão transportar texto de apresentação. Se a paridade
com o painel atual exigir o ícone, ele entra como `data-chip-meta` ao lado, nunca
dentro do `tool-call`.

---

## 6. O que este contrato deliberadamente não fixa

- **Como** o estado é guardado (store, context, biblioteca) — é o objeto do spike
  do passo 5.
- Qual componente desenha cada `kind` — é ownership, ver `cockpit-v2-ownership.md`.
- Cor, espaçamento, tipografia — é a pele, ver `cockpit-v2-estetica.md`.

O que ele fixa é o que **não pode divergir entre as frentes**: nomes, assinaturas,
ordem de composição, semântica dos campos e as bordas.
