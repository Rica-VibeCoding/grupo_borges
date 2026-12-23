import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import {
  ITENS_DA_FAIXA,
  descreveNova,
  rotulaNova,
  rotulosDaFaixa,
} from './comandos-do-painel.ts';

describe('a faixa acima do composer (Rica, 23/12)', () => {
  it('tem quatro itens, por prioridade, com a Nova na ponta direita', () => {
    assert.deepEqual([...ITENS_DA_FAIXA], ['checkpoint', 'encerrar', 'compact', 'nova']);
    assert.deepEqual(rotulosDaFaixa(), ['checkpoint', 'encerrar', 'compact', 'nova']);
  });

  it('nenhum rótulo leva a barra, e todos são minúsculos', () => {
    for (const rotulo of rotulosDaFaixa()) {
      assert.equal(rotulo.includes('/'), false, rotulo);
      assert.equal(rotulo, rotulo.toLowerCase());
    }
  });

  it('a Nova ocupada diz só "interromper"; a frase inteira vai no nome acessível', () => {
    assert.equal(rotulaNova(false, true), 'interromper');
    assert.equal(rotulaNova(true, true), 'abrindo…');
    assert.match(descreveNova(false, true), /^interromper e abrir uma conversa nova$/);
  });

  it('o nome acessível da Nova contém o rótulo visível (WCAG 2.5.3)', () => {
    for (const [enviando, interrompe] of [[false, false], [false, true], [true, false]] as const) {
      const visivel = rotulaNova(enviando, interrompe).replace('…', '');
      assert.equal(descreveNova(enviando, interrompe).includes(visivel), true, visivel);
    }
  });
});
