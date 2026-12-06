import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import { alternarAoToque, ler } from '../../lib/lateral.ts';
import {
  ITENS_DA_FAIXA,
  descreveNova,
  rotulaNova,
  rotulosDaFaixa,
} from './comandos-do-painel.ts';

describe('a faixa acima do composer (Rica, 06/12, prévia A)', () => {
  it('tem quatro itens, na ordem lateral · compact · encerrar · nova', () => {
    assert.deepEqual([...ITENS_DA_FAIXA], ['lateral', 'compact', 'encerrar', 'nova']);
    assert.deepEqual(rotulosDaFaixa(), ['lateral', 'compact', 'encerrar', 'nova']);
  });

  it('nenhum rótulo leva a barra, e todos são minúsculos', () => {
    for (const rotulo of rotulosDaFaixa()) {
      assert.equal(rotulo.includes('/'), false, rotulo);
      assert.equal(rotulo, rotulo.toLowerCase());
    }
  });

  it('a pílula foca a caixa só ao abrir a lateral', () => {
    const slug = 'teste-foco-da-lateral';
    const focos: boolean[] = [];
    const focar = () => focos.push(ler(slug).aberta);

    alternarAoToque(slug, focar);
    assert.equal(ler(slug).aberta, true);
    alternarAoToque(slug, focar);
    assert.equal(ler(slug).aberta, false);
    assert.deepEqual(focos, [true]);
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
