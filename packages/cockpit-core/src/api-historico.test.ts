import assert from 'node:assert/strict';
import { afterEach, describe, it } from 'node:test';

import { ErroDeCursor, fetchConversaLeitura, fetchConversas, fetchConversasPagina, mesclaConversaAtual, type Conversa, type ConversasResponse } from './api.ts';

const fetchOriginal = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = fetchOriginal;
});

const conversa = (n: number, campos: Partial<Conversa> = {}): Conversa => ({
  id: `c${n}`,
  titulo: `Conversa ${n}`,
  titulo_origem: 'ai',
  nota: null,
  atualizada_em: 10_000 - n,
  iniciada_em: null,
  turnos: 3,
  bytes: 100,
  estrela: false,
  concluida: false,
  atual: false,
  bloqueada: false,
  bloqueada_por: null,
  pendencia: null,
  ...campos,
});
const resposta = (conversas: Conversa[], conversa_atual?: Conversa | null): ConversasResponse => ({
  suportado: true,
  conversas,
  escondidas_curtas: 0,
  proximo_cursor: null,
  ...(conversa_atual === undefined ? {} : { conversa_atual }),
});
const json = (corpo: unknown, status = 200) => new Response(JSON.stringify(corpo), { status, headers: { 'Content-Type': 'application/json' } });
const ids = (r: ConversasResponse) => r.conversas.map((c) => `${c.id}${c.atual ? '*' : ''}`);

describe('mesclaConversaAtual (o envelope antigo para quem lê a lista inteira)', () => {
  it('a de agora fora da página entra marcada, na ordem de atualização', () => {
    const r = mesclaConversaAtual(resposta([conversa(0), conversa(1), conversa(3)], conversa(2)));
    assert.deepEqual(ids(r), ['c0', 'c1', 'c2*', 'c3']);
  });

  it('mais velha que a página inteira vai para o fim', () => {
    assert.deepEqual(ids(mesclaConversaAtual(resposta([conversa(0), conversa(1)], conversa(50)))), ['c0', 'c1', 'c50*']);
  });

  it('já na página: só marca, sem repetir', () => {
    const r = mesclaConversaAtual(resposta([conversa(0), conversa(1)], conversa(1)));
    assert.deepEqual(ids(r), ['c0', 'c1*']);
  });

  it('catálogo vazio (indexando) ainda mostra a de agora', () => {
    assert.deepEqual(ids(mesclaConversaAtual({ ...resposta([], conversa(7)), indexando: true })), ['c7*']);
  });

  it('null ou ausente: nada muda', () => {
    const r = resposta([conversa(0)], null);
    assert.equal(mesclaConversaAtual(r), r);
    const antiga = resposta([conversa(0, { atual: true })]);
    assert.equal(mesclaConversaAtual(antiga), antiga);
  });

  it('fetchConversas devolve a lista já com a de agora dentro', async () => {
    globalThis.fetch = async () => json(resposta([conversa(0)], conversa(40)));
    const r = await fetchConversas('ze');
    assert.equal(r.conversas.find((c) => c.atual)?.id, 'c40');
  });
});

describe('recusa de cursor nas rotas paginadas', () => {
  it('409 "a lista mudou" vira ErroDeCursor, com o texto do servidor', async () => {
    globalThis.fetch = async () => json({ detail: 'A lista mudou; reinicie a paginação' }, 409);
    await assert.rejects(fetchConversasPagina('ze', { cursor: 'k1' }), (e: unknown) => {
      assert.ok(e instanceof ErroDeCursor);
      assert.match((e as Error).message, /A lista mudou/);
      return true;
    });
  });

  it('400 com cursor mandado (inválido ou vencido) vira ErroDeCursor', async () => {
    globalThis.fetch = async () => json({ detail: 'cursor inválido' }, 400);
    await assert.rejects(fetchConversasPagina('ze', { cursor: 'k1' }), ErroDeCursor);
  });

  it('400 sem cursor e sem falar de cursor é erro comum', async () => {
    globalThis.fetch = async () => json({ detail: 'filtro desconhecido' }, 400);
    await assert.rejects(fetchConversasPagina('ze', {}), (e: unknown) => e instanceof Error && !(e instanceof ErroDeCursor));
  });

  it('409 "conversa indisponível" na leitura também recomeça', async () => {
    globalThis.fetch = async () => json({ detail: 'Conversa indisponível; reinicie a leitura' }, 409);
    await assert.rejects(fetchConversaLeitura('ze', 'c1', undefined, { cursor: 'm1' }), ErroDeCursor);
  });

  it('500 continua erro comum, para o Tentar de novo refazer o mesmo cursor', async () => {
    globalThis.fetch = async () => json({ detail: 'falhou' }, 500);
    await assert.rejects(fetchConversasPagina('ze', { cursor: 'k1' }), (e: unknown) => e instanceof Error && !(e instanceof ErroDeCursor));
  });
});
