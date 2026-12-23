/** A tela da máquina nasce com a última leitura DAQUELA máquina, se ela for recente. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { Abertos, Resumo } from './maquinas.ts';
import {
  VALE_MS,
  esquecerAbertos,
  guardaAbertos,
  guardaResumo,
  marcaDosAbertos,
  ultimoResumo,
  ultimosAbertos,
} from './ultima-leitura-da-maquina.ts';

const abertos: Abertos = { observado_desde: 1, itens: [] };

describe('última leitura da máquina', () => {
  it('guarda resumo e abertos por máquina, o mais novo vence', () => {
    assert.equal(ultimoResumo('pc'), undefined);
    guardaResumo('pc', { online: false, motivo: 'a' });
    const novo: Resumo = { online: false, motivo: 'b' };
    guardaResumo('pc', novo);
    guardaAbertos('pc', abertos, marcaDosAbertos('pc'));
    assert.equal(ultimoResumo('pc'), novo);
    assert.equal(ultimosAbertos('pc'), abertos);
    assert.equal(ultimoResumo('note'), undefined);
    assert.equal(ultimosAbertos('note'), undefined);
  });

  it('leitura com mais de 60 s não é usada', () => {
    assert.equal(VALE_MS, 60_000);
    guardaResumo('a', { online: false, motivo: 'x' }, 1_000);
    guardaAbertos('a', abertos, marcaDosAbertos('a'), 1_000);
    assert.ok(ultimoResumo('a', 1_000 + VALE_MS));
    assert.ok(ultimosAbertos('a', 1_000 + VALE_MS));
    assert.equal(ultimoResumo('a', 1_001 + VALE_MS), undefined);
    assert.equal(ultimosAbertos('a', 1_001 + VALE_MS), undefined);
  });

  it('leitura iniciada antes de um fechamento não grava', () => {
    const antes = marcaDosAbertos('vps');
    esquecerAbertos('vps');
    guardaAbertos('vps', abertos, antes);
    assert.equal(ultimosAbertos('vps'), undefined);
    guardaAbertos('vps', abertos, marcaDosAbertos('vps'));
    assert.equal(ultimosAbertos('vps'), abertos);
    esquecerAbertos('vps');
    assert.equal(ultimosAbertos('vps'), undefined);
  });
});
