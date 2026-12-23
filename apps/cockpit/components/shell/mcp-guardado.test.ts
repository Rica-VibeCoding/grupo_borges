/** A última lista de MCPs por agente: mostra na hora, sem ressuscitar o que uma
 *  mudança deixou velho. */
import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { McpServer } from '@grupo_borges/cockpit-core/api';

import { comecaMudancaDoMcp, depoisDaFalha, guardaMcp, marcaDoMcp, mcpGuardado } from './mcp-guardado.ts';

const lista = (id: string) => [{ kind: 'mcp_json', id, name: id, enabled: true }] as McpServer[];

describe('mcp guardado', () => {
  it('guarda por agente', () => {
    assert.equal(guardaMcp('a', lista('x'), marcaDoMcp('a')), true);
    assert.deepEqual(mcpGuardado('a'), lista('x'));
    assert.equal(mcpGuardado('outro'), undefined);
  });

  it('mudança invalida o guardado, e leitura que saiu antes ou durante não entra', () => {
    guardaMcp('b', lista('x'), marcaDoMcp('b'));
    const antes = marcaDoMcp('b');
    const termina = comecaMudancaDoMcp('b');
    assert.equal(mcpGuardado('b'), undefined);
    const durante = marcaDoMcp('b');
    assert.equal(guardaMcp('b', lista('x'), antes), false);
    assert.equal(guardaMcp('b', lista('x'), durante), false);
    termina();
    assert.equal(guardaMcp('b', lista('x'), durante), false);
    assert.equal(mcpGuardado('b'), undefined);
    assert.equal(guardaMcp('b', lista('y'), marcaDoMcp('b')), true);
  });

  it('duas mudanças juntas: só vale leitura depois das duas', () => {
    const a = comecaMudancaDoMcp('c');
    const b = comecaMudancaDoMcp('c');
    a();
    assert.equal(guardaMcp('c', lista('x'), marcaDoMcp('c')), false);
    b();
    assert.equal(guardaMcp('c', lista('x'), marcaDoMcp('c')), true);
  });
});

describe('depoisDaFalha', () => {
  it('com lista na tela ela fica; sem lista, é o erro inteiro', () => {
    assert.equal(depoisDaFalha('pronto'), 'pronto');
    assert.equal(depoisDaFalha('carregando'), 'indisponivel');
    assert.equal(depoisDaFalha('indisponivel'), 'indisponivel');
  });
});
