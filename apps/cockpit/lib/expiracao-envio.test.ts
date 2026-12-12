import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';

import { devolveAoInicio, enfileira, FILA_VAZIA, proximoDaFila, reagiuAsFases } from '../components/shell/fila-de-envio.ts';
import { abrePorta } from '../components/shell/porta-de-envio.ts';
import { createControleEnvio } from './controle-envio.ts';
import {
  assinaEntrega, lePrevias, limpaEcoPendente, PRAZO_CC_MS, reconciliaPendentes, registraEcoPendente, temPendencia,
} from './eco-pendente.ts';
import { PRAZO_ECO_MS } from './envio.ts';

afterEach(limpaEcoPendente);

test('reenvio sai de aceito mesmo quando o feed consome a prévia com um eco sem dono', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  let posts = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => ({ tmux_delivered: ++posts > 1, sent_at: 123, event_boundary_id: 10 }),
  });
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  assert.equal(controle.getEstado().fase, 'nao-confirmado');
  t.mock.timers.tick(1_000);
  await controle.reenviar();
  assert.equal(controle.getEstado().fase, 'aceito');

  // O controle só recebe batimentos. O eco vem pelo feed, como em usaEnvio.
  reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
  assert.equal(lePrevias('tara').length, 0);
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'aceito');
  assert.equal(estado.ecosIguaisSemDono, 0);
  t.mock.timers.tick(PRAZO_ECO_MS);
  assert.equal(controle.getEstado().fase, 'nao-confirmado');
  t.mock.timers.tick(PRAZO_CC_MS);
  assert.ok(abrePorta({ compactando: false, faseEnvio: controle.getEstado().fase }).libera);
  assert.equal(posts, 2);
});

test('dois ecos só pelo feed após o reexame de 12 s não deixam o reenvio em voo', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  let posts = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => ({ tmux_delivered: ++posts > 1, sent_at: 123, event_boundary_id: 10 }),
  });
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  await controle.reenviar();
  t.mock.timers.tick(PRAZO_ECO_MS);
  assert.equal(controle.getEstado().fase, 'aceito');
  const primeiro = { texto: 'ok', criadoEmMs: Date.now() };
  reconciliaPendentes('tara', [primeiro]);
  t.mock.timers.tick(1);
  reconciliaPendentes('tara', [primeiro, { texto: 'ok', criadoEmMs: Date.now() }]);
  t.mock.timers.tick(PRAZO_CC_MS);
  assert.notEqual(controle.getEstado().fase, 'aceito');
  assert.equal(posts, 2);
});

test('POST aceito e só heartbeats liberam a próxima mensagem aos 45 s, sem reenviar', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const posts: string[] = [];
  const controle = createControleEnvio('tara', {
    postar: async (_, texto) => {
      posts.push(texto);
      return { tmux_delivered: true, sent_at: 123, event_boundary_id: 10 };
    },
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'primeira');
  await controle.enviar('primeira');
  const fila = enfileira(FILA_VAZIA, { id: '2', texto: 'segunda', origem: 'text' });
  const proximo = () => {
    const fases = { compact: 'ocioso', envio: controle.getEstado().fase } as const;
    return proximoDaFila(reagiuAsFases(fila, fases), fases);
  };
  t.mock.timers.tick(PRAZO_CC_MS - 1);
  assert.equal(controle.getEstado().fase, 'aceito');
  assert.equal(proximo(), null);
  t.mock.timers.tick(1);
  assert.equal(proximo()?.texto, 'segunda');
  assert.equal(temPendencia('tara'), false);
  assert.deepEqual(posts, ['primeira']);
  // Uma recusa ao despachar a segunda não pode virar um laço de tentativas.
  const recusada = devolveAoInicio(FILA_VAZIA, proximo()!);
  const fases = { compact: 'ocioso', envio: controle.getEstado().fase } as const;
  assert.equal(proximoDaFila(reagiuAsFases(recusada, fases), fases), null);
  controle.confirmarPorEco('primeira');
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('recibo tardio por ID resolve só a prévia vencida, mesmo após o próximo POST', async (t) => {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const fontes: Fonte[] = [];
  class Fonte {
    onerror = null;
    fechada = false;
    ouvintes = new Map<string, (e: { data: string }) => void>();
    constructor(url: string) {
      if (url.startsWith('/api/stream?')) fontes.push(this);
    }
    addEventListener(tipo: string, fn: (e: { data: string }) => void) { this.ouvintes.set(tipo, fn); }
    close() { this.fechada = true; }
    recebe(delivery_id: string) {
      if (this.fechada) return;
      const payload = { agent_slug: 'tara', delivery_id, via: 'turno' };
      const data = JSON.stringify({ id: 21, agent_slug: 'tara', payload });
      this.ouvintes.get('entrega.confirmada')?.({ data });
    }
  }
  let posts = 0;
  const controle = createControleEnvio('tara', {
    FonteEventos: Fonte,
    postar: async () => ({
      tmux_delivered: true, sent_at: 123, event_boundary_id: 10, delivery_id: 'd' + ++posts,
    }),
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'primeira');
  await controle.enviar('primeira');
  t.mock.timers.tick(PRAZO_CC_MS);
  assert.equal(controle.getEstado().fase, 'entrega-incerta');
  assert.equal(lePrevias('tara')[0]?.incerta, true);
  const segunda = registraEcoPendente('tara', 'segunda');
  await controle.enviar('segunda');
  fontes.at(-1)?.recebe('d1');
  assert.deepEqual(lePrevias('tara').map(p => p.id), [segunda]);
  assert.equal(controle.getEstado().fase, 'aceito');
  t.mock.timers.tick(PRAZO_CC_MS);
  fontes.at(-1)?.recebe('d2');
  assert.equal(controle.getEstado().fase, 'confirmado');
  assert.equal(lePrevias('tara').length, 0);
  assert.equal(posts, 2);
  assert.ok(fontes.every(f => f.fechada));
});
