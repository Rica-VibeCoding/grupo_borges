/** Recarga de MCPs: quem quita a pendência e o que reaparece ao reabrir a gaveta. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { leRecarga } from './regua-da-recarga.ts';

describe('recarga de MCPs', () => {
  it('em curso aparece e não mexe na pendência', () => {
    for (const fase of ['enviando', 'recarregando', 'reconectando'] as const) {
      assert.deepEqual(leRecarga({ id: 'a', fase }, 'a', null), { mostra: true, pendencia: 'a' });
      assert.deepEqual(leRecarga({ id: 'a', fase }, null, null), { mostra: true, pendencia: null });
    }
  });

  it('reabrir depois do fim mostra o resultado e quita só se concluiu', () => {
    assert.deepEqual(leRecarga({ id: 'a', fase: 'concluida' }, 'a', null), { mostra: true, pendencia: null });
    assert.deepEqual(leRecarga({ id: 'a', fase: 'falhou' }, 'a', null), { mostra: true, pendencia: '1' });
  });

  it('toque depois do envio sobrevive ao fim da recarga', () => {
    assert.deepEqual(leRecarga({ id: 'a', fase: 'concluida' }, '1', 'a'), { mostra: true, pendencia: '1' });
  });

  it('a seguida sumiu atrás de outra já acabada: para de seguir e cobra de novo', () => {
    for (const fase of ['concluida', 'falhou'] as const) {
      assert.deepEqual(leRecarga({ id: 'b', fase }, 'a', 'a'), { mostra: false, pendencia: '1', perdeu: true });
    }
  });

  it('recarga velha, já vista ou de outro pedido, não reaparece nem quita', () => {
    assert.deepEqual(leRecarga({ id: 'a', fase: 'concluida' }, null, null), { mostra: false, pendencia: null });
    assert.deepEqual(leRecarga({ id: 'a', fase: 'concluida' }, '1', null), { mostra: false, pendencia: '1' });
  });
});
