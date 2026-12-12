import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { canarioStreamCache } from './spike/canario-stream-cache.ts';
import type {
  EventSourceConstructor,
  EventSourceLike,
} from './spike/canario-stream-controller.ts';
import { HISTORICO_PADRAO, JANELA_INICIAL, preaqueceConversa } from './preaquece-conversa.ts';

const MENSAGEM = (JSON.parse(
  readFileSync(
    join(import.meta.dirname, '../../../fixtures/cockpit-v2/familias/borda__content_string.json'),
    'utf8',
  ),
) as { evento: MessagePayload }).evento;

/** Conta aberturas e deixa disparar os eventos do replay. O número de aberturas
 *  é o que decide se o pré-aquecimento ajudou ou dobrou o custo: chave de cache
 *  divergente abriria uma SEGUNDA conexão para o mesmo agente, com outro replay
 *  das mesmas mensagens. */
class FonteFalsa implements EventSourceLike {
  static aberturas: string[] = [];
  static viva: FonteFalsa | null = null;
  private ouvintes = new Map<string, (e: { data: string }) => void>();
  onerror: (() => void) | null = null;
  constructor(url: string) {
    FonteFalsa.aberturas.push(url);
    FonteFalsa.viva = this;
  }
  addEventListener(tipo: string, ouvinte: (e: { data: string }) => void): void {
    this.ouvintes.set(tipo, ouvinte);
  }
  emite(tipo: string, dados = ''): void {
    this.ouvintes.get(tipo)?.({ data: dados });
  }
  close(): void {}
}

const CONSTRUTOR = FonteFalsa as unknown as EventSourceConstructor;

function zera(): void {
  canarioStreamCache.disposeAll();
  FonteFalsa.aberturas = [];
  FonteFalsa.viva = null;
}

test('sem EventSource no ambiente o pré-aquecimento não faz nada', () => {
  zera();
  preaqueceConversa('daniel', undefined);
  assert.equal(canarioStreamCache.size(), 0);
});

test('o toque e o feed compartilham a MESMA entrada de cache', () => {
  zera();
  preaqueceConversa('daniel', CONSTRUTOR);

  // O que o `useCanarioStream` pede dentro do `FeedDaConversa` — os mesmos
  // três parâmetros, com a constante importada daqui para não divergirem.
  const doFeed = canarioStreamCache.get({
    slug: 'daniel',
    limit: JANELA_INICIAL,
    recentes: true,
    eventSourceConstructor: CONSTRUTOR,
  });
  const solta = doFeed.subscribe(() => {});

  assert.equal(canarioStreamCache.size(), 1);
  assert.equal(FonteFalsa.aberturas.length, 1);
  assert.match(FonteFalsa.aberturas[0]!, /limit=40&/);
  assert.match(FonteFalsa.aberturas[0]!, /recentes=1/);

  solta();
  zera();
});

test('o que chegou antes do commit já está no PRIMEIRO snapshot do feed', () => {
  zera();
  // O toque: a conexão abre e o replay corre enquanto a navegação ainda está
  // em voo. Nesta janela ninguém está inscrito — é o cache que segura.
  preaqueceConversa('pavan', CONSTRUTOR);
  const fonte = FonteFalsa.viva!;
  fonte.emite('replay-start');
  fonte.emite('message', JSON.stringify(MENSAGEM));
  fonte.emite('replay-end');

  // A navegação commitou: o feed monta e pede o stream.
  const doFeed = canarioStreamCache.get({
    slug: 'pavan',
    limit: JANELA_INICIAL,
    recentes: true,
    eventSourceConstructor: CONSTRUTOR,
  });
  const solta = doFeed.subscribe(() => {});

  const primeiro = doFeed.getSnapshot();
  assert.equal(primeiro.messages.length, 1, 'o feed nasceria vazio — o branco de ~700ms');
  assert.equal(primeiro.status, 'live');
  assert.equal(FonteFalsa.aberturas.length, 1);

  solta();
  zera();
});

test('a primeira publicação já mostra o fim com 40 eventos, antes dos 300', async (t) => {
  zera();
  t.after(zera);
  preaqueceConversa('daniel', CONSTRUTOR);
  const fonte = FonteFalsa.viva!;
  const limit = Number(new URL(FonteFalsa.aberturas[0], 'http://test').searchParams.get('limit'));
  const stream = canarioStreamCache.get({
    slug: 'daniel', recentes: true, limit, eventSourceConstructor: CONSTRUTOR,
  });
  const publicacoes: MessagePayload[][] = [];
  stream.subscribe(() => {
    const { messages } = stream.getSnapshot();
    if (messages.length) publicacoes.push(messages);
  });
  fonte.emite('replay-start', JSON.stringify({ session_id: MENSAGEM.session_id, total: limit }));
  for (let id = 301 - limit; id <= 300; id++) {
    fonte.emite('message', JSON.stringify({ ...MENSAGEM, id }));
  }
  assert.equal(publicacoes.length, 0);
  fonte.emite('replay-end', '{"last_id":300}');
  assert.equal(publicacoes[0]?.length, 40);
  assert.equal(publicacoes[0].at(-1)?.id, 300);
  const busca = t.mock.method(globalThis, 'fetch', async (url: string) => {
    const params = new URL(url, 'http://test').searchParams;
    const n = Number(params.get('limit'));
    const antes = Number(params.get('before_id'));
    const messages = Array.from({ length: n }, (_, i) => ({ ...MENSAGEM, id: antes - n + i }));
    return Response.json({ messages, has_more: true });
  });
  await stream.completarHistorico(0, HISTORICO_PADRAO);
  await stream.completarHistorico(0, HISTORICO_PADRAO);
  assert.equal(busca.mock.callCount(), 1);
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), Array.from({ length: 300 }, (_, i) => i + 1));
});

test('anteriores e live se juntam sem repetir id nem partir o grupo de ferramentas', async (t) => {
  zera();
  t.after(zera);
  const { createIncrementalRenderItems } = await import('./spike/render-items-incremental.ts');
  const bash = JSON.parse(readFileSync(
    join(import.meta.dirname, '../../../fixtures/cockpit-v2/familias/tool__Bash.json'), 'utf8',
  )).evento as MessagePayload;
  const passo = (id: number) => ({ ...bash, id, uuid: 'passo-' + id });
  let reconecta = () => {};
  const stream = canarioStreamCache.get({
    slug: 'daniel', recentes: true, limit: 2, eventSourceConstructor: CONSTRUTOR,
    scheduleFrameFn: (cb) => { cb(); return 0; },
    aoVoltarDoFundo: (cb) => { reconecta = cb; return () => {}; },
  });
  stream.subscribe(() => {});
  const fonte = FonteFalsa.viva!;
  fonte.emite('replay-start', JSON.stringify({ session_id: bash.session_id, total: 2 }));
  for (const id of [3, 4]) fonte.emite('message', JSON.stringify(passo(id)));
  fonte.emite('replay-end', '{"last_id":4}');
  const incremental = createIncrementalRenderItems();
  const itens = () => incremental.update(stream.getSnapshot().messages);
  assert.equal(itens()[0]?.kind, 'grupo-ferramentas');
  let url = '';
  t.mock.method(globalThis, 'fetch', async (input: string) => {
    url = input;
    return Response.json({ messages: [passo(1), passo(2), passo(3)], has_more: false });
  });
  const pedido = stream.completarHistorico(0, 4);
  fonte.emite('message', JSON.stringify(passo(5)));
  await pedido;
  const params = new URL(url, 'http://test').searchParams;
  assert.equal(params.get('before_id'), '3');
  assert.equal(params.get('sessionId'), bash.session_id);
  assert.equal(params.get('limit'), '2');
  assert.equal(params.get('enxuto'), '1');
  assert.equal(params.get('maxResultChars'), '32000');
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [1, 2, 3, 4, 5]);
  const [grupo, ...resto] = itens();
  assert.deepEqual(resto, []);
  assert.ok(grupo.kind === 'grupo-ferramentas');
  assert.deepEqual(grupo.itens.map(item => item.payload.id), [1, 2, 3, 4, 5]);
  reconecta();
  assert.match(FonteFalsa.aberturas.at(-1)!, /since_id=5/);
  assert.doesNotMatch(FonteFalsa.aberturas.at(-1)!, /recentes/);
});

for (const aviso of ['session-reset', 'conversa-trocada']) {
  test(`descarta anteriores em voo após ${aviso}, mesmo voltando à mesma sessão`, async (t) => {
    zera();
    t.after(zera);
    const stream = canarioStreamCache.get({
      slug: 'daniel', recentes: true, limit: 1, eventSourceConstructor: CONSTRUTOR,
    });
    stream.subscribe(() => {});
    function replay(id: number) {
      const fonte = FonteFalsa.viva!;
      fonte.emite('replay-start', JSON.stringify({ session_id: MENSAGEM.session_id, total: 1 }));
      fonte.emite('message', JSON.stringify({ ...MENSAGEM, id }));
      fonte.emite('replay-end', JSON.stringify({ last_id: id }));
    }
    replay(2);
    const busca = t.mock.method(globalThis, 'fetch', async () =>
      Response.json({ messages: [{ ...MENSAGEM, id: 1 }], has_more: false }));
    const pendente = stream.completarHistorico(0, 300);
    const fonte = FonteFalsa.viva!;
    fonte.emite(aviso, JSON.stringify({ session_id: MENSAGEM.session_id, motivo: 'retomar' }));
    if (aviso === 'conversa-trocada') assert.equal(FonteFalsa.viva, fonte);
    replay(3);
    await pendente;
    await stream.completarHistorico(0, 300);
    assert.equal(busca.mock.callCount(), 1);
    assert.equal(stream.getSnapshot().geracao, 1);
    assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [3]);
    await stream.completarHistorico(1, 300);
    assert.equal(busca.mock.callCount(), 2);
    assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [1, 3]);
  });
}

test('reconexão com o mesmo rewind da retomada preserva histórico e geração', t => {
  zera();
  t.after(zera);
  let reconecta = () => {};
  const stream = canarioStreamCache.get({
    slug: 'daniel', recentes: true, limit: 40, eventSourceConstructor: CONSTRUTOR,
    aoVoltarDoFundo: cb => { reconecta = cb; return () => {}; },
  });
  stream.subscribe(() => {});
  const fonte = FonteFalsa.viva!;
  fonte.emite('replay-start', '{"session_id":"A","total":0}');
  fonte.emite('replay-end', '{"last_id":0}');
  fonte.emite('conversa-trocada', '{"session_id":"B","motivo":"retomar"}');
  fonte.emite('replay-start', '{"session_id":"B","total":1,"rewind_id":17}');
  fonte.emite('message', JSON.stringify({ ...MENSAGEM, session_id: 'B', id: 12 }));
  fonte.emite('replay-end', '{"last_id":12}');
  reconecta();
  assert.match(FonteFalsa.aberturas.at(-1)!, /since_id=12/);
  const nova = FonteFalsa.viva!;
  nova.emite('replay-start', '{"session_id":"B","total":0,"rewind_id":17}');
  nova.emite('replay-end', '{"last_id":12}');
  assert.equal(stream.getSnapshot().geracao, 1);
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [12]);
  assert.equal(FonteFalsa.aberturas.length, 2);
});

test('evento antigo recuperado depois do replay chega também pelo live e só entra uma vez', async t => {
  zera();
  t.after(zera);
  const stream = canarioStreamCache.get({
    slug: 'daniel', recentes: true, limit: 1, eventSourceConstructor: CONSTRUTOR,
    scheduleFrameFn: cb => { cb(); return 0; },
  });
  stream.subscribe(() => {});
  const fonte = FonteFalsa.viva!;
  fonte.emite('replay-start', JSON.stringify({ session_id: MENSAGEM.session_id, total: 1 }));
  fonte.emite('message', JSON.stringify({ ...MENSAGEM, id: 2 }));
  fonte.emite('replay-end', '{"last_id":2}');
  const antiga = { ...MENSAGEM, id: 3, timestamp: '2026-01-01T00:00:00Z' };
  t.mock.method(globalThis, 'fetch', async () => Response.json({ messages: [antiga], has_more: false }));
  await stream.completarHistorico(0, 300);
  fonte.emite('message', JSON.stringify(antiga));
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [3, 2]);
});

for (const total of [300, 500]) {
  test(`retomada durante a busca do chat só pede o que falta (${total} mensagens)`, async t => {
    zera();
    t.after(zera);
    const stream = canarioStreamCache.get({
      slug: 'daniel', recentes: true, limit: JANELA_INICIAL, eventSourceConstructor: CONSTRUTOR,
    });
    stream.subscribe(() => {});
    const fonte = FonteFalsa.viva!;
    fonte.emite('replay-start', JSON.stringify({ session_id: MENSAGEM.session_id, total: 40 }));
    for (let id = total - 39; id <= total; id++) fonte.emite('message', JSON.stringify({ ...MENSAGEM, id }));
    fonte.emite('replay-end', JSON.stringify({ last_id: total }));
    const paginas: number[][] = [];
    t.mock.method(globalThis, 'fetch', async (url: string) => {
      const params = new URL(url, 'http://test').searchParams;
      const n = Number(params.get('limit'));
      const antes = Number(params.get('before_id'));
      paginas.push([antes, n]);
      const messages = Array.from({ length: n }, (_, i) => ({ ...MENSAGEM, id: antes - n + i }));
      return Response.json({ messages, has_more: antes - n > 1 });
    });
    await Promise.all([stream.completarHistorico(0, 300), stream.completarHistorico(0, 500)]);
    assert.deepEqual(paginas, total === 300 ? [[261, 260]] : [[461, 260], [201, 200]]);
    assert.equal(stream.getSnapshot().messages.length, total);
    assert.equal(FonteFalsa.aberturas.length, 1);
  });
}
