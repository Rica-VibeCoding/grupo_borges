/** Com a aba nova acesa, o conteúdo da máquina anterior não se toca. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { conteudoEmTransito } from './conteudo-em-transito.ts';

describe('conteudoEmTransito', () => {
  it('pendente: inerte, ocupado e esmaecido', () => {
    assert.deepEqual(conteudoEmTransito(true), { inert: true, 'aria-busy': true, style: { opacity: 0.45 } });
  });
  it('assentado: nada muda', () => {
    assert.deepEqual(conteudoEmTransito(false), { inert: false, 'aria-busy': false, style: { opacity: 1 } });
  });
});
