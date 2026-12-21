/**
 * O gatilho com a loja de verdade, a rede falsa e um IntersectionObserver
 * falso que só relata quando o teste manda — a mesma ordem assíncrona do
 * navegador: o lote chega e `pode` volta a true ANTES de o observador contar
 * que o marcador foi empurrado para longe. Reproduz a sequência que o Canário
 * mediu (uma rolagem, 7 páginas; um Enter no botão, 2 páginas).
 */
import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';

import type { Conversa, ConversasResponse, LeituraDaConversa, MensagemDaLeitura, PedidoDeConversas, PedidoDePagina } from '@grupo_borges/cockpit-core/api';

import { GatilhoDoLote, type EntradaDaVista } from './gatilho-do-lote.ts';
import { LojaDaLeitura } from './loja-da-leitura.ts';
import { LojaDoHistorico } from './loja-do-historico.ts';
import { estadoDoLote } from './paginas-do-historico.ts';

const vez = () => new Promise<void>((r) => setImmediate(r));

/** O observador falso: guarda o retorno de chamada; `relata` é o quadro em que o navegador mede. */
function vistaFalsa() {
  const vivos: { aoMudar: (e: readonly EntradaDaVista[]) => void; ligado: boolean }[] = [];
  const cria = (aoMudar: (e: readonly EntradaDaVista[]) => void) => {
    const o = { aoMudar, ligado: false };
    vivos.push(o);
    return { observe: () => void (o.ligado = true), disconnect: () => void (o.ligado = false) };
  };
  const relata = (...estados: boolean[]) => {
    for (const o of vivos) if (o.ligado) o.aoMudar(estados.map((isIntersecting) => ({ isIntersecting })));
  };
  return { cria, relata, vivos };
}

const conversa = (n: number): Conversa => ({
  id: `c${n}`, titulo: `Conversa ${n}`, titulo_origem: 'ai', nota: null, atualizada_em: 10_000 - n, iniciada_em: null,
  turnos: 3, bytes: 100, estrela: false, concluida: false, atual: false, bloqueada: false, bloqueada_por: null, pendencia: null,
});
const pagina = (k: number, proximo_cursor: string | null): ConversasResponse => ({
  suportado: true, conversas: Array.from({ length: 20 }, (_, i) => conversa(k * 20 + i)), escondidas_curtas: 0, proximo_cursor, indexando: false,
});

function listaDe7Paginas() {
  const pedidos: { cursor: string | null; responde: () => Promise<void> }[] = [];
  const rede = (_slug: string, pedido: PedidoDeConversas, signal: AbortSignal) =>
    new Promise<ConversasResponse>((resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      const k = pedido.cursor ? Number(pedido.cursor.slice(1)) : 0;
      pedidos.push({ cursor: pedido.cursor ?? null, responde: async () => (resolve(pagina(k, k < 6 ? `k${k + 1}` : null)), await vez()) });
    });
  const loja = new LojaDoHistorico(rede, () => 1_000);
  const chave = loja.garante('ze', 'todas', '');
  const vista = vistaFalsa();
  // Como a lista: pode só no estado 'mais' e com a lista não congelada.
  const congelada = { agora: false };
  const le = () => {
    const e = loja.entrada(chave);
    return { pode: !!e && estadoDoLote(e, 'mais', 'revalida') === 'mais' && !congelada.agora, aoVer: () => loja.carregaMais(chave) };
  };
  const gatilho = new GatilhoDoLote(vista.cria, le);
  return { loja, chave, pedidos, vista, gatilho, congelada };
}

describe('gatilho do lote (sequência do navegador)', () => {
  beforeEach(() => mock.timers.enable({ apis: ['setTimeout'] }));
  afterEach(() => mock.timers.reset());

  it('uma rolagem até o fim pede UM lote, mesmo com a observação velha dizendo "à vista"', async () => {
    const { pedidos, vista, gatilho } = listaDe7Paginas();
    await pedidos[0].responde();
    gatilho.observa({} as Element);
    vista.relata(false); // abriu no topo: marcador fora
    vista.relata(true); // a mão rolou até o fim
    assert.equal(pedidos.length, 2);
    // O lote chega: `pode` volta a true. O observador ainda não mediu de novo —
    // a última notícia dele é "à vista". Era aqui que o efeito antigo encadeava.
    await pedidos[1].responde();
    await vez();
    assert.equal(pedidos.length, 2, 'pode voltar a true não é uma entrada');
    // Notícia atrasada do mesmo estado (entrada repetida): também não é entrada.
    vista.relata(true);
    assert.equal(pedidos.length, 2);
    // O quadro seguinte mede: as 20 linhas empurraram o marcador para longe.
    vista.relata(false);
    assert.equal(pedidos.length, 2, 'sem nova rolagem, a lista para aqui');
    // Rolou de novo até o fim: um lote, o segundo.
    vista.relata(true);
    assert.equal(pedidos.length, 3);
    assert.equal(pedidos[2].cursor, 'k2');
  });

  it('o botão pede um lote só, sem disparo automático junto, com o marcador à vista', async () => {
    const { loja, chave, pedidos, vista, gatilho } = listaDe7Paginas();
    await pedidos[0].responde();
    gatilho.observa({} as Element);
    vista.relata(true); // lista curta no celular: marcador à vista desde o começo → um lote
    await pedidos[1].responde();
    vista.relata(true, true); // relatos atrasados, ainda "à vista"
    loja.carregaMais(chave); // Enter no "Carregar mais conversas"
    assert.equal(pedidos.length, 3);
    await pedidos[2].responde();
    await vez();
    vista.relata(true);
    assert.equal(pedidos.length, 3, 'o botão não arma o gatilho');
  });

  it('entrada durante o lote em voo é gasta; não vira um segundo lote quando ele chega', async () => {
    const { pedidos, vista, gatilho } = listaDe7Paginas();
    await pedidos[0].responde();
    gatilho.observa({} as Element);
    vista.relata(false, true);
    assert.equal(pedidos.length, 2);
    vista.relata(false); // sobe e desce rápido enquanto o lote vem
    vista.relata(true);
    await pedidos[1].responde();
    await vez();
    assert.equal(pedidos.length, 2);
  });

  it('lista congelada (leitura aberta) não pede; fechar não pede sozinho', async () => {
    const { pedidos, vista, gatilho, congelada } = listaDe7Paginas();
    await pedidos[0].responde();
    gatilho.observa({} as Element);
    congelada.agora = true;
    vista.relata(true);
    congelada.agora = false;
    await vez();
    assert.equal(pedidos.length, 1);
    vista.relata(false, true);
    assert.equal(pedidos.length, 2);
  });

  it('marcador que remonta (outro elemento) é observado de novo; o mesmo não recomeça', async () => {
    const { pedidos, vista, gatilho } = listaDe7Paginas();
    await pedidos[0].responde();
    const el = {} as Element;
    gatilho.observa(el);
    gatilho.observa(el);
    assert.equal(vista.vivos.length, 1);
    gatilho.observa({} as Element);
    assert.equal(vista.vivos.length, 2);
    assert.equal(vista.vivos[0].ligado, false, 'o observador velho morre');
    gatilho.solta();
    vista.relata(true);
    assert.equal(pedidos.length, 1, 'solto, não pede');
  });

  it('leitura: abrir com o topo à vista não pede; cada subida pede um lote, com a âncora a cargo de `lotes`', async () => {
    const msgs = (de: number): MensagemDaLeitura[] => Array.from({ length: 20 }, (_, i) => ({ papel: 'agente', texto: `m${de + i}`, em: de + i, id: `m${de + i}` }));
    const pedidos: { pagina: PedidoDePagina; responde: (r: LeituraDaConversa) => Promise<void> }[] = [];
    const rede = (_s: string, _id: string, signal: AbortSignal, pagina: PedidoDePagina) =>
      new Promise<LeituraDaConversa>((resolve, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason), { once: true });
        pedidos.push({ pagina, responde: async (r) => (resolve(r), await vez()) });
      });
    const leitura = (mensagens: MensagemDaLeitura[], proximo_cursor: string | null): LeituraDaConversa => ({
      id: 'conv', titulo: 'Conversa', titulo_origem: 'ai', nota: null, estrela: false, concluida: false, turnos: 80,
      atualizada_em: 1, iniciada_em: null, mensagens, mais_antigas: proximo_cursor !== null, proximo_cursor,
    });
    const loja = new LojaDaLeitura(rede, () => 1_000);
    const chave = loja.garante('ze', 'conv', 1);
    await pedidos[0].responde(leitura(msgs(80), 'a1'));
    const vista = vistaFalsa();
    const le = () => {
      const e = loja.entrada(chave)!;
      const lote = estadoDoLote({ ...e, fim: e.proximo === null, paginas: e.lotes }, 'anteriores');
      return { pode: lote === 'mais' && !e.procuraParada, aoVer: () => loja.carregaAnteriores(chave) };
    };
    const gatilho = new GatilhoDoLote(vista.cria, le, true);
    gatilho.observa({} as Element);
    vista.relata(true);
    assert.equal(pedidos.length, 1, 'abriu com o topo à vista: não pede');
    vista.relata(false, true);
    assert.equal(pedidos.length, 2);
    await pedidos[1].responde(leitura(msgs(60), 'a2'));
    vista.relata(true);
    assert.equal(pedidos.length, 2, 'a observação velha não encadeia');
    assert.equal(loja.entrada(chave)?.lotes, 2);
    vista.relata(false, true);
    assert.equal(pedidos.length, 3);
  });
});
