import assert from 'node:assert/strict';
import { test } from 'node:test';

import { motorAntesDoPainel, type Motor } from './motor.ts';

const daPagina: Motor = { modelo: 'Opus', esforco: 'médio', certeza: 'pode-divergir' };

test('frota igual à página: fica o motor da página, com o esforço', () => {
  const frota = { state_model: 'opus', model_default: 'claude-opus-5-6' };
  assert.deepEqual(motorAntesDoPainel(daPagina, frota, false), daPagina);
});

test('página pré-carregada antes da troca: vale o modelo da frota, sem o esforço velho', () => {
  const motor = motorAntesDoPainel(daPagina, { state_model: 'sonnet', model_default: 'claude-opus-5-6' }, false);
  assert.equal(motor.modelo, 'Sonnet');
  assert.equal(motor.esforco, null);
});

test('troca feita nesta aba: o esforço da página não se mostra, mesmo com o mesmo modelo', () => {
  const frota = { state_model: 'opus', model_default: 'claude-opus-5-6' };
  assert.equal(motorAntesDoPainel(daPagina, frota, true).esforco, null);
});

test('agente fora da frota: fica o da página', () => {
  assert.deepEqual(motorAntesDoPainel(daPagina, undefined, false), daPagina);
});
