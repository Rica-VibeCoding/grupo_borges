import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';

import { ErroDeCursor, type Conversa, type ConversasResponse, type PedidoDeConversas } from '@grupo_borges/cockpit-core/api';

import { ESPERA_DA_INDEXACAO_MS, LojaDoHistorico, VOLTAS_DA_INDEXACAO } from './loja-do-historico.ts';
import { chaveDoHistorico } from './paginas-do-historico.ts';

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
/** 20 conversas a partir de `de`, na ordem do servidor (mais nova primeiro). */
const lote = (de: number, n = 20) => Array.from({ length: n }, (_, i) => conversa(de + i));
const resposta = (conversas: Conversa[], proximo_cursor: string | null | undefined, extra: Partial<ConversasResponse> = {}): ConversasResponse => ({
  suportado: true,
  conversas,
  escondidas_curtas: 2,
  ...(proximo_cursor === undefined ? {} : { proximo_cursor }),
  indexando: false,
  ...extra,
});

type Chamada = { slug: string; pedido: PedidoDeConversas; signal: AbortSignal; responde: (r: ConversasResponse) => Promise<void>; falha: (e: Error) => Promise<void> };
const vez = () => new Promise<void>((r) => setImmediate(r));

function redeFalsa() {
  const chamadas: Chamada[] = [];
  const rede = (slug: string, pedido: PedidoDeConversas, signal: AbortSignal) =>
    new Promise<ConversasResponse>((resolve, reject) => {
      // Como o fetch: sinal cortado rejeita com o motivo do corte.
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      chamadas.push({
        slug,
        pedido,
        signal,
        responde: async (r) => {
          resolve(r);
          await vez();
        },
        falha: async (e) => {
          reject(e);
          await vez();
        },
      });
    });
  return { rede, chamadas };
}

const ids = (l?: readonly Conversa[]) => (l ?? []).map((c) => c.id);

describe('loja do histórico', () => {
  let relogio = 1_000;
  beforeEach(() => {
    relogio = 1_000;
    mock.timers.enable({ apis: ['setTimeout'] });
  });
  afterEach(() => mock.timers.reset());

  function monta() {
    const { rede, chamadas } = redeFalsa();
    const loja = new LojaDoHistorico(rede, () => relogio);
    return { loja, chamadas };
  }

  it('pagina em lotes de 20 pelo cursor, sem repetir, até o fim', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    assert.equal(loja.entrada(chave)?.ida, 'primeira');
    assert.equal(chamadas[0].pedido.cursor, null);
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    assert.equal(loja.entrada(chave)?.itens.length, 20);

    loja.carregaMais(chave);
    loja.carregaMais(chave); // segunda vez com a primeira em voo: não sai outra ida
    assert.equal(chamadas.length, 2);
    assert.equal(chamadas[1].pedido.cursor, 'k1');
    // O servidor repete duas da página anterior na emenda: não aparecem duas vezes.
    await chamadas[1].responde(resposta([conversa(18), conversa(19), ...lote(20)], 'k2'));
    loja.carregaMais(chave);
    await chamadas[2].responde(resposta(lote(40, 7), null));

    const e = loja.entrada(chave);
    assert.equal(e?.itens.length, 47);
    assert.equal(new Set(ids(e?.itens)).size, 47);
    assert.equal(e?.fim, true);
    assert.equal(e?.paginas, 3);
    loja.carregaMais(chave);
    assert.equal(chamadas.length, 3, 'no fim não pede mais nada');
  });

  it('filtro e busca vão ao servidor, cada um na sua entrada, sem misturar agente', async () => {
    const { loja, chamadas } = monta();
    const estrela = loja.garante('ze', 'estrela', '  Deploy ');
    const outroAgente = loja.garante('ana', 'estrela', 'deploy');
    assert.deepEqual(chamadas[0].pedido, { filtro: 'estrela', q: 'Deploy', cursor: null });
    assert.equal(chamadas[1].slug, 'ana');
    await chamadas[1].responde(resposta([conversa(99, { estrela: true })], null));
    assert.equal(loja.entrada(estrela)?.lida, false, 'resposta de outro agente não entra');
    assert.deepEqual(ids(loja.entrada(outroAgente)?.itens), ['c99']);
  });

  it('resposta atrasada de uma busca antiga fica na entrada dela, nunca na nova', async () => {
    const { loja, chamadas } = monta();
    const a = loja.garante('ze', 'todas', 'a');
    const ab = loja.garante('ze', 'todas', 'ab');
    await chamadas[1].responde(resposta([conversa(2)], null));
    await chamadas[0].responde(resposta([conversa(1)], null));
    assert.deepEqual(ids(loja.entrada(ab)?.itens), ['c2']);
    assert.deepEqual(ids(loja.entrada(a)?.itens), ['c1']);
  });

  it('reabrir mostra o cache sem ir à rede; passado o frescor, relê sem esvaziar', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    loja.garante('ze', 'todas', '');
    assert.equal(chamadas.length, 1);
    relogio += 31_000;
    loja.garante('ze', 'todas', '');
    assert.equal(chamadas.length, 2);
    const durante = loja.entrada(chave);
    assert.equal(durante?.lida, true);
    assert.equal(durante?.itens.length, 20, 'revalidar não volta ao esqueleto');
  });

  it('revalidar com várias páginas mantém as de baixo e o cursor delas', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    loja.carregaMais(chave);
    await chamadas[1].responde(resposta(lote(20), 'k2'));
    relogio += 31_000;
    loja.garante('ze', 'todas', '');
    const nova = conversa(-1);
    await chamadas[2].responde(resposta([nova, ...lote(0, 19)], 'k1-novo'));
    const e = loja.entrada(chave);
    assert.equal(ids(e?.itens)[0], 'c-1');
    assert.equal(e?.itens.length, 41);
    assert.equal(e?.proximo, 'k2');
  });

  it('invalidar mata a ida em voo: a resposta dela não entra', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    const desliga = loja.assina(chave, () => {});
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    loja.carregaMais(chave);
    loja.invalida('ze');
    assert.equal(chamadas[1].signal.aborted, true);
    assert.equal(chamadas.length, 3, 'quem está na tela relê já');
    await chamadas[1].responde(resposta(lote(20), 'k2'));
    assert.equal(loja.entrada(chave)?.itens.length, 20, 'página velha descartada');
    await chamadas[2].responde(resposta(lote(0), 'k1'));
    assert.equal(loja.entrada(chave)?.velha, false);
    desliga();
  });

  it('⭐ e Concluída mudam as listas já lidas no ato e as deixam para reler', async () => {
    const { loja, chamadas } = monta();
    const todas = loja.garante('ze', 'todas', '');
    const concluidas = loja.garante('ze', 'concluidas', '');
    await chamadas[0].responde(resposta(lote(0, 5), null));
    await chamadas[1].responde(resposta([conversa(50, { concluida: true })], null));
    loja.muda('ze', { ...conversa(1), concluida: true });
    assert.deepEqual(ids(loja.entrada(todas)?.itens), ['c0', 'c2', 'c3', 'c4']);
    assert.deepEqual(ids(loja.entrada(concluidas)?.itens), ['c1', 'c50']);
    assert.equal(loja.entrada(todas)?.velha, true);
    loja.tira('ze', 'c1');
    assert.deepEqual(ids(loja.entrada(concluidas)?.itens), ['c50']);
    loja.garante('ze', 'todas', '');
    assert.equal(chamadas.length, 3, 'a velha relê quando reaparece');
  });

  it('falha no lote mantém a lista e o cursor; Tentar de novo refaz o mesmo lote', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    loja.carregaMais(chave);
    await chamadas[1].falha(new Error('HTTP 502'));
    const e = loja.entrada(chave);
    assert.deepEqual(e?.falha, { onde: 'mais', motivo: 'HTTP 502', cursor: false });
    assert.equal(e?.itens.length, 20);
    loja.carregaMais(chave);
    assert.equal(chamadas.length, 2, 'com falha na tela, o automático não insiste');
    loja.tentaDeNovo(chave);
    assert.equal(chamadas[2].pedido.cursor, 'k1');
    await chamadas[2].responde(resposta(lote(20, 3), null));
    assert.equal(loja.entrada(chave)?.itens.length, 23);
    assert.equal(loja.entrada(chave)?.falha, null);
  });

  it('falha na primeira ida é explícita e se refaz pelo toque', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].falha(new Error('HTTP 500'));
    assert.equal(loja.entrada(chave)?.lida, false);
    assert.equal(loja.entrada(chave)?.falha?.onde, 'primeira');
    loja.tentaDeNovo(chave);
    await chamadas[1].responde(resposta(lote(0, 2), null));
    assert.equal(loja.entrada(chave)?.lida, true);
  });

  it('ida sem resposta não fica carregando para sempre: o teto vira falha dita', async () => {
    const { loja } = monta();
    const chave = loja.garante('ze', 'todas', '');
    mock.timers.tick(15_000);
    await vez();
    const e = loja.entrada(chave);
    assert.equal(e?.ida, null);
    assert.equal(e?.falha?.onde, 'primeira');
    assert.match(e?.falha?.motivo ?? '', /não respondeu em 15 s/);
  });

  it('cursor recusado (410) ou repetido para a leitura; recarregar recomeça mantendo as linhas', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0), 'k1'));
    loja.carregaMais(chave);
    await chamadas[1].responde(resposta(lote(20), 'k1')); // devolveu o mesmo cursor
    let e = loja.entrada(chave);
    assert.equal(e?.falha?.cursor, true);
    assert.equal(e?.proximo, null);
    assert.equal(e?.itens.length, 40);
    loja.carregaMais(chave);
    assert.equal(chamadas.length, 2, 'não gira no cursor repetido');

    loja.tentaDeNovo(chave);
    assert.equal(chamadas[2].pedido.cursor, null, 'recomeça do início');
    await chamadas[2].responde(resposta(lote(0), 'n1'));
    e = loja.entrada(chave);
    assert.equal(e?.itens.length, 40, 'as linhas da tela ficam');
    assert.equal(e?.proximo, 'n1');

    // 409 no meio: recomeça sozinho UMA vez, mantendo as linhas; de novo, para.
    loja.carregaMais(chave);
    await chamadas[3].falha(new ErroDeCursor('A lista mudou; reinicie a paginação'));
    assert.equal(loja.entrada(chave)?.falha, null);
    assert.equal(chamadas[4].pedido.cursor, null, 'recomeço automático');
    await chamadas[4].responde(resposta(lote(0), 'n2'));
    assert.equal(loja.entrada(chave)?.itens.length, 40);
    loja.carregaMais(chave);
    await chamadas[5].falha(new ErroDeCursor('cursor expirado'));
    assert.equal(loja.entrada(chave)?.falha?.cursor, true);
    assert.equal(chamadas.length, 6, 'não retenta cursor recusado em laço');
  });

  it('API antiga (sem proximo_cursor) é o fim numa ida só', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    await chamadas[0].responde(resposta(lote(0, 137), undefined));
    assert.equal(loja.entrada(chave)?.fim, true);
    assert.equal(loja.entrada(chave)?.escondidasCurtas, 2);
  });

  it('indexando: relê sozinho com intervalo e para depois de algumas voltas, à espera do toque', async () => {
    const { loja, chamadas } = monta();
    const chave = loja.garante('ze', 'todas', '');
    const desliga = loja.assina(chave, () => {});
    await chamadas[0].responde(resposta(lote(0, 3), null, { indexando: true }));
    assert.equal(loja.entrada(chave)?.indexando, true);
    for (let i = 1; i < VOLTAS_DA_INDEXACAO; i++) {
      mock.timers.tick(ESPERA_DA_INDEXACAO_MS);
      assert.equal(chamadas.length, i + 1);
      await chamadas[i].responde(resposta(lote(0, 3 + i), null, { indexando: true }));
    }
    assert.equal(loja.entrada(chave)?.indexacaoParada, true);
    mock.timers.tick(ESPERA_DA_INDEXACAO_MS * 4);
    assert.equal(chamadas.length, VOLTAS_DA_INDEXACAO, 'parou de reler sozinho');
    loja.tentaDeNovo(chave);
    await chamadas.at(-1)?.responde(resposta(lote(0, 20), null));
    assert.equal(loja.entrada(chave)?.indexando, false);
    desliga();
  });

  it('guarda a posição por chave', () => {
    const { loja } = monta();
    const chave = chaveDoHistorico('ze', 'estrela', '');
    loja.guardaPosicao(chave, { topo: 480, ancora: 'c12', deslocamento: -8 });
    assert.deepEqual(loja.posicao(chave), { topo: 480, ancora: 'c12', deslocamento: -8 });
    assert.equal(loja.posicao(chaveDoHistorico('ze', 'todas', '')), undefined);
  });
});
