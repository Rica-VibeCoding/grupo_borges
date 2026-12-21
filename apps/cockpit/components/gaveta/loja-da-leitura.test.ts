import assert from 'node:assert/strict';
import { afterEach, beforeEach, describe, it, mock } from 'node:test';

import { ErroDeCursor, type LeituraDaConversa, type MensagemDaLeitura, type PedidoDePagina } from '@grupo_borges/cockpit-core/api';

import { LojaDaLeitura, SALTOS_SEM_TEXTO } from './loja-da-leitura.ts';

/** Mensagens n..n+k-1, cronológicas; com id quando `comId`. */
const msgs = (de: number, k: number, comId = true): MensagemDaLeitura[] =>
  Array.from({ length: k }, (_, i) => ({ papel: (de + i) % 2 ? 'agente' : 'rica', texto: `Mensagem ${de + i}`, em: de + i, ...(comId ? { id: `m${de + i}` } : {}) }));

const leitura = (mensagens: MensagemDaLeitura[], proximo_cursor: string | null | undefined, mais_antigas = proximo_cursor !== null): LeituraDaConversa => ({
  id: 'conv',
  titulo: 'Conversa de teste',
  titulo_origem: 'ai',
  nota: null,
  estrela: false,
  concluida: false,
  turnos: 80,
  atualizada_em: 1,
  iniciada_em: null,
  mensagens,
  mais_antigas,
  ...(proximo_cursor === undefined ? {} : { proximo_cursor }),
});

type Chamada = { id: string; pagina: PedidoDePagina; signal: AbortSignal; responde: (r: LeituraDaConversa) => Promise<void>; falha: (e: Error) => Promise<void> };
const vez = () => new Promise<void>((r) => setImmediate(r));

function monta(relogio: { agora: number }) {
  const chamadas: Chamada[] = [];
  const rede = (_slug: string, id: string, signal: AbortSignal, pagina: PedidoDePagina) =>
    new Promise<LeituraDaConversa>((resolve, reject) => {
      signal.addEventListener('abort', () => reject(signal.reason), { once: true });
      chamadas.push({
        id,
        pagina,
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
  return { loja: new LojaDaLeitura(rede, () => relogio.agora), chamadas };
}
const textos = (l?: readonly MensagemDaLeitura[]) => (l ?? []).map((m) => m.em);

describe('loja da leitura', () => {
  const relogio = { agora: 1_000 };
  beforeEach(() => {
    relogio.agora = 1_000;
    mock.timers.enable({ apis: ['setTimeout'] });
  });
  afterEach(() => mock.timers.reset());

  it('abre nas 20 mais novas e sobe 20 de cada vez, em ordem, até o começo', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    assert.deepEqual(chamadas[0].pagina, { limite: 20, cursor: null });
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    loja.carregaAnteriores(chave); // em voo: não sai outra
    assert.equal(chamadas.length, 2);
    assert.equal(chamadas[1].pagina.cursor, 'a1');
    await chamadas[1].responde(leitura(msgs(20, 20), 'a2'));
    loja.carregaAnteriores(chave);
    await chamadas[2].responde(leitura(msgs(0, 20), null));

    const e = loja.entrada(chave);
    assert.deepEqual(textos(e?.mensagens), Array.from({ length: 60 }, (_, i) => i));
    assert.equal(e?.proximo, null);
    assert.equal(e?.lotes, 3);
    loja.carregaAnteriores(chave);
    assert.equal(chamadas.length, 3, 'no começo não pede mais');
  });

  it('lote que repete a emenda (conversa cresceu) não duplica, com ou sem id', async () => {
    for (const comId of [true, false]) {
      const { loja, chamadas } = monta(relogio);
      const chave = loja.garante('ze', 'conv', 1);
      await chamadas[0].responde(leitura(msgs(20, 20, comId), 'a1'));
      loja.carregaAnteriores(chave);
      await chamadas[1].responde(leitura(msgs(2, 20, comId), 'a2'));
      assert.deepEqual(textos(loja.entrada(chave)?.mensagens), Array.from({ length: 38 }, (_, i) => i + 2));
    }
  });

  it('reabrir a mesma conversa usa o que já foi lido; mudou, relê sem esqueleto', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].responde(leitura(msgs(20, 20), 'a2'));
    loja.garante('ze', 'conv', 1);
    assert.equal(chamadas.length, 2, 'mesma versão, dentro do frescor: nada');
    loja.garante('ze', 'conv', 2);
    assert.equal(loja.entrada(chave)?.lida, true);
    assert.equal(loja.entrada(chave)?.mensagens.length, 40);
    // Com id em comum, as novas entram no fim e as anteriores lidas ficam.
    await chamadas[2].responde(leitura(msgs(42, 20), 'b1'));
    const e = loja.entrada(chave);
    assert.deepEqual(textos(e?.mensagens), Array.from({ length: 42 }, (_, i) => i + 20));
    assert.equal(e?.proximo, 'a2');
  });

  it('falha ao subir mantém as mensagens; Tentar de novo refaz o mesmo cursor', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].falha(new Error('HTTP 503'));
    assert.deepEqual(loja.entrada(chave)?.falha, { onde: 'anteriores', motivo: 'HTTP 503', cursor: false });
    assert.equal(loja.entrada(chave)?.mensagens.length, 20);
    loja.carregaAnteriores(chave);
    assert.equal(chamadas.length, 2, 'com falha, não insiste sozinho');
    loja.tentaDeNovo(chave);
    assert.equal(chamadas[2].pagina.cursor, 'a1');
  });

  it('cursor recusado ou repetido para; recarregar volta às mais novas', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].falha(new ErroDeCursor('cursor expirado'));
    assert.equal(loja.entrada(chave)?.falha?.cursor, true);
    loja.tentaDeNovo(chave);
    assert.equal(chamadas[2].pagina.cursor, null);
    await chamadas[2].responde(leitura(msgs(45, 20), 'c1'));
    loja.carregaAnteriores(chave);
    await chamadas[3].responde(leitura(msgs(25, 20), 'c1'));
    assert.equal(loja.entrada(chave)?.falha?.cursor, true, 'cursor que volta igual não gira');
    assert.equal(loja.entrada(chave)?.proximo, null);
  });

  it('página vazia com cursor novo não é o começo: pula sozinha até achar texto', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].responde(leitura([], 'v1', true));
    let e = loja.entrada(chave);
    assert.equal(chamadas.length, 3, 'seguiu sozinha para a anterior');
    assert.equal(chamadas[2].pagina.cursor, 'v1');
    assert.equal(e?.ida, 'anteriores');
    assert.equal(e?.pulados, 1);
    assert.notEqual(e?.proximo, null, 'nunca "começo" com cursor na mão');
    await chamadas[2].responde(leitura([], 'v2', true));
    await chamadas[3].responde(leitura(msgs(20, 20), 'a2'));
    e = loja.entrada(chave);
    assert.deepEqual(textos(e?.mensagens), Array.from({ length: 40 }, (_, i) => i + 20), 'texto de antes fica, as achadas entram por cima');
    assert.equal(e?.pulados, 0);
    assert.equal(e?.procuraParada, false);
    assert.equal(e?.ida, null);
    assert.equal(e?.proximo, 'a2');
    assert.equal(e?.lotes, 4, 'cada página lida re-prende a âncora');
  });

  it('páginas vazias param no limite, ditas; só "Continuar procurando" segue', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    for (let k = 1; k <= SALTOS_SEM_TEXTO; k++) await chamadas[k].responde(leitura([], `v${k}`, true));
    assert.equal(chamadas.length, SALTOS_SEM_TEXTO + 1, 'parou no limite');
    let e = loja.entrada(chave);
    assert.equal(e?.procuraParada, true);
    assert.equal(e?.pulados, SALTOS_SEM_TEXTO);
    assert.equal(e?.proximo, `v${SALTOS_SEM_TEXTO}`);
    assert.equal(e?.falha, null);
    assert.equal(e?.mensagens.length, 20);
    loja.carregaAnteriores(chave);
    assert.equal(chamadas.length, SALTOS_SEM_TEXTO + 1, 'o gatilho não insiste com a procura parada');
    loja.continuaProcura(chave);
    assert.equal(chamadas.length, SALTOS_SEM_TEXTO + 2);
    assert.equal(chamadas.at(-1)?.pagina.cursor, `v${SALTOS_SEM_TEXTO}`);
    await chamadas.at(-1)!.responde(leitura(msgs(0, 20), null));
    e = loja.entrada(chave);
    assert.equal(e?.procuraParada, false);
    assert.equal(e?.proximo, null);
    assert.equal(e?.mensagens.length, 40);
  });

  it('abrir numa página vazia com cursor também pula, e chegar ao fim vazio é o começo', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura([], 'v1', true));
    assert.equal(loja.entrada(chave)?.lida, true);
    assert.equal(chamadas[1]?.pagina.cursor, 'v1');
    await chamadas[1].responde(leitura([], null, false));
    const e = loja.entrada(chave);
    assert.equal(chamadas.length, 2);
    assert.equal(e?.proximo, null);
    assert.equal(e?.mensagens.length, 0);
    assert.equal(e?.falha, null);
  });

  it('página vazia com cursor repetido para com falha dita, nunca "começo"', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].responde(leitura([], 'v1', true));
    await chamadas[2].responde(leitura([], 'a1', true));
    const e = loja.entrada(chave);
    assert.equal(chamadas.length, 3, 'não gira');
    assert.equal(e?.falha?.cursor, true);
    assert.equal(e?.falha?.onde, 'anteriores');
    assert.equal(e?.mensagens.length, 20, 'o texto lido fica');
    assert.equal(e?.procuraParada, false);
  });

  it('duas mensagens idênticas com ids diferentes ficam as duas, também na emenda', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    const igual = (id: string): MensagemDaLeitura => ({ papel: 'rica', texto: 'ok', em: 7, id });
    await chamadas[0].responde(leitura([igual('x2'), igual('x3')], 'a1'));
    loja.carregaAnteriores(chave);
    await chamadas[1].responde(leitura([igual('x1'), igual('x2')], null));
    assert.deepEqual(
      loja.entrada(chave)?.mensagens.map((m) => m.id),
      ['x1', 'x2', 'x3'],
    );
  });

  it('API antiga: diz que ficaram de fora, sem botão que não leva a nada', async () => {
    const { loja, chamadas } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    await chamadas[0].responde(leitura(msgs(40, 20), undefined, true));
    const e = loja.entrada(chave);
    assert.equal(e?.antigasForaDoAlcance, true);
    assert.equal(e?.proximo, null);
  });

  it('primeira ida sem resposta vira falha dita no teto', async () => {
    const { loja } = monta(relogio);
    const chave = loja.garante('ze', 'conv', 1);
    mock.timers.tick(15_000);
    await vez();
    assert.equal(loja.entrada(chave)?.ida, null);
    assert.match(loja.entrada(chave)?.falha?.motivo ?? '', /não respondeu/);
  });
});
