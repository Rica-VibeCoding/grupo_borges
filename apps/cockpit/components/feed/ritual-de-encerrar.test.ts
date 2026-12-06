import { test } from 'node:test';
import assert from 'node:assert/strict';

import { ehRitualDeEncerrar } from './ritual-de-encerrar.ts';

test('o ritual expandido do /encerrar é reconhecido; fala comum não', () => {
  const ritual =
    'Execute o ritual de encerramento de /home/clawd/repos/ze_claude/ze-shared/.claude/commands/encerrar.md:\n\nSessão encerrada.';
  assert.equal(ehRitualDeEncerrar(ritual), true);
  assert.equal(ehRitualDeEncerrar(`\n${ritual}`), true);
  assert.equal(ehRitualDeEncerrar('/encerrar'), false);
  assert.equal(ehRitualDeEncerrar('Pode encerrar a sessão'), false);
});
