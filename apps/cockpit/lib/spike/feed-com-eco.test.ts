import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import type { EcoPendente } from '../eco-pendente.ts';
import { criaFeedComEco } from './feed-com-eco.ts';
import { createIncrementalRenderItems, incrementalRenderItemsStats } from './render-items-incremental.ts';

function evento(familia: string): MessagePayload {
  const arquivo = new URL(`../../../../fixtures/cockpit-v2/familias/${familia}.json`, import.meta.url);
  return JSON.parse(readFileSync(arquivo, 'utf8')).evento;
}

const envio: EcoPendente = { id: 'eco-1', texto: 'pode continuar', emMs: 1_000, prazoMs: 45_000 };
const eco: MessagePayload = {
  ...evento('bloco__text'), id: 2_000, uuid: 'real', kind: 'user',
  message: { role: 'user', content: envio.texto },
};

test('1.041 eventos com prévia, quatro passos e o eco real reprocessam só a cauda', () => {
  const incremental = createIncrementalRenderItems();
  const feed = criaFeedComEco(incremental);
  const resposta = evento('bloco__text');
  const passo = evento('tool__Bash');
  let messages = Array.from({ length: 1_041 }, (_, id) => ({ ...resposta, id, uuid: `m-${id}` }));
  const previa = feed(messages, [envio], []).itens.at(-1);
  assert.equal(previa?.kind, 'user');

  const passos = Array.from({ length: 4 }, (_, i) => ({ ...passo, id: 1_041 + i, uuid: `p-${i}` }));
  const volumes = [];
  for (const novo of [...passos, eco]) {
    messages = [...messages, novo];
    const { itens } = feed(messages, [envio], []);
    const bolhas = itens.filter(item => item.kind === 'user');
    assert.equal(bolhas.length, 1);
    if (novo === eco) assert.equal(bolhas[0].payload.uuid, eco.uuid);
    else assert.equal(bolhas[0], previa);
    volumes.push(incrementalRenderItemsStats(incremental)?.reprocessedMessages);
  }
  assert.deepEqual(volumes, [2, 2, 2, 2, 2]);
  assert.equal(incrementalRenderItemsStats(incremental)?.totalMessages, messages.length);
});

test('o eco real substitui a prévia no mesmo lote, antes de o efeito limpar o store', () => {
  const feed = criaFeedComEco(createIncrementalRenderItems());
  const passo = evento('tool__Bash');
  feed([passo], [envio], []);
  const messages = [passo, eco];
  for (const pendentes of [[envio], []]) {
    const bolhas = feed(messages, pendentes, []).itens.filter(item => item.kind === 'user');
    assert.deepEqual(bolhas.map(item => item.payload.uuid), ['real']);
  }
});

test('o mesmo envio conserva o item da bolha enquanto chegam passos', () => {
  const feed = criaFeedComEco(createIncrementalRenderItems());
  const [previa] = feed([], [envio], []).itens;
  assert.equal(feed([evento('tool__Bash')], [envio], []).itens.at(-1), previa);
});

test('um recibo da fila cobre só um de dois envios iguais, mesmo após a baixa no store', () => {
  const feed = criaFeedComEco(createIncrementalRenderItems());
  const segundo = { ...envio, id: 'eco-2', emMs: envio.emMs + 1 };
  const fila: MessagePayload = { ...eco, kind: 'queued', uuid: '', message: null, content: envio.texto };
  const messages = [fila];
  const [, outra] = feed([], [envio, segundo], []).itens;
  for (const pendentes of [[envio, segundo], [segundo]]) {
    const { itens } = feed(messages, pendentes, []);
    assert.equal(itens.length, 2);
    assert.ok(itens[0].kind === 'user' && itens[0].enfileirada);
    assert.equal(itens[1], outra);
  }
});

test('texto e anexo seguem o gesto e só muda a bolha que passa a rede ou incerta', () => {
  const feed = criaFeedComEco(createIncrementalRenderItems());
  const foto = {
    id: 'anexo-1', emMs: envio.emMs - 1, nome: 'foto.jpg', legenda: '', especie: 'image' as const,
    url: 'blob:foto', arquivoServidor: null, confirmadoEmMs: null,
  };
  const [anexo, normal] = feed([], [envio], [foto]).itens;
  assert.ok(anexo.kind === 'user' && anexo.payload.uuid === 'cc-otimista-anexo-1');
  assert.ok(normal.kind === 'user' && normal.payload.uuid === 'cc-otimista-eco-1');
  const enviada = { ...foto, arquivoServidor: '123-foto.jpg', confirmadoEmMs: 2_000 };
  const [confirmada, rede] = feed([], [{ ...envio, aguardandoRede: true }], [enviada]).itens;
  assert.equal(confirmada, anexo);
  assert.ok(rede.kind === 'user' && rede.payload.uuid === 'cc-rede-eco-1');
  const recibo = { ...eco, message: { ...eco.message!, content: '/uploads/123-foto.jpg' } };
  const { itens } = feed([recibo], [{ ...envio, incerta: true }], [enviada]);
  assert.deepEqual(itens.filter(i => i.kind === 'user').map(i => i.payload.uuid), ['real', 'cc-incerta-eco-1']);
});
