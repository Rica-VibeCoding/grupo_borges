// Vinha dentro de `estimativa.test.ts`, que saiu junto com a estimativa por
// item em 30/07 (o virtualizador passou a usar altura constante — ver
// ALTURA_ITEM em `feed.tsx`). A identidade de item continua valendo por conta
// própria: é ela que faz o virtualizador reconhecer o mesmo item entre flushes,
// e sem isso a medição de cada item é jogada fora a cada chegada.

import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';

import { Virtualizer } from '@tanstack/react-virtual';
import { capturaAncora, scrollTopParaAncora } from './ancora.ts';
import { chaveDe, janelaDoFeed } from './chave.ts';
import { modoDeSeguir } from './seguir-o-fim.ts';
import type { ItemDoFeed } from './grupo-ferramentas.ts';

function payload(id: number): MessagePayload {
  return {
    id,
    kind: 'user',
    uuid: `uuid-${id}`,
    parent_uuid: null,
    session_id: 'sessao',
    is_sidechain: false,
    user_type: 'external',
    timestamp: '2026-07-30T12:00:00Z',
    created_at: 0,
    message: { role: 'user', content: [] },
  };
}

function fala(texto: string, id = 1): ItemDoFeed {
  return { kind: 'user', payload: payload(id), text: texto };
}

describe('chave — identidade estável', () => {
  it('item com payload usa o uuid, não o índice', () => {
    assert.equal(chaveDe(fala('a', 42)), 'uuid-42');
  });

  it('as formas sem payload têm chave natural própria', () => {
    assert.equal(
      chaveDe({ kind: 'sidechain-group', rootUuid: 'r1', count: 1, durMs: null, parentUuids: [] }),
      'sg-r1',
    );
    assert.equal(
      chaveDe({ kind: 'sidechain-cluster', groups: [], subagentCount: 0, totalDurMs: null }),
      'sc-sem-raiz',
    );
  });

  it('o grupo de ferramentas ancora no primeiro membro — a run só cresce para a direita', () => {
    assert.equal(
      chaveDe({
        kind: 'grupo-ferramentas',
        itens: [
          {
            kind: 'assistant',
            payload: payload(7),
            parts: [{ type: 'tool_use', id: 't1', name: 'Bash', input: {} }],
          },
        ],
      }),
      'gf-uuid-7',
    );
  });

  it('itens distintos não colidem — chave repetida faria o virtualizador reusar medida errada', () => {
    const chaves = [fala('a', 1), fala('b', 2), fala('c', 3)].map(chaveDe);
    assert.equal(new Set(chaves).size, chaves.length);
  });
});

it('preserva a chave e o deslocamento do grupo mesmo fora da janela virtual antiga', () => {
  const passo = (id: number) => ({ kind: 'assistant' as const, payload: payload(id), parts: [] });
  const grupo = (...ids: number[]): ItemDoFeed => ({ kind: 'grupo-ferramentas', itens: ids.map(passo) });
  const falas = (n: number) => Array.from({ length: n }, (_, i) => fala('texto', i + 10));
  const cauda = falas(40);
  const anteriores = falas(200).slice(40);
  const inicial = janelaDoFeed([grupo(3, 4), ...cauda], []);
  const cheia = janelaDoFeed([...anteriores, grupo(1, 2, 3, 4), ...cauda], inicial.chaves);
  const viewport = { clientHeight: 320, scrollHeight: cheia.chaves.length * 44 } as HTMLElement;
  let aoRolar: (offset: number, rolando: boolean) => void = () => {};
  const opcoes = {
    getScrollElement: () => viewport,
    initialRect: { height: 320, width: 390 }, initialOffset: 13,
    estimateSize: () => 44,
    scrollToFn: (offset: number) => aoRolar(offset, false),
    observeElementRect: () => {},
    observeElementOffset: (_: unknown, cb: typeof aoRolar) => { aoRolar = cb; },
  };
  const v = new Virtualizer({ ...opcoes, ...inicial.opcoes });
  v._willUpdate();
  const faixas = () => v.getVirtualItems().map(({ key, start, end }) => ({ chave: String(key), start, end }));
  const primeira = capturaAncora(faixas(), v.scrollOffset!)!;
  assert.deepEqual(primeira, { chave: 'gf-uuid-3', deslocamento: -13 });
  v.setOptions({ ...opcoes, ...cheia.opcoes });
  v._willUpdate();
  assert.equal(scrollTopParaAncora(primeira, faixas(), v.scrollOffset!), null);
  assert.deepEqual(capturaAncora(faixas(), v.scrollOffset!), primeira);
  assert.equal(cheia.antepostas, anteriores.length);
  const live = janelaDoFeed([...anteriores, grupo(1, 2, 3, 4), ...cauda, fala('nova', 999)], cheia.chaves);
  assert.equal(live.chaves[anteriores.length], primeira.chave);
  assert.equal(live.antepostas, 0);
  assert.equal(live.opcoes.anchorTo, 'start');
});

it('colado no fim, o virtualizador deixa o crescimento da última fala para a mola', () => {
  const itens = Array.from({ length: 20 }, (_, i) => fala('texto', i));
  itens[19] = { kind: 'assistant', payload: payload(19), parts: [{ type: 'text', text: 'oi' }] };
  const padding = 96;
  const viewport = { clientHeight: 320, scrollHeight: itens.length * 44 + padding } as HTMLElement;
  const fim = viewport.scrollHeight - viewport.clientHeight;
  const escritas: number[] = [];
  const v = new Virtualizer({
    ...janelaDoFeed(itens, []).opcoes,
    getScrollElement: () => viewport,
    initialRect: { height: viewport.clientHeight, width: 390 }, initialOffset: fim,
    estimateSize: () => 44,
    scrollToFn: (offset, { adjustments = 0 }) => { escritas.push(offset + adjustments); },
    observeElementRect: () => {}, observeElementOffset: () => {},
  });
  v._willUpdate();
  v.getVirtualItems();
  escritas.length = 0;
  v.resizeItem(19, 64);
  assert.deepEqual(escritas, []);
  assert.equal(v.scrollOffset, fim);
  const distancia = v.getTotalSize() + padding - viewport.clientHeight - v.scrollOffset!;
  assert.equal(distancia, 20);
  assert.equal(modoDeSeguir({ distancia, clientHeight: 320, reduzido: false, assentando: false }), 'mola');
});

for (const colado of [true, false]) {
  it(`o render da inserção já inclui a âncora ${colado ? 'no fim' : 'durante a leitura'}`, () => {
    const itens = Array.from({ length: 300 }, (_, i) => fala('texto', i));
    const inicial = janelaDoFeed(itens.slice(-40), []);
    const cheia = janelaDoFeed(itens, inicial.chaves);
    const viewport = {} as HTMLElement;
    const opcoes = {
      getScrollElement: () => viewport,
      initialRect: { height: 320, width: 390 },
      initialOffset: colado ? 40 * 44 + 96 - 320 : 11 * 44 + 13,
      estimateSize: () => 44, overscan: 6,
      scrollToFn: () => {}, observeElementRect: () => {}, observeElementOffset: () => {},
    };
    const v = new Virtualizer({ ...opcoes, ...inicial.opcoes });
    v._willUpdate();
    const visiveis = () => v.getVirtualItems().filter(item => item.end > v.scrollOffset!);
    const antes = visiveis().map(item => item.key);
    v.setOptions({ ...opcoes, ...cheia.opcoes });
    // Ainda no render, antes de _willUpdate, scrollToOffset ou outro evento.
    assert.deepEqual(visiveis().map(item => item.key), antes);
    v._willUpdate();
    v.setOptions({ ...opcoes, ...janelaDoFeed(itens, cheia.chaves).opcoes });
    assert.equal(v.options.anchorTo, 'start');
    const offset = v.scrollOffset;
    v.resizeItem(itens.length - 1, 64);
    assert.equal(v.scrollOffset, offset);
  });
}
