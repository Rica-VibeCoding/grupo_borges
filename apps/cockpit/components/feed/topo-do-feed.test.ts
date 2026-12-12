import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';
import { Virtualizer } from '@tanstack/react-virtual';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { HISTORICO_PADRAO, JANELA_INICIAL } from '../../lib/preaquece-conversa.ts';
import { createCanarioStreamCache } from '../../lib/spike/canario-stream-cache.ts';
import { createIncrementalRenderItems } from '../../lib/spike/render-items-incremental.ts';
import { capturaAncora } from './ancora.ts';
import { janelaDoFeed } from './chave.ts';
import { ALTURA_TOPO, topoDoFeed } from './topo-do-feed.ts';

function mensagem(id: number): MessagePayload {
  return {
    id, uuid: 'fala-' + id, kind: 'user', session_id: 'A', parent_uuid: null,
    timestamp: '2026-12-12T12:00:00Z', created_at: 0, is_sidechain: false,
    user_type: 'external', message: { role: 'user', content: 'texto ' + id },
  };
}

async function conversa(t: TestContext, total = 800) {
  const cache = createCanarioStreamCache();
  t.after(() => cache.disposeAll());
  const ouvintes = new Map<string, (e: { data: string }) => void>();
  class Fonte {
    onerror = null;
    addEventListener(tipo: string, fn: (e: { data: string }) => void) { ouvintes.set(tipo, fn); }
    close() {}
  }
  let reconecta = () => {};
  const stream = cache.get({
    slug: 'tara', recentes: true, limit: JANELA_INICIAL, eventSourceConstructor: Fonte,
    aoVoltarDoFundo: cb => { reconecta = cb; return () => {}; },
  });
  stream.subscribe(() => {});
  const emite = (tipo: string, dado: unknown) => ouvintes.get(tipo)!({ data: JSON.stringify(dado) });
  function replay(fim: number) {
    const n = Math.min(fim, JANELA_INICIAL);
    emite('replay-start', { session_id: 'A', total: n });
    for (let id = fim - n + 1; id <= fim; id++) emite('message', mensagem(id));
    emite('replay-end', { last_id: fim });
  }
  const pedidos: URLSearchParams[] = [];
  const busca = t.mock.method(globalThis, 'fetch', async (url: string) => {
    const params = new URL(url, 'http://test').searchParams;
    pedidos.push(params);
    const antes = Number(params.get('before_id'));
    const inicio = Math.max(1, antes - Number(params.get('limit')));
    const messages = Array.from({ length: antes - inicio }, (_, i) => mensagem(inicio + i));
    return Response.json({ messages, has_more: inicio > 1 });
  });
  replay(total);
  await stream.completarHistorico(0, HISTORICO_PADRAO);
  pedidos.length = 0;
  function topo() {
    const { historico, geracao } = stream.getSnapshot();
    return topoDoFeed(historico, geracao, stream.completarHistorico);
  }
  return { topo, pedidos, emite, replay, reconecta, busca, snapshot: stream.getSnapshot };
}

test('rolar nos cinco primeiros itens pede uma página por vez pela borda do histórico', async t => {
  const { pedidos, topo } = await conversa(t);
  const { aoRolar } = topo();
  await aoRolar(5);
  assert.equal(pedidos.length, 0);
  const pendente = aoRolar(4);
  void aoRolar(2);
  void topo().aoRolar(0);
  assert.equal(pedidos.length, 1);
  assert.equal(pedidos[0].get('before_id'), '501');
  assert.equal(pedidos[0].get('sessionId'), 'A');
  assert.equal(pedidos[0].get('limit'), '200');
  assert.equal(topo().texto, 'Carregando mensagens anteriores…');
  await pendente;
  assert.equal(pedidos.length, 1);
  await topo().aoRolar(0);
  assert.equal(pedidos[1].get('before_id'), '301');
});

test('300 → 500 preserva a primeira chave visível e seu deslocamento no render da inserção', async t => {
  const { snapshot, topo } = await conversa(t);
  const incremental = createIncrementalRenderItems();
  const itens = () => incremental.update(snapshot().messages);
  const inicial = janelaDoFeed(itens(), []);
  const viewport = {} as HTMLElement;
  const opcoes = {
    getScrollElement: () => viewport, paddingStart: ALTURA_TOPO,
    initialRect: { height: 320, width: 390 }, initialOffset: ALTURA_TOPO + 2 * 44 + 13,
    estimateSize: () => 44, overscan: 6,
    scrollToFn: () => {}, observeElementRect: () => {}, observeElementOffset: () => {},
  };
  const v = new Virtualizer({ ...opcoes, ...inicial.opcoes });
  v._willUpdate();
  const primeira = () => capturaAncora(v.getVirtualItems().map(({ key, start, end }) =>
    ({ chave: String(key), start, end })), v.scrollOffset!);
  const antes = primeira();
  assert.deepEqual(antes, { chave: 'fala-503', deslocamento: -13 });
  await topo().aoRolar(v.getVirtualItemForOffset(v.scrollOffset!)!.index);
  const cheia = janelaDoFeed(itens(), inicial.chaves);
  assert.equal(cheia.antepostas, 200);
  assert.equal(cheia.chaves.length, inicial.chaves.length + cheia.antepostas);
  assert.equal(cheia.opcoes.anchorTo, 'end');
  v.setOptions({ ...opcoes, ...cheia.opcoes });
  assert.deepEqual(primeira(), antes);
  assert.equal(janelaDoFeed(itens(), cheia.chaves).opcoes.anchorTo, 'start');
});

test('has_more falso em página cheia mostra o início e desliga a busca', async t => {
  const { pedidos, topo } = await conversa(t, 500);
  await topo().aoRolar(0);
  assert.equal(topo().texto, 'Início da conversa');
  await topo().aoRolar(0);
  assert.equal(pedidos.length, 1);
});

for (const aviso of ['conversa-trocada', 'session-reset', 'rewind_id novo']) {
  test('descarta página e rolagem da geração anterior após ' + aviso, async t => {
    const { pedidos, topo, emite, replay, reconecta, snapshot } = await conversa(t, 500);
    const antigo = topo();
    const pendente = antigo.aoRolar(0);
    assert.equal(pedidos.length, 1);
    if (aviso === 'rewind_id novo') {
      reconecta();
      emite('replay-start', { session_id: 'A', rewind_id: 17 });
    } else emite(aviso, { session_id: 'A', motivo: 'retomar' });
    replay(900);
    await pendente;
    await antigo.aoRolar(0);
    assert.equal(snapshot().geracao, 1);
    assert.equal(snapshot().messages[0].id, 861);
    assert.equal(topo().texto, null);
    assert.equal(pedidos.length, 1);
  });
}

for (const total of [12, JANELA_INICIAL, HISTORICO_PADRAO]) {
  test(`o início já aparece quando o histórico acaba na abertura (${total})`, async t => {
    const { pedidos, topo } = await conversa(t, total);
    assert.equal(topo().texto, 'Início da conversa');
    await topo().aoRolar(0);
    assert.equal(pedidos.length, 0);
  });
}

test('quando tudo cabe na tela, a linha do topo permite pedir mais sem rolagem', async t => {
  const { topo, pedidos } = await conversa(t, 500);
  const pendente = topo().carregar?.();
  assert.equal(pedidos.length, 1);
  assert.equal(topo().carregar, undefined);
  await pendente;
  assert.equal(topo().texto, 'Início da conversa');
  assert.equal(topo().carregar, undefined);
});

test('falha de rede libera a mesma borda sem anunciar o início', async t => {
  const { topo, pedidos, busca } = await conversa(t, 500);
  busca.mock.mockImplementationOnce(async () => { throw new Error('sem rede'); });
  await topo().aoRolar(0);
  assert.equal(topo().texto, null);
  await topo().carregar?.();
  assert.equal(pedidos[0].get('before_id'), '201');
  assert.equal(topo().texto, 'Início da conversa');
});
