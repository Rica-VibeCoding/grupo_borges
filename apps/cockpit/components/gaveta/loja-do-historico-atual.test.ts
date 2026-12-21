/**
 * A conversa de agora vem à parte da página (`conversa_atual`): não conta no
 * limite de 20 nem no cursor, chega mesmo fora da 1ª página e durante a
 * indexação, e é a fonte do cartão "Em uso agora" — nunca uma linha a mais.
 */
import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';

import { type Conversa, type ConversasResponse, type PedidoDeConversas } from '@grupo_borges/cockpit-core/api';

import { LojaDoHistorico } from './loja-do-historico.ts';
import { atualDaBase, linhasDaVista } from './paginas-do-historico.ts';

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
const lote = (de: number, n = 20) => Array.from({ length: n }, (_, i) => conversa(de + i));
const resposta = (conversas: Conversa[], proximo_cursor: string | null, extra: Partial<ConversasResponse> = {}): ConversasResponse => ({
  suportado: true,
  conversas,
  escondidas_curtas: 0,
  proximo_cursor,
  indexando: false,
  ...extra,
});

type Chamada = { pedido: PedidoDeConversas; responde: (r: ConversasResponse) => Promise<void> };
const vez = () => new Promise<void>((r) => setImmediate(r));

function monta() {
  const chamadas: Chamada[] = [];
  const rede = (_slug: string, pedido: PedidoDeConversas, signal: AbortSignal) =>
    new Promise<ConversasResponse>((resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      chamadas.push({
        pedido,
        responde: async (r) => {
          resolve(r);
          await vez();
        },
      });
    });
  return { loja: new LojaDoHistorico(rede, () => 1_000), chamadas };
}
const ids = (l: readonly Conversa[]) => l.map((c) => c.id);

describe('conversa de agora na loja do histórico', () => {
  beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
  afterEach(() => mock.timers.reset());

  it('fora das 20 primeiras: vem à parte e não entra nas linhas nem conta no cursor', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1', { conversa_atual: conversa(57, { atual: true }) }));
    const e = loja.entrada(chave)!;
    assert.equal(atualDaBase(e)?.id, 'c57');
    assert.equal(e.itens.length, 20);
    assert.equal(e.proximo, 'k1');
    // A página onde ela mora traz a linha: a tela não a mostra duas vezes.
    loja.carregaMais(chave);
    loja.carregaMais(chave);
    await chamadas[1].responde(resposta(lote(20), 'k2'));
    loja.carregaMais(chave);
    await chamadas[2].responde(resposta(lote(40), null));
    const linhas = linhasDaVista(loja.entrada(chave)!.itens, 'todas', atualDaBase(loja.entrada(chave))?.id ?? null);
    assert.equal(linhas.length, 59);
    assert.equal(linhas.some((c) => c.id === 'c57'), false);
    assert.equal(new Set(ids(linhas)).size, linhas.length);
  });

  it('catálogo vazio, ainda indexando: o cartão já tem a de agora', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta([], null, { indexando: true, conversa_atual: conversa(3, { atual: true }) }));
    const e = loja.entrada(chave)!;
    assert.equal(e.indexando, true);
    assert.equal(e.itens.length, 0);
    assert.equal(atualDaBase(e)?.id, 'c3');
  });

  it('null diz que não há conversa em uso, mesmo com marca velha na página', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta([conversa(0, { atual: true })], null, { conversa_atual: null }));
    assert.equal(atualDaBase(loja.entrada(chave)), null);
  });

  it('API antiga (sem conversa_atual) segue pela marca da página', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta([conversa(0), conversa(1, { atual: true })], null));
    assert.equal(atualDaBase(loja.entrada(chave))?.id, 'c1');
    assert.deepEqual(ids(linhasDaVista(loja.entrada(chave)!.itens, 'todas', 'c1')), ['c0']);
  });

  it('mudar (⭐, renomear) e excluir a de agora valem no cartão sem esperar releitura', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1', { conversa_atual: conversa(57, { atual: true }) }));
    loja.muda('ze', conversa(57, { atual: true, titulo: 'Novo nome', estrela: true }));
    assert.equal(atualDaBase(loja.entrada(chave))?.titulo, 'Novo nome');
    loja.tira('ze', 'c57');
    assert.equal(atualDaBase(loja.entrada(chave)), null);
    assert.equal(loja.entrada(chave)?.itens.length, 20);
  });
});
