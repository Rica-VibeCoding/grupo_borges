/** A escolha de Trocar motor segue a leitura fresca só enquanto o dono não toca. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { EscolhaDeMotor, ModeloDoCatalogo } from '@grupo_borges/cockpit-core/cockpit-types';

import { escolhaNaTela, noArNaTela } from './escolha-na-tela.ts';

const modelo = (id: string) => ({ modelo: id, nome: id, esforcos_aplicaveis: ['medium', 'high'] }) as unknown as ModeloDoCatalogo;
const catalogos = { anthropic: [modelo('a'), modelo('b')] };
const agora = (m: string, esforco: string) => ({ familia: 'anthropic' as const, modelo: m, esforco });

describe('escolhaNaTela', () => {
  it('sem toque, acompanha o motor de agora', () => {
    assert.equal(escolhaNaTela(null, catalogos, agora('a', 'high'))?.modelo, 'a');
    assert.deepEqual(escolhaNaTela(null, catalogos, agora('b', 'medium')), { familia: 'anthropic', modelo: 'b', esforco: 'medium' });
  });

  it('catálogo que chega depois dá uma escolha', () => {
    assert.equal(escolhaNaTela(null, { anthropic: [] }, agora('a', 'high')), null);
    assert.equal(escolhaNaTela(null, catalogos, agora('a', 'high'))?.modelo, 'a');
  });

  it('o que o dono tocou fica', () => {
    const tocada: EscolhaDeMotor = { familia: 'anthropic', modelo: 'b', esforco: 'high' };
    assert.equal(escolhaNaTela(tocada, catalogos, agora('a', 'medium')), tocada);
  });
});

describe('noArNaTela', () => {
  it('só a leitura fresca diz que o agente está fora do ar', () => {
    assert.equal(noArNaTela({ fresco: false, dePe: false }), true);
    assert.equal(noArNaTela({ fresco: true, dePe: false }), false);
    assert.equal(noArNaTela({ fresco: true, dePe: true }), true);
  });
});
