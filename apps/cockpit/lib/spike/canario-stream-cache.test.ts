import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { CANARIO_STREAM_IDLE_TTL_MS, createCanarioStreamCache } from './canario-stream-cache.ts';
import type { EventSourceLike } from './canario-stream-controller.ts';

const MESSAGE = (JSON.parse(
  readFileSync(
    join(import.meta.dirname, '../../../../fixtures/cockpit-v2/familias/borda__content_string.json'),
    'utf8',
  ),
) as { evento: MessagePayload }).evento;

function timers() {
  let nextHandle = 1;
  let now = 0;
  const callbacks = new Map<number, { at: number; callback: () => void }>();
  return {
    setTimeout(callback: () => void, delayMs: number): number {
      const handle = nextHandle++;
      callbacks.set(handle, { at: now + delayMs, callback });
      return handle;
    },
    clearTimeout(handle: number): void {
      callbacks.delete(handle);
    },
    advanceBy(delayMs: number): void {
      const target = now + delayMs;
      while (true) {
        const next = [...callbacks.entries()]
          .filter(([, timer]) => timer.at <= target)
          .sort((left, right) => left[1].at - right[1].at)[0];
        if (!next) break;
        const [handle, timer] = next;
        callbacks.delete(handle);
        now = timer.at;
        timer.callback();
      }
      now = target;
    },
    pending: () => callbacks.size,
  };
}

function eventSources() {
  const instances: FakeEventSource[] = [];
  class FakeEventSource implements EventSourceLike {
    readonly listeners = new Map<string, Array<(event: { data: string }) => void>>();
    onerror: (() => void) | null = null;
    closed = false;
    readonly url: string;
    constructor(url: string) { this.url = url; instances.push(this); }
    addEventListener(type: string, listener: (event: { data: string }) => void): void {
      const listeners = this.listeners.get(type) ?? [];
      listeners.push(listener);
      this.listeners.set(type, listeners);
    }
    emit(type: string, data: unknown = {}): void {
      for (const listener of this.listeners.get(type) ?? []) listener({ data: JSON.stringify(data) });
    }
    close(): void { this.closed = true; }
  }
  return { EventSource: FakeEventSource, instances };
}

test('revisita imediata preserva histórico e reutiliza a conexão', () => {
  const clock = timers();
  const fake = eventSources();
  const tempo = { setTimeoutFn: clock.setTimeout, clearTimeoutFn: clock.clearTimeout };
  const cache = createCanarioStreamCache(tempo);
  const options = { ...tempo, slug: 'pavan', limit: 1000, recentes: true, eventSourceConstructor: fake.EventSource };

  const stream = cache.get(options);
  const unsubscribe = stream.subscribe(() => {});
  fake.instances[0].emit('replay-start');
  fake.instances[0].emit('message', MESSAGE);
  fake.instances[0].emit('replay-end');
  unsubscribe();

  clock.advanceBy(2_000);
  assert.equal(fake.instances[0].closed, false);
  const revisita = cache.get(options);
  assert.equal(revisita, stream);
  assert.deepEqual(revisita.getSnapshot().messages, [MESSAGE]);
  const unsubscribeAgain = revisita.subscribe(() => {});
  assert.equal(fake.instances.length, 1, 'revisita não abre outro EventSource');

  const outro = cache.get({ ...options, slug: 'caseiro' });
  const unsubscribeOther = outro.subscribe(() => {});
  assert.equal(fake.instances.length, 2, 'outro slug ganha conexão própria');
  assert.deepEqual(outro.getSnapshot().messages, []);

  unsubscribeAgain();
  unsubscribeOther();
  clock.advanceBy(CANARIO_STREAM_IDLE_TTL_MS);
  assert.ok(fake.instances.every((source) => source.closed));
  assert.equal(cache.size(), 0);
  assert.equal(clock.pending(), 0);
});

test('sem leitor fecha em até 5s, guarda por 30s e retoma só o intervalo pelo cursor', () => {
  const clock = timers();
  const fake = eventSources();
  const timersDoTeste = { setTimeoutFn: clock.setTimeout, clearTimeoutFn: clock.clearTimeout };
  const cache = createCanarioStreamCache(timersDoTeste);
  let volta = () => {};
  const options = {
    ...timersDoTeste, slug: 'pavan', recentes: true, eventSourceConstructor: fake.EventSource,
    aoVoltarDoFundo: (cb: () => void) => { volta = cb; return () => {}; },
  };
  const stream = cache.get(options);
  const solta = stream.subscribe(() => {});
  const fonte = fake.instances[0];
  const sessao = { session_id: 'A', rewind_id: 8 };
  fonte.emit('replay-start', sessao);
  fonte.emit('message', { ...MESSAGE, id: 10 });
  fonte.emit('replay-end', { last_id: 12 });
  solta();
  clock.advanceBy(5_000);
  assert.equal(fonte.closed, true);
  volta();
  clock.advanceBy(24_999);
  assert.equal(fake.instances.length, 1);
  assert.equal(cache.get(options), stream);
  const sai = stream.subscribe(() => {});
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [10]);
  const nova = fake.instances[1];
  assert.match(nova.url, /since_id=12/);
  assert.doesNotMatch(nova.url, /recentes/);
  nova.emit('replay-start', sessao);
  nova.emit('message', { ...MESSAGE, id: 13 });
  nova.emit('replay-end');
  assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [10, 13]);
  sai();
  clock.advanceBy(30_000);
  assert.equal(cache.size(), 0);
  assert.equal(clock.pending(), 0);
});

test('session-reset zera e reconecta só o slug atingido', () => {
  const clock = timers();
  const fake = eventSources();
  const cache = createCanarioStreamCache();
  const base = {
    limit: 1000,
    recentes: true,
    eventSourceConstructor: fake.EventSource,
    setTimeoutFn: clock.setTimeout,
    clearTimeoutFn: clock.clearTimeout,
  };
  const pavan = cache.get({ ...base, slug: 'pavan' });
  const caseiro = cache.get({ ...base, slug: 'caseiro' });
  pavan.subscribe(() => {});
  caseiro.subscribe(() => {});
  for (const source of fake.instances) {
    source.emit('replay-start');
    source.emit('message', MESSAGE);
    source.emit('replay-end');
  }

  fake.instances[0].emit('session-reset');

  assert.equal(pavan.getSnapshot().geracao, 1);
  assert.deepEqual(pavan.getSnapshot().messages, []);
  assert.equal(caseiro.getSnapshot().geracao, 0);
  assert.deepEqual(caseiro.getSnapshot().messages, [MESSAGE]);
  assert.equal(fake.instances.length, 3);
  assert.equal(fake.instances[0].closed, true);
  assert.equal(fake.instances[1].closed, false);
  cache.disposeAll();
});

for (const caso of ['replay no mesmo canal', 'prazo vencido', 'queda']) {
  test(`conversa-trocada após reconexão — ${caso}`, (t) => {
    const clock = timers();
    const fake = eventSources();
    const cache = createCanarioStreamCache();
    t.after(() => cache.disposeAll());
    const stream = cache.get({
      slug: 'canarinho', recentes: true, eventSourceConstructor: fake.EventSource,
      setTimeoutFn: clock.setTimeout, clearTimeoutFn: clock.clearTimeout,
      scheduleFrameFn: cb => clock.setTimeout(cb, 50), cancelFrameFn: clock.clearTimeout,
    });
    stream.subscribe(() => {});
    const sessao = { session_id: 'A', rewind_id: 8 };
    const primeira = fake.instances[0];
    primeira.emit('replay-start', sessao);
    primeira.emit('message', { ...MESSAGE, session_id: 'A', id: 900 });
    primeira.emit('replay-end', { last_id: 900 });
    primeira.onerror?.();
    clock.advanceBy(1_000);
    const fonte = fake.instances[1];
    assert.match(fonte.url, /since_id=900/);
    fonte.emit('replay-start', sessao);
    fonte.emit('replay-end');
    fonte.emit('message', { ...MESSAGE, session_id: 'A', id: 901 }); // frame pendente
    fonte.emit('conversa-trocada', { session_id: 'B', motivo: 'retomar', titulo: 'Voz' });
    assert.equal(stream.getSnapshot().geracao, 1);
    assert.equal(stream.getSnapshot().troca?.titulo, 'Voz');
    assert.equal(fonte.closed, false);
    assert.deepEqual(stream.getSnapshot().messages, []);

    if (caso === 'replay no mesmo canal') {
      fonte.emit('replay-start', { session_id: 'B' });
      clock.advanceBy(4_000); // o prazo vale só até o início
      fonte.emit('message', { ...MESSAGE, session_id: 'A', id: 902 });
      fonte.emit('message', { ...MESSAGE, session_id: 'B', id: 12 });
      fonte.emit('replay-end', { last_id: 12 });
      assert.equal(fake.instances.length, 2);
      assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [12]);
      assert.equal(stream.getSnapshot().troca?.sessionId, 'B');
      return;
    }
    fonte.emit('replay-start', sessao);
    fonte.emit('message', { ...MESSAGE, session_id: 'A', id: 902 });
    fonte.emit('replay-end');
    clock.advanceBy(500);
    fonte.emit('heartbeat');
    assert.deepEqual(stream.getSnapshot().messages, []);
    assert.equal(fonte.closed, false);
    if (caso === 'queda') fonte.onerror?.();
    clock.advanceBy(caso === 'queda' ? 1_000 : 2_500);
    assert.equal(fonte.closed, true);
    assert.equal(fake.instances.length, 3);
    assert.doesNotMatch(fake.instances[2].url, /since_id/);
    assert.match(fake.instances[2].url, /recentes=1/);
  });
}

test('6: reconexão resolve a sessão nova mesmo com replay vazio e sem conversa-trocada', () => {
  const clock = timers();
  const fake = eventSources();
  const cache = createCanarioStreamCache();
  const stream = cache.get({ slug: 'pavan', eventSourceConstructor: fake.EventSource,
    setTimeoutFn: clock.setTimeout, clearTimeoutFn: clock.clearTimeout });
  const solta = stream.subscribe(() => {});
  try {
    fake.instances[0].emit('replay-start', { session_id: 'velha', total: 0 });
    fake.instances[0].emit('replay-end');
    fake.instances[0].onerror?.();
    clock.advanceBy(1_000);
    fake.instances[1].emit('replay-start', { session_id: 'nova', total: 0 });
    fake.instances[1].emit('replay-end');
    assert.equal(stream.getSnapshot().sessaoResolvida, 'nova');
    assert.deepEqual(stream.getSnapshot().messages, []);
  } finally {
    solta();
    cache.disposeAll();
  }
});

for (const [cenario, destino] of [
  ['retomada de B antiga', { session_id: 'B' }],
  ['rewind de A com o celular desconectado', { session_id: 'A', rewind_id: 902 }],
] as const) {
  test(`reconexão após ${cenario} descarta A e busca a cauda sem cursor`, () => {
    const clock = timers();
    const fake = eventSources();
    const cache = createCanarioStreamCache();
    const stream = cache.get({
      slug: 'pavan', recentes: true, eventSourceConstructor: fake.EventSource,
      setTimeoutFn: clock.setTimeout, clearTimeoutFn: clock.clearTimeout,
      scheduleFrameFn: (cb) => clock.setTimeout(cb, 2_000), cancelFrameFn: clock.clearTimeout,
    });
    stream.subscribe(() => {});
    try {
      const a = fake.instances[0];
      a.emit('replay-start', { session_id: 'A' });
      a.emit('message', { ...MESSAGE, session_id: 'A', id: 900 });
      a.emit('replay-end', { last_id: 900 });
      a.emit('message', { ...MESSAGE, session_id: 'A', id: 901 }); // frame pendente
      assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [900]);
      a.onerror?.();
      clock.advanceBy(1_000);

      const tentativa = fake.instances[1];
      assert.match(tentativa.url, /since_id=901/);
      assert.doesNotMatch(tentativa.url, /sessionId=/);
      tentativa.emit('replay-start', { ...destino, total: 0 });
      tentativa.emit('replay-end', { last_id: 901 });
      assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), []);
      assert.equal(stream.getSnapshot().geracao, 1);

      const nova = fake.instances[2];
      assert.doesNotMatch(nova.url, /since_id/);
      assert.match(nova.url, /recentes=1/);
      nova.emit('replay-start', destino);
      nova.emit('message', { ...MESSAGE, session_id: destino.session_id, id: 12 });
      nova.emit('replay-end', { last_id: 12 });
      clock.advanceBy(2_000);
      assert.deepEqual(stream.getSnapshot().messages.map(m => m.id), [12]);
      assert.equal(stream.getSnapshot().sessaoResolvida, destino.session_id);
    } finally {
      cache.disposeAll();
    }
  });
}
