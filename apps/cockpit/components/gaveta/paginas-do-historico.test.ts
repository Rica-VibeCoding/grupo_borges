import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { Conversa, MensagemDaLeitura } from '@grupo_borges/cockpit-core/api';

import { aplicaMudanca, atualDaBase, cabeNoFiltro, chaveDoHistorico, estadoDoLote, juntaAnteriores, juntaNovas, juntaPagina, linhasDaVista, recompoeComeco } from './paginas-do-historico.ts';

const conversa = (id: string, atualizada_em: number, campos: Partial<Conversa> = {}): Conversa => ({
  id,
  titulo: `Conversa ${id}`,
  titulo_origem: 'ai',
  nota: null,
  atualizada_em,
  iniciada_em: null,
  turnos: 3,
  bytes: 100,
  estrela: false,
  concluida: false,
  atual: false,
  bloqueada: false,
  bloqueada_por: null,
  pendencia: null,
  ...campos,
});
const ids = (l: readonly { id?: string }[]) => l.map((c) => c.id);
const msg = (texto: string, id?: string): MensagemDaLeitura => ({ papel: 'agente', texto, em: null, ...(id ? { id } : {}) });

describe('chave do histórico', () => {
  it('separa agente e filtro, e junta buscas que só mudam caixa, acento e espaço', () => {
    assert.notEqual(chaveDoHistorico('a', 'todas', ''), chaveDoHistorico('b', 'todas', ''));
    assert.notEqual(chaveDoHistorico('a', 'todas', ''), chaveDoHistorico('a', 'estrela', ''));
    assert.equal(chaveDoHistorico('a', 'todas', '  Migração  cockpit '), chaveDoHistorico('a', 'todas', 'migracao cockpit'));
  });
});

describe('cabeNoFiltro', () => {
  it('concluída só em Concluídas; Especiais pede a estrela', () => {
    assert.equal(cabeNoFiltro({ concluida: true, estrela: true }, 'todas'), false);
    assert.equal(cabeNoFiltro({ concluida: true, estrela: false }, 'concluidas'), true);
    assert.equal(cabeNoFiltro({ concluida: false, estrela: false }, 'estrela'), false);
    assert.equal(cabeNoFiltro({ concluida: false, estrela: true }, 'estrela'), true);
  });

  it('a de agora, mesmo concluída, fica em Todas; em Especiais só com estrela (igual ao servidor)', () => {
    assert.equal(cabeNoFiltro({ concluida: true, estrela: false, atual: true }, 'todas'), true);
    assert.equal(cabeNoFiltro({ concluida: true, estrela: false, atual: true }, 'estrela'), false);
    assert.equal(cabeNoFiltro({ concluida: true, estrela: true, atual: true }, 'estrela'), true);
    assert.equal(cabeNoFiltro({ concluida: true, estrela: false, atual: true }, 'concluidas'), true);
  });
});

describe('a conversa de agora (conversa_atual) e as linhas', () => {
  it('atualDaBase prefere a conversa_atual; sem ela (API antiga), a marcada na página', () => {
    const fora = conversa('z', 1);
    assert.equal(atualDaBase({ itens: [conversa('a', 9)], conversaAtual: fora })?.id, 'z');
    assert.equal(atualDaBase({ itens: [conversa('a', 9, { atual: true })], conversaAtual: null }), null, 'null do servidor é nenhuma');
    assert.equal(atualDaBase({ itens: [conversa('a', 9), conversa('b', 8, { atual: true })] })?.id, 'b');
    assert.equal(atualDaBase(undefined), null);
  });

  it('a de agora nunca vira linha, nem marcada nem pelo id que a base deu', () => {
    const itens = [conversa('a', 9), conversa('b', 8), conversa('c', 7, { atual: true }), conversa('d', 6, { concluida: true })];
    assert.deepEqual(ids(linhasDaVista(itens, 'todas', 'b')), ['a']);
    assert.deepEqual(ids(linhasDaVista(itens, 'concluidas', null)), ['d']);
  });
});

describe('juntaPagina', () => {
  it('acrescenta no fim sem repetir id, nem dentro da própria página', () => {
    const r = juntaPagina([conversa('a', 3), conversa('b', 2)], [conversa('b', 2), conversa('c', 1), conversa('c', 1)]);
    assert.deepEqual(ids(r.itens), ['a', 'b', 'c']);
    assert.equal(r.novos, 1);
  });
});

describe('recompoeComeco', () => {
  const tela = [conversa('a', 50), conversa('b', 40), conversa('c', 30), conversa('d', 20), conversa('e', 10)];

  it('com uma página só, a nova vale inteira', () => {
    assert.deepEqual(ids(recompoeComeco(tela, [conversa('z', 60), conversa('a', 50)], 1, false)), ['z', 'a']);
  });

  it('com várias, a nova assume o começo, o resto segue sem repetir', () => {
    const r = recompoeComeco(tela, [conversa('c', 70), conversa('a', 50), conversa('b', 40)], 2, false);
    assert.deepEqual(ids(r), ['c', 'a', 'b', 'd', 'e']);
  });

  it('o que deveria estar no começo e não veio sai (excluída em outro lugar)', () => {
    const r = recompoeComeco(tela, [conversa('a', 50), conversa('c', 30)], 2, false);
    assert.deepEqual(ids(r), ['a', 'c', 'd', 'e']);
  });

  it('se a primeira já é o fim, ela é a lista inteira', () => {
    assert.deepEqual(ids(recompoeComeco(tela, [conversa('a', 50)], 3, true)), ['a']);
  });
});

describe('aplicaMudanca', () => {
  const lista = [conversa('a', 50), conversa('b', 40, { estrela: true }), conversa('c', 30)];

  it('troca os campos no lugar', () => {
    const r = aplicaMudanca(lista, { ...lista[0], titulo: 'Novo' }, 'todas', '', false);
    assert.equal(r[0].titulo, 'Novo');
    assert.equal(r.length, 3);
  });

  it('Concluída sai de Todas e entra, na ordem, em Concluídas', () => {
    const feita = { ...lista[1], concluida: true };
    assert.deepEqual(ids(aplicaMudanca(lista, feita, 'todas', '', false)), ['a', 'c']);
    const concluidas = [conversa('x', 60, { concluida: true }), conversa('y', 10, { concluida: true })];
    assert.deepEqual(ids(aplicaMudanca(concluidas, feita, 'concluidas', '', false)), ['x', 'b', 'y']);
  });

  it('não entra abaixo do trecho lido: a próxima página a traz', () => {
    const velha = conversa('v', 5, { estrela: true });
    assert.deepEqual(ids(aplicaMudanca(lista, velha, 'estrela', '', false)), ids(lista));
    assert.deepEqual(ids(aplicaMudanca(lista, velha, 'estrela', '', true)).at(-1), 'v');
  });

  it('numa busca, só entra o que casa com ela', () => {
    const outra = conversa('n', 45, { estrela: true, titulo: 'Deploy' });
    assert.deepEqual(ids(aplicaMudanca(lista, outra, 'todas', 'migracao', false)), ids(lista));
    assert.deepEqual(ids(aplicaMudanca(lista, outra, 'todas', 'deploy', false)), ['a', 'n', 'b', 'c']);
  });
});

describe('juntaAnteriores', () => {
  it('põe o lote antes, sem repetir por id', () => {
    const r = juntaAnteriores([msg('3', 'm3'), msg('4', 'm4')], [msg('1', 'm1'), msg('2', 'm2'), msg('3', 'm3')]);
    assert.deepEqual(r.map((m) => m.texto), ['1', '2', '3', '4']);
  });

  it('sem id, tira a sobreposição na emenda', () => {
    const r = juntaAnteriores([msg('c'), msg('d')], [msg('a'), msg('b'), msg('c')]);
    assert.deepEqual(r.map((m) => m.texto), ['a', 'b', 'c', 'd']);
  });

  it('sem sobreposição, junta tudo (mensagens iguais longe da emenda ficam)', () => {
    const r = juntaAnteriores([msg('ok'), msg('fim')], [msg('ok'), msg('meio')]);
    assert.deepEqual(r.map((m) => m.texto), ['ok', 'meio', 'ok', 'fim']);
  });
});

describe('juntaNovas', () => {
  it('emenda as novas no fim quando há id em comum', () => {
    const r = juntaNovas([msg('1', 'm1'), msg('2', 'm2')], [msg('2', 'm2'), msg('3', 'm3')]);
    assert.deepEqual(r?.map((m) => m.texto), ['1', '2', '3']);
  });

  it('sem id ou sem nada em comum (buraco), não emenda', () => {
    assert.equal(juntaNovas([msg('1')], [msg('2')]), null);
    assert.equal(juntaNovas([msg('1', 'm1')], [msg('9', 'm9')]), null);
  });
});

describe('estadoDoLote', () => {
  const base = { lida: true, falha: null, ida: null, fim: false, proximo: 'c1', paginas: 1 };
  it('diz cada estado da ponta da lista', () => {
    assert.equal(estadoDoLote({ ...base, lida: false }, 'mais'), 'nada');
    assert.equal(estadoDoLote(base, 'mais'), 'mais');
    assert.equal(estadoDoLote({ ...base, ida: 'mais' }, 'mais'), 'carregando');
    assert.equal(estadoDoLote({ ...base, falha: { onde: 'mais', cursor: false } }, 'mais'), 'falhou');
    assert.equal(estadoDoLote({ ...base, falha: { onde: 'mais', cursor: true } }, 'mais'), 'cursor');
    assert.equal(estadoDoLote({ ...base, proximo: null, fim: true, paginas: 3 }, 'mais'), 'fim');
  });
  it('lista que coube num lote não anuncia fim; falha dita em outro lugar não aparece', () => {
    assert.equal(estadoDoLote({ ...base, proximo: null, fim: true }, 'mais'), 'nada');
    assert.equal(estadoDoLote({ ...base, falha: { onde: 'revalida', cursor: false } }, 'mais', 'revalida'), 'mais');
  });
});
