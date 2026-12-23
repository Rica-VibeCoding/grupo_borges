import assert from 'node:assert/strict';
import { test } from 'node:test';

import { acertaRelogio, horaDoServidor } from './relogio-ancorado.ts';

const SERVIDOR = 1_754_800_000; // segundos

test('relógio do celular adiantado não entra na conta', () => {
  // O iPhone 3 h adiantado já quebrou o compact em 09/08.
  const celular = (SERVIDOR + 3 * 3600) * 1000;
  acertaRelogio(SERVIDOR, celular);
  assert.equal(horaDoServidor(celular), SERVIDOR);
  assert.equal(horaDoServidor(celular + 5_900), SERVIDOR + 5);
});

test('a hora não depende de quando a página foi montada no servidor', () => {
  // Página pré-carregada 4 min antes do toque: a hora é a de agora.
  const celular = SERVIDOR * 1000;
  acertaRelogio(SERVIDOR, celular);
  assert.equal(horaDoServidor(celular + 240_000), SERVIDOR + 240);
});

test('leitura sem a hora do servidor mantém o acerto anterior', () => {
  acertaRelogio(SERVIDOR, (SERVIDOR - 60) * 1000);
  acertaRelogio(undefined, SERVIDOR * 1000);
  assert.equal(horaDoServidor((SERVIDOR - 60) * 1000), SERVIDOR);
});
