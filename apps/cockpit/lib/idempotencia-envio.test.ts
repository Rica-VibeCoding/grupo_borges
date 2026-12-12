import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';

import { aparenciaDe } from '../components/shell/aparencia-envio.ts';
import { createControleEnvio } from './controle-envio.ts';
import {
  assinaEntrega, lePrevias, limpaEcoPendente, PRAZO_CC_MS, reconciliaPendentes, registraEcoPendente,
} from './eco-pendente.ts';

afterEach(limpaEcoPendente);

for (const falha of ['fetch rejeitado', 500, 502, 503, 504, 408]) {
  test(`${falha} sem detail oferece reenvio com a mesma chave no segundo POST`, async (t) => {
    const chaves: string[] = [];
    t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
      assert.equal(init.method, 'POST');
      chaves.push(JSON.parse(String(init.body)).idempotency_key);
      if (chaves.length === 1) {
        if (typeof falha === 'string') throw new TypeError('rede caiu');
        return new Response('Erro do proxy', { status: falha });
      }
      return Response.json({ tmux_delivered: true, sent_at: 1, event_boundary_id: 10, delivery_id: 'd1' });
    });
    const controle = createControleEnvio('tara');
    t.after(() => controle.dispose());
    assinaEntrega('tara', controle.confirmarPorEco);
    registraEcoPendente('tara', 'ok');
    await controle.enviar('ok');
    const estado = controle.getEstado();
    assert.equal(estado.fase, 'nao-confirmado');
    assert.equal(estado.rede, undefined);
    assert.deepEqual(aparenciaDe(estado.fase, 'Tara').acoes, ['reenviar', 'copiar']);
    assert.equal(lePrevias('tara')[0]?.incerta, undefined);
    await controle.reenviar();
    assert.equal(chaves.length, 2);
    assert.ok(chaves[0]);
    assert.equal(chaves[1], chaves[0]);
    assert.equal(controle.getEstado().fase, 'aceito');
    reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
    assert.equal(controle.getEstado().fase, 'confirmado');
    assert.equal(lePrevias('tara').length, 0);
    await controle.enviar('ok');
    assert.equal(chaves.length, 3);
    assert.notEqual(chaves[2], chaves[0]);
  });
}

for (const caso of ['409 uncertain', '200 tmux_delivered=false']) {
  test(`${caso} troca a chave no segundo POST ao reenviar`, async (t) => {
    const chaves: string[] = [];
    t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
      assert.equal(init.method, 'POST');
      chaves.push(JSON.parse(String(init.body)).idempotency_key);
      if (chaves.length === 2) {
        return Response.json({ tmux_delivered: true, sent_at: 2, event_boundary_id: 11, delivery_id: 'd2' });
      }
      const recibo = { event_boundary_id: 10, delivery_id: 'd1' };
      if (caso === '409 uncertain') {
        return Response.json({ detail: {
          ...recibo, code: 'agent_pane_unavailable', delivery_outcome: 'uncertain',
          reason: null, safe_to_resend: false,
        } }, { status: 409 });
      }
      return Response.json({ ...recibo, tmux_delivered: false, sent_at: 1 });
    });
    const controle = createControleEnvio('tara');
    t.after(() => controle.dispose());
    await controle.enviar('ok');
    assert.equal(controle.getEstado().fase, 'nao-confirmado');
    await controle.reenviar();
    assert.equal(chaves.length, 2);
    assert.ok(chaves[0] && chaves[1]);
    assert.notEqual(chaves[1], chaves[0]);
    assert.equal(controle.getEstado().fase, 'aceito');
  });
}

test('sem resposta, a prévia vence mas o reenvio preserva a chave', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const chaves: string[] = [];
  const controle = createControleEnvio('tara', {
    postar: async (_, _texto, _origem, chave) => {
      chaves.push(chave);
      if (chaves.length === 1) throw new TypeError('rede caiu');
      return { tmux_delivered: true, sent_at: 1, event_boundary_id: 10, delivery_id: 'd1' };
    },
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  t.mock.timers.tick(PRAZO_CC_MS);
  assert.equal(lePrevias('tara').length, 0);
  await controle.reenviar();
  assert.equal(chaves.length, 2);
  assert.equal(chaves[1], chaves[0]);
  assert.equal(controle.getEstado().fase, 'aceito');
});

test('500 entrega_incerta só oferece copiar e o eco tardio confirma', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const post = t.mock.method(globalThis, 'fetch', async () => Response.json({ detail: 'entrega_incerta' }, { status: 500 }));
  const controle = createControleEnvio('tara');
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok', () => assert.fail('a entrega ainda é possível'));
  const { fase } = controle.getEstado();
  assert.equal(fase, 'entrega-incerta');
  assert.deepEqual(aparenciaDe(fase, 'Tara').acoes, ['copiar']);
  await controle.reenviar();
  assert.equal(post.mock.callCount(), 1);
  assert.equal(lePrevias('tara')[0]?.incerta, true);
  reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: -1 }]);
  assert.equal(controle.getEstado().fase, 'entrega-incerta');
  reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
  assert.equal(controle.getEstado().fase, 'confirmado');
  assert.equal(lePrevias('tara').length, 0);
});

test('sem eco, a prévia incerta da API vence mesmo após outro envio', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const controle = createControleEnvio('tara', {
    postar: async () => { throw { status: 500, detail: 'entrega_incerta' }; },
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'primeira');
  await controle.enviar('primeira');
  t.mock.timers.tick(1);
  const segunda = registraEcoPendente('tara', 'segunda');
  await controle.enviar('segunda');
  t.mock.timers.tick(PRAZO_CC_MS - 1);
  assert.deepEqual(lePrevias('tara').map(p => p.id), [segunda]);
  t.mock.timers.tick(1);
  assert.equal(lePrevias('tara').length, 0);
});

test('o eco da prévia pode chegar antes do erro de rede', async (t) => {
  const controle = createControleEnvio('tara', {
    postar: async () => {
      reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
      throw new TypeError('rede caiu');
    },
  });
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('queda de rede depois do prazo da prévia ainda permite confirmar pelo feed', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const controle = createControleEnvio('tara', {
    postar: async () => {
      t.mock.timers.tick(PRAZO_CC_MS + 1);
      throw new TypeError('rede caiu');
    },
  });
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  assert.equal(controle.getEstado().fase, 'nao-confirmado');
  reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('prévia vencida enquanto o POST estava em voo também sai sem eco', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const controle = createControleEnvio('tara', {
    postar: async () => {
      t.mock.timers.tick(PRAZO_CC_MS);
      throw new TypeError('rede caiu');
    },
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  t.mock.timers.tick(PRAZO_CC_MS);
  assert.equal(lePrevias('tara').length, 0);
  assert.equal(controle.getEstado().fase, 'nao-confirmado');
});
