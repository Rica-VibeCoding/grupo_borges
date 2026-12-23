import assert from 'node:assert/strict';
import { test } from 'node:test';

import { INTERVALO_DA_TENTATIVA_MS, podeTentarSozinho } from './nova-tentativa.ts';

test('tenta sozinho uma vez; a falha seguinte espera o intervalo', () => {
  assert.equal(podeTentarSozinho(1_000), true);
  assert.equal(podeTentarSozinho(1_500), false);
  assert.equal(podeTentarSozinho(1_000 + INTERVALO_DA_TENTATIVA_MS), true);
});
