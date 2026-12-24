import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import {
  COMANDOS,
  avisoDoCheckpoint,
  comandoInerte,
  descreveComando,
  diagnosticaComando,
  faseDoCheckpoint,
  rotulaComando,
  type Comando,
} from './comandos-do-painel.ts';

const acha = (id: string): Comando => {
  const comando = COMANDOS.find((c) => c.id === id);
  if (!comando) throw new Error(`comando ${id} sumiu da lista`);
  return comando;
};

describe('a lista', () => {
  it('segue a prioridade que o Rica deu em 23/12; o checkpoint sai como /guardar, porque /checkpoint é do Claude Code', () => {
    assert.deepEqual(
      COMANDOS.map((c) => c.comando),
      ['/guardar', '/encerrar', '/compact'],
    );
  });

  it('nenhum dos que sobraram destrói, então nenhum confirma', () => {
    // Pedir segundo toque no `/compact` seria copiar a proteção sem o perigo —
    // o erro que a pressão longa do cockpit antigo cometia com o destrava.
    assert.deepEqual(
      COMANDOS.filter((c) => c.confirma).map((c) => c.id),
      [],
    );
  });

  it('dá a frase de largura cheia a quem confirma, e só a ele', () => {
    for (const comando of COMANDOS) {
      assert.equal(Boolean(comando.aviso), comando.confirma);
    }
  });
});

describe('rótulo', () => {
  it('em repouso é o comando sem a barra (Rica, 06/12); o literal continua saindo no terminal', () => {
    assert.equal(rotulaComando(acha('compact'), 'ocioso'), 'compact');
    assert.equal(acha('compact').comando, '/compact');
  });

  it('armado é sempre o curto, nunca a frase que não cabe no botão', () => {
    assert.equal(rotulaComando(acha('encerrar'), 'confirmando'), 'confirmar?');
  });

  it('com a espera do compact correndo, diz a espera', () => {
    assert.equal(rotulaComando(acha('compact'), 'aguardando'), 'compactando…');
  });
});

describe('nome acessível', () => {
  it('em repouso soma rótulo e descrição, rótulo primeiro (WCAG 2.5.3)', () => {
    const texto = descreveComando(acha('encerrar'), 'ocioso');
    assert.equal(texto.startsWith('encerrar: '), true);
    assert.match(texto, /salva memória/);
  });

  it('armado anuncia o que se perde — a frase que o botão não mostra', () => {
    const destroi: Comando = { ...acha('encerrar'), confirma: true, aviso: 'Confirmar? vai embora' };
    assert.equal(descreveComando(destroi, 'confirmando'), destroi.aviso);
  });

  it('fora do ocioso não promete o que a fase não está fazendo', () => {
    // "enviando… apaga o contexto desta conversa" seria a promessa errada no
    // instante errado.
    assert.equal(descreveComando(acha('encerrar'), 'enviando'), 'enviando…');
  });
});

describe('botão inerte', () => {
  it('sai de circulação enquanto envia e enquanto o compact corre', () => {
    assert.equal(comandoInerte('enviando'), true);
    assert.equal(comandoInerte('aguardando'), true);
  });

  it('volta a ser alvo no recibo — o segundo comando não espera o pisca', () => {
    assert.equal(comandoInerte('entregue'), false);
    assert.equal(comandoInerte('confirmando'), false);
    assert.equal(comandoInerte('ocioso'), false);
  });
});

describe('diagnóstico', () => {
  it('manda religar quando o pane recusou — o Destravar saiu da gaveta em 01/10', () => {
    const impedimento = diagnosticaComando(new Error('agent_pane_unavailable'), acha('compact'));
    assert.match(impedimento.saida, /desligue e ligue/);
  });

  it('nomeia o comando que falhou, não "a ação"', () => {
    assert.match(diagnosticaComando(new Error('500'), acha('compact')).resumo, /\/compact/);
  });

  it('detail desconhecido cai no caso geral, e ele continua acionável', () => {
    const impedimento = diagnosticaComando(new Error('coisa nova do back'), acha('encerrar'));
    assert.match(impedimento.resumo, /\/encerrar/);
    assert.match(impedimento.saida, /tente de novo/);
  });
});

describe('o checkpoint diz em que pé está (Rica, 24/12)', () => {
  const em = (fase: 'guardando' | 'esperando' | 'feito' | 'falhou', mudou = 2, motivo: string | null = null) => ({
    fase,
    motivo,
    mudou,
  });

  it('o estado do mod manda, mesmo sem toque nesta tela', () => {
    assert.equal(faseDoCheckpoint('ocioso', em('guardando'), null), 'guardando');
    assert.equal(faseDoCheckpoint('ocioso', null, null), 'ocioso');
  });

  it('o "falhou" de antes do toque não responde pelo pedido novo', () => {
    assert.equal(faseDoCheckpoint('enviando', em('falhou', 1), 1), 'enviando');
    assert.equal(faseDoCheckpoint('entregue', em('falhou', 1), 1), 'entregue');
    assert.equal(faseDoCheckpoint('entregue', em('guardando', 2), 1), 'guardando');
    assert.equal(faseDoCheckpoint('ocioso', em('falhou', 1), 1), 'ocioso', 'nem depois de a espera acabar');
  });

  it('só guardando trava o botão; esperando aceita novo toque', () => {
    assert.deepEqual(
      (['guardando', 'esperando', 'feito', 'falhou'] as const).map(comandoInerte),
      [true, false, false, false],
    );
  });

  it('só quem espera, falhou ou calou explica, e com o motivo', () => {
    const turno = avisoDoCheckpoint('esperando', em('esperando', 1, 'o turno em curso acabar'));
    assert.equal(turno?.titulo, 'Esperando o turno em curso acabar');
    const sub = avisoDoCheckpoint('esperando', em('esperando', 1, 'o subagente terminar: Revisa: o diff'));
    assert.equal(sub?.titulo, 'Esperando o subagente terminar');
    assert.match(sub?.detalhe ?? '', /^Revisa: o diff\./);
    assert.match(avisoDoCheckpoint('falhou', em('falhou', 1, 'nota reprovada'))?.detalhe ?? '', /nota reprovada/);
    assert.match(avisoDoCheckpoint('ocioso', null, true)?.titulo ?? '', /não respondeu/);
    assert.equal(avisoDoCheckpoint('ocioso', null), null);
  });

  it('cada etapa diz numa linha o que está acontecendo', () => {
    const linha = (etapa?: string) => avisoDoCheckpoint('guardando', { ...em('guardando'), etapa })?.titulo;
    assert.equal(avisoDoCheckpoint('entregue', null)?.titulo, 'Pedindo ao agente');
    assert.equal(linha('preparando'), 'Escrevendo a nota da conversa');
    assert.equal(linha('limpando'), 'Nota pronta, limpando a conversa');
    assert.equal(linha('limpo'), 'Entregando a nota ao agente');
    assert.equal(linha(), 'Guardando a conversa', 'API antiga, sem etapa');
    assert.equal(avisoDoCheckpoint('feito', em('feito'))?.marca, 'feito');
  });
});
