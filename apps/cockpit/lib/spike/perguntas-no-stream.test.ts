import assert from 'node:assert/strict';
import { test } from 'node:test';

import { createCanarioStream, type EventSourceLike } from './use-canario-stream.ts';

// O servidor emite `ask_user` no stream de mensagens (routers/agents.py). Sem
// ouvir esse evento o cockpit não tinha onde responder, e o agente esperava
// 25 min pelo timeout do long-poll.

function fonte() {
  const instancias: Fake[] = [];
  class Fake implements EventSourceLike {
    readonly ouvintes = new Map<string, Array<(e: { data: string }) => void>>();
    onerror: (() => void) | null = null;
    readonly url: string;
    constructor(url: string) {
      this.url = url;
      instancias.push(this);
    }
    addEventListener(tipo: string, ouvinte: (e: { data: string }) => void): void {
      this.ouvintes.set(tipo, [...(this.ouvintes.get(tipo) ?? []), ouvinte]);
    }
    emit(tipo: string, dado: unknown = {}): void {
      for (const o of this.ouvintes.get(tipo) ?? []) o({ data: JSON.stringify(dado) });
    }
    close(): void {}
  }
  return { Fake, instancias };
}

const semRelogio = { setTimeoutFn: () => 0, clearTimeoutFn: () => {} };
const pergunta = {
  kind: 'pending',
  request_id: 'r1',
  questions: [{ question: 'Publico?', header: 'Publicar', options: [{ label: 'Sim', description: '' }] }],
};

test('ask_user pending aparece no estado e answered tira', () => {
  const { Fake, instancias } = fonte();
  const c = createCanarioStream({ slug: 'daniel', eventSourceConstructor: Fake, ...semRelogio });
  const s = instancias[0];
  s.emit('replay-start', {});
  s.emit('replay-end', {});
  s.emit('ask_user', pergunta);
  assert.equal(c.getSnapshot().perguntas.length, 1);
  assert.equal(c.getSnapshot().perguntas[0].requestId, 'r1');
  s.emit('ask_user', { kind: 'answered', request_id: 'r1' });
  assert.equal(c.getSnapshot().perguntas.length, 0);
  c.dispose();
});

test('replay-start zera as perguntas: o servidor reenvia o que segue pendente', () => {
  const { Fake, instancias } = fonte();
  const c = createCanarioStream({ slug: 'daniel', eventSourceConstructor: Fake, ...semRelogio });
  const s = instancias[0];
  s.emit('ask_user', pergunta);
  assert.equal(c.getSnapshot().perguntas.length, 1);
  // API reiniciada: a pergunta morreu junto com o long-poll e não volta no snapshot.
  s.emit('replay-start', {});
  assert.equal(c.getSnapshot().perguntas.length, 0);
  c.dispose();
});
