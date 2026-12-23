import assert from 'node:assert/strict';
import { test } from 'node:test';

import { quandoOcioso } from './quando-ocioso.ts';

test('com requestIdleCallback, roda no ocioso e desarma no desmonte', () => {
  const cancelados: number[] = [];
  let tarefa: (() => void) | undefined;
  Object.assign(globalThis, {
    window: {
      requestIdleCallback: (fn: () => void) => ((tarefa = fn), 7),
      cancelIdleCallback: (id: number) => cancelados.push(id),
    },
  });
  let rodou = 0;
  const desarma = quandoOcioso(() => rodou++);
  assert.equal(rodou, 0);
  tarefa?.();
  assert.equal(rodou, 1);
  desarma();
  assert.deepEqual(cancelados, [7]);
});

test('no Safari, sem requestIdleCallback, vai por relógio', (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  Object.assign(globalThis, { window: {} });
  let rodou = 0;
  quandoOcioso(() => rodou++);
  const desarma = quandoOcioso(() => rodou++);
  desarma();
  t.mock.timers.tick(1500);
  assert.equal(rodou, 1);
});
