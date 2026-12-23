/**
 * A gaveta nasce com o painel guardado e revalida por baixo — sem que o
 * guardado passe por leitura fresca, e sem ressuscitar o motor esquecido.
 */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

import { esquecerPainel, painelGuardado, publicarPainel } from '../shell/sincronizacao-painel.ts';
import { leituraDoPainel, type Carga } from './leitura-do-painel.ts';

const painel = (slug: string) => ({ slug }) as unknown as AgentPainelResponse;

const le = (lido: AgentPainelResponse | null, guardado: AgentPainelResponse | undefined, carga: Carga, falhou = false) =>
  leituraDoPainel('a', lido, guardado, carga, falhou);

describe('leituraDoPainel', () => {
  it('sem leitura própria, o guardado já desenha — mas não vale como fresco', () => {
    const guardado = painel('a');
    const esperado = { painel: guardado, carga: 'pronto', fresco: false, falhou: false };
    assert.deepEqual(le(null, guardado, 'ocioso'), esperado);
    assert.deepEqual(le(null, guardado, 'carregando'), esperado);
  });

  it('a leitura fresca vence o guardado', () => {
    const lido = painel('a');
    assert.deepEqual(le(lido, painel('a'), 'pronto'), { painel: lido, carga: 'pronto', fresco: true, falhou: false });
  });

  it('releitura falhando: o painel fica parado na tela, sem valer como fresco, em cada tentativa', () => {
    const guardado = painel('a');
    for (const carga of ['indisponivel', 'carregando'] as const) {
      assert.deepEqual(le(null, guardado, carga, true), { painel: guardado, carga: 'pronto', fresco: false, falhou: true });
      assert.deepEqual(le(guardado, undefined, carga, true), { painel: guardado, carga: 'pronto', fresco: false, falhou: true });
    }
  });

  it('sem nada, segue a carga; leitura de outro agente não serve', () => {
    assert.deepEqual(le(painel('b'), undefined, 'pronto'), { painel: null, carga: 'carregando', fresco: false, falhou: false });
    assert.equal(le(null, undefined, 'ocioso').carga, 'ocioso');
    assert.equal(le(null, undefined, 'indisponivel', true).carga, 'indisponivel');
  });

  it('painel esquecido (troca de motor) não semeia', () => {
    publicarPainel(painel('esq'));
    assert.equal(leituraDoPainel('esq', null, painelGuardado('esq'), 'ocioso', false).carga, 'pronto');
    esquecerPainel('esq');
    assert.equal(leituraDoPainel('esq', null, painelGuardado('esq'), 'ocioso', false).painel, null);
  });
});
