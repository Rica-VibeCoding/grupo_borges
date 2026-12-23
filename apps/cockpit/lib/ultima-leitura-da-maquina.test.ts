/** A tela da máquina nasce com a última leitura DAQUELA máquina. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { Abertos, Resumo } from './maquinas.ts';
import { guardaAbertos, guardaResumo, ultimoResumo, ultimosAbertos } from './ultima-leitura-da-maquina.ts';

describe('última leitura da máquina', () => {
  it('guarda resumo e abertos por máquina, o mais novo vence', () => {
    assert.equal(ultimoResumo('pc'), undefined);
    guardaResumo('pc', { online: false, motivo: 'a' });
    const novo: Resumo = { online: false, motivo: 'b' };
    guardaResumo('pc', novo);
    const abertos: Abertos = { observado_desde: 1, itens: [] };
    guardaAbertos('pc', abertos);
    assert.equal(ultimoResumo('pc'), novo);
    assert.equal(ultimosAbertos('pc'), abertos);
    assert.equal(ultimoResumo('note'), undefined);
    assert.equal(ultimosAbertos('note'), undefined);
  });

  it('lista esquecida (fechou item ou a leitura falhou) não volta', () => {
    guardaAbertos('vps', { observado_desde: 1, itens: [] });
    guardaAbertos('vps', undefined);
    assert.equal(ultimosAbertos('vps'), undefined);
  });
});
