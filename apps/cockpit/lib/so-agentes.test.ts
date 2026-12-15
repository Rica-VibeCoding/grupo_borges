import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { desvioDoSo, leSo } from './so-agentes.ts';

describe('vista restrita (so)', () => {
  it('lê a lista do cookie', () => {
    assert.deepEqual(leSo('bambu-dani, miga '), ['bambu-dani', 'miga']);
    assert.deepEqual(leSo(undefined), []);
  });

  it('sem cookie, nada desvia', () => {
    assert.equal(desvioDoSo('/faxina', []), null);
  });

  it('deixa o agente liberado e desvia o resto', () => {
    const so = ['bambu-dani'];
    assert.equal(desvioDoSo('/agente/bambu-dani', so), null);
    assert.equal(desvioDoSo('/conversa/bambu-dani', so), null);
    assert.equal(desvioDoSo('/agente/bambu', so), '/agente/bambu-dani');
    assert.equal(desvioDoSo('/', so), '/agente/bambu-dani');
    assert.equal(desvioDoSo('/abertos', so), '/agente/bambu-dani');
  });
});
