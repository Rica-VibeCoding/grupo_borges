import assert from 'node:assert/strict';
import { test, type TestContext } from 'node:test';

import { apiResponde, criaTentativas, INTERVALO_DA_TENTATIVA_MS as INTERVALO } from './nova-tentativa.ts';

const drena = () => new Promise<void>((resolve) => setImmediate(resolve));

function relogio(t: TestContext) {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 1_000_000 });
  return async (ms: number) => {
    t.mock.timers.tick(ms);
    await drena();
  };
}

function monta(slug: string) {
  const estado = { api: false, escondida: false, perguntas: 0, refez: 0, tentando: [] as boolean[] };
  const tentativas = criaTentativas({
    slug,
    responde: async () => (estado.perguntas++, estado.api),
    refaz: () => estado.refez++,
    escondida: () => estado.escondida,
    aoTentar: (sim) => estado.tentando.push(sim),
  });
  return { estado, tentativas };
}

test('API fora: não refaz, segue perguntando espaçado e refaz quando ela volta', async (t) => {
  const passa = relogio(t);
  const { estado, tentativas } = monta('fora');
  tentativas.liga();
  await passa(0);
  assert.deepEqual([estado.perguntas, estado.refez], [1, 0]);
  assert.deepEqual(estado.tentando, [true, false]);
  await passa(INTERVALO - 1);
  assert.equal(estado.perguntas, 1);
  await passa(1);
  assert.equal(estado.perguntas, 2);
  estado.api = true;
  await passa(INTERVALO);
  assert.equal(estado.refez, 1);
  tentativas.desliga();
});

test('o intervalo é por agente, e a tela remontada espera o que falta', async (t) => {
  const passa = relogio(t);
  const a = monta('a');
  a.tentativas.liga();
  await passa(0);
  a.tentativas.desliga();
  const b = monta('b');
  b.tentativas.liga();
  const outraVez = monta('a');
  outraVez.tentativas.liga();
  await passa(0);
  assert.equal(b.estado.perguntas, 1);
  assert.equal(outraVez.estado.perguntas, 0);
  await passa(INTERVALO);
  assert.equal(outraVez.estado.perguntas, 1);
  b.tentativas.desliga();
  outraVez.tentativas.desliga();
});

test('aba escondida para; visível de novo, retoma', async (t) => {
  const passa = relogio(t);
  const { estado, tentativas } = monta('escondida');
  tentativas.liga();
  await passa(0);
  estado.escondida = true;
  tentativas.visibilidade();
  await passa(INTERVALO * 3);
  assert.equal(estado.perguntas, 1);
  estado.escondida = false;
  tentativas.visibilidade();
  await passa(0);
  assert.equal(estado.perguntas, 2);
  tentativas.desliga();
});

test('o botão pergunta já, sem esperar o intervalo, e não refaz com a API fora', async (t) => {
  const passa = relogio(t);
  const { estado, tentativas } = monta('botao');
  tentativas.liga();
  await passa(0);
  tentativas.tentaAgora();
  await passa(0);
  assert.deepEqual([estado.perguntas, estado.refez], [2, 0]);
  tentativas.desliga();
});

test('desmontada, não pergunta nem refaz', async (t) => {
  const passa = relogio(t);
  const { estado, tentativas } = monta('desmonta');
  estado.api = true;
  tentativas.liga();
  t.mock.timers.tick(0);
  tentativas.desliga();
  await passa(INTERVALO * 2);
  assert.deepEqual([estado.perguntas, estado.refez], [1, 0]);
});

test('a API só responde se a frota (layout raiz) e o agente responderem', async () => {
  const com = (frota: number, agente: number) => (async (url: string) =>
    new Response(null, { status: url === '/api/fleet' ? frota : agente })) as typeof fetch;
  assert.equal(await apiResponde('daniel', com(200, 200)), true);
  assert.equal(await apiResponde('sumiu', com(200, 404)), true);
  assert.equal(await apiResponde('daniel', com(500, 200)), false);
  assert.equal(await apiResponde('daniel', com(200, 502)), false);
  assert.equal(await apiResponde('daniel', (async () => { throw new TypeError('rede'); }) as typeof fetch), false);
});
