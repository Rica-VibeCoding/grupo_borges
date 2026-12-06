import assert from 'node:assert/strict';
import { test } from 'node:test';

import { classifyMessage, ehMensagemResumoCompact } from './chat-payload-classifier.ts';
import type { MessagePayload } from './messages-types.ts';
import { buildRenderItems } from './render-items.ts';

// O cabeçalho real, copiado dos JSONL da frota (12/12 resumos amostrados em
// 02/08 começam EXATAMENTE assim). O corpo é longo — dezenas de linhas — e é
// ele que o "ver resumo" do cartão expande.
const RESUMO_REAL =
  'This session is being continued from a previous conversation that ran out of context. ' +
  'The summary below covers the earlier portion of the conversation.\n\n' +
  'Summary:\n1. Primary Request and Intent:\n   The user (Rica) made three requests…\n';

const baseMessage = {
  id: 1,
  kind: 'user',
  uuid: 'uuid-1',
  parent_uuid: null,
  session_id: 'session-1',
  is_sidechain: false,
  user_type: 'external',
  timestamp: '2026-08-02T00:00:00.000Z',
  created_at: 1,
} satisfies Omit<MessagePayload, 'message'>;

function userText(id: number, content: string): MessagePayload {
  return {
    ...baseMessage,
    id,
    uuid: `uuid-${id}`,
    kind: 'user',
    message: { role: 'user', content },
  };
}

test('classifyMessage — resumo de compact pelo PREFIXO do corpo vira compact-summary', () => {
  // É o caminho que atravessa hoje: o back descarta o `isCompactSummary` na
  // serialização canônica, e o corpo é o que chega.
  const payload = classifyMessage(userText(1, RESUMO_REAL));
  assert.equal(payload.kind, 'compact-summary');
  if (payload.kind !== 'compact-summary') return;
  // O resumo vai INTEIRO pro expandBody — o cartão é que decide fechar.
  assert.equal(payload.expandBody, RESUMO_REAL.trim());
  assert.equal(payload.compactMeta, undefined);
});

test('classifyMessage — a flag isCompactSummary basta, mesmo com corpo fora do padrão', () => {
  // O dia em que o back repassar a marca oficial, a detecção não depende mais
  // do texto — e um resumo com cabeçalho reformulado pelo CC continua preso.
  const msg = {
    ...userText(2, 'Resumo da conversa anterior, em formato novo.'),
    isCompactSummary: true,
  } as MessagePayload;
  assert.equal(ehMensagemResumoCompact(msg), true);
  assert.equal(classifyMessage(msg).kind, 'compact-summary');
});

test('classifyMessage — compactMetadata é lido quando existe, omitido quando não', () => {
  const comMeta = {
    ...userText(3, RESUMO_REAL),
    compactMetadata: { preTokens: 222_000, postTokens: 13_000, trigger: 'manual' },
  } as MessagePayload;
  const payload = classifyMessage(comMeta);
  assert.equal(payload.kind, 'compact-summary');
  if (payload.kind === 'compact-summary') {
    assert.deepEqual(payload.compactMeta, { preTokens: 222_000, postTokens: 13_000, trigger: 'manual' });
  }

  // Metadado malformado não derruba a classificação nem emite placeholder.
  const metaQuebrada = {
    ...userText(4, RESUMO_REAL),
    compactMetadata: { preTokens: 'muitos' },
  } as MessagePayload;
  const semMeta = classifyMessage(metaQuebrada);
  assert.equal(semMeta.kind, 'compact-summary');
  if (semMeta.kind === 'compact-summary') {
    assert.equal(semMeta.compactMeta, undefined);
  }
});

test('classifyMessage — quem CITA a frase no meio de um texto não casa', () => {
  const citacao = userText(
    5,
    'o resumo começa com "This session is being continued from a previous conversation that ran out of context" — vi no log',
  );
  assert.equal(ehMensagemResumoCompact(citacao), false);
  assert.equal(classifyMessage(citacao).kind, 'plain');
});

test('classifyMessage — texto normal do Rica continua plain', () => {
  assert.equal(classifyMessage(userText(6, 'manda balanço')).kind, 'plain');
});

// Notificação real colhida do JSONL do Daniel em 15/08. O `<tool-use-id>` não
// veio — o CC só o emite quando a notificação nasce de um tool_use rastreado.
// Sem ele o parser devolvia `null`, a mensagem caía em `plain` e os 36 mil
// caracteres de XML viravam balão do Rica na tela.
const NOTIFICACAO_SEM_TOOL_USE_ID =
  '<task-notification>\n' +
  '<task-id>aceb5201684839f40</task-id>\n' +
  '<output-file>/tmp/claude-1001/tasks/aceb5201684839f40.output</output-file>\n' +
  '<status>completed</status>\n' +
  '<summary>Agent "Research chat composer best practices" finished</summary>\n' +
  '<result>relatório longo do subagente…</result>\n' +
  '<usage><subagent_tokens>144803</subagent_tokens></usage>\n' +
  '</task-notification>';

test('classifyMessage — notificação sem tool-use-id vira chip, não balão de XML', () => {
  const payload = classifyMessage(userText(8, NOTIFICACAO_SEM_TOOL_USE_ID));
  assert.equal(payload.kind, 'task-notification');
  if (payload.kind !== 'task-notification') return;
  assert.match(payload.chip.summary, /completed/);
});

test('buildRenderItems — notificação enfileirada não despeja XML na bolha', () => {
  // O caminho que o Rica viu: a notificação chega com o agente ocupado, entra
  // como `queue-operation`, e o montador a normaliza em entrada de usuário.
  const items = buildRenderItems([
    {
      ...baseMessage,
      id: 9,
      uuid: 'uuid-9',
      kind: 'queued',
      message: null,
      content: NOTIFICACAO_SEM_TOOL_USE_ID,
    } as unknown as MessagePayload,
  ]);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'chip');
  if (items[0].kind !== 'chip') return;
  assert.equal(items[0].classifierKind, 'task-notification');
});

test('buildRenderItems — compact-summary vira item próprio, nunca bolha do Rica', () => {
  const items = buildRenderItems([userText(7, RESUMO_REAL)]);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'compact-summary');
  if (items[0].kind === 'compact-summary') {
    assert.equal(items[0].text, RESUMO_REAL.trim());
    assert.equal(items[0].compactMeta, undefined);
  }
});

/* ------------------------------------------------------------------------ */
/* Slash custom — o corpo expandido (user is_meta) dobra dentro do chip      */
/* ------------------------------------------------------------------------ */

// O par real, copiado do JSONL da sessão do Hiro em 17/08: o envelope do
// comando numa entrada, o ritual do .md (1476 chars) na seguinte, marcada
// isMeta pelo CC. Até então os dois viravam "linha seca + bolha de textão".
const ENVELOPE_ENCERRAR =
  '<command-message>encerrar</command-message>\n<command-name>/encerrar</command-name>';
const RITUAL_ENCERRAR =
  'Sessão encerrada. Nesta ordem:\n\n1. `git log` + `git status` nos repos do turno.\n2. Salvar memórias novas.';

function corpoExpandido(id: number, texto: string): MessagePayload {
  return { ...userText(id, texto), is_meta: true };
}

test('classifyMessage — slash com corpo is_meta em seguida dobra o textão no chip', () => {
  const payload = classifyMessage(
    userText(10, ENVELOPE_ENCERRAR),
    corpoExpandido(11, RITUAL_ENCERRAR),
  );
  assert.equal(payload.kind, 'slash');
  if (payload.kind !== 'slash') return;
  assert.equal(payload.chip.label, 'Slash: /encerrar');
  assert.equal(payload.expandBody, RITUAL_ENCERRAR);
  assert.equal(payload.consumesNext, true);
});

test('classifyMessage — slash SEM corpo is_meta continua como sempre foi', () => {
  // Nativo ou custom sem expansão: nada muda (stdout vazio, sem consumesNext).
  const payload = classifyMessage(userText(12, ENVELOPE_ENCERRAR), userText(13, 'mensagem digitada'));
  assert.equal(payload.kind, 'slash');
  if (payload.kind !== 'slash') return;
  assert.equal(payload.expandBody, '');
  assert.equal(payload.consumesNext, undefined);
});

test('buildRenderItems — o corpo expandido não vira bolha do Rica', () => {
  const items = buildRenderItems([
    userText(14, ENVELOPE_ENCERRAR),
    corpoExpandido(15, RITUAL_ENCERRAR),
  ]);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'chip');
  if (items[0].kind !== 'chip') return;
  assert.equal(items[0].classifierKind, 'slash');
  assert.equal(items[0].expandBody, RITUAL_ENCERRAR);
});

test('buildRenderItems — is_meta sem comando antes continua aparecendo', () => {
  // Janela de histórico cortada (o envelope ficou fora): o corpo expandido
  // órfão NÃO pode sumir — cai como texto, que é o que acontecia até 17/08.
  const items = buildRenderItems([corpoExpandido(16, RITUAL_ENCERRAR)]);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'user');
});

test('classifyMessage — marca de interrupção de ferramenta some do feed (o grupo já diz "interrompido")', () => {
  assert.equal(classifyMessage(userText(90, '[Request interrupted by user for tool use]')).kind, 'suppress');
  // Sem ferramenta não há grupo: a marca é o único sinal do texto cortado.
  assert.equal(classifyMessage(userText(92, '[Request interrupted by user]')).kind, 'plain');
  // Quem CITA a marca no meio de uma frase continua sendo fala.
  assert.equal(classifyMessage(userText(91, 'vi um [Request interrupted by user] ali')).kind, 'plain');
});
