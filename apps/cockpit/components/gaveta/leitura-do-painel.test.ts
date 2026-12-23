/**
 * A gaveta nasce com o painel guardado e revalida por baixo — sem que o
 * guardado passe por leitura fresca, e sem ressuscitar o motor esquecido.
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

import { esquecerPainel, painelGuardado, publicarPainel } from '../shell/sincronizacao-painel.ts';
import { leituraDoPainel } from './leitura-do-painel.ts';

const painel = (slug: string) => ({ slug }) as unknown as AgentPainelResponse;

describe('leituraDoPainel', () => {
  it('sem leitura própria, o guardado já desenha — mas não vale como fresco', () => {
    const guardado = painel('a');
    assert.deepEqual(leituraDoPainel('a', null, guardado, 'ocioso'), { painel: guardado, carga: 'pronto', fresco: false });
    assert.deepEqual(leituraDoPainel('a', null, guardado, 'carregando'), { painel: guardado, carga: 'pronto', fresco: false });
  });

  it('a leitura fresca vence o guardado', () => {
    const lido = painel('a');
    assert.deepEqual(leituraDoPainel('a', lido, painel('a'), 'pronto'), { painel: lido, carga: 'pronto', fresco: true });
  });

  it('a revalidação que falhou aparece, mesmo com guardado', () => {
    assert.equal(leituraDoPainel('a', null, painel('a'), 'indisponivel').carga, 'indisponivel');
  });

  it('sem nada, segue a carga; leitura de outro agente não serve', () => {
    assert.deepEqual(leituraDoPainel('a', painel('b'), undefined, 'pronto'), { painel: null, carga: 'carregando', fresco: false });
    assert.deepEqual(leituraDoPainel('a', null, undefined, 'ocioso'), { painel: null, carga: 'ocioso', fresco: false });
  });

  it('painel esquecido (troca de motor) não semeia', () => {
    publicarPainel(painel('esq'));
    assert.equal(leituraDoPainel('esq', null, painelGuardado('esq'), 'ocioso').carga, 'pronto');
    esquecerPainel('esq');
    assert.equal(leituraDoPainel('esq', null, painelGuardado('esq'), 'ocioso').painel, null);
  });
});
