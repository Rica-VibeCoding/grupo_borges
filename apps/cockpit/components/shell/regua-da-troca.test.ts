import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { ModeloDoCatalogo, PassoDaTroca, TrocaDeMotor } from '@grupo_borges/cockpit-core/cockpit-types';

import {
  RESULTADO_VALE_MS,
  achaNoCatalogo,
  ehAQuente,
  escolhaInicial,
  esforcoQueCabe,
  formataDuracao,
  linhasDosPassos,
  mesmaEscolha,
  modeloAoVoltar,
  momentoDaTela,
  previsaoDoAplicar,
  progresso,
  resumoDaFalha,
  resumoDoPronto,
} from './regua-da-troca.ts';

const modelo = (m: Partial<ModeloDoCatalogo> & { modelo: string }): ModeloDoCatalogo => ({
  nome: m.modelo, modelo_resolvido: m.modelo.replace(/\[1m\]$/, ''), esforcos: ['low', 'medium', 'high', 'xhigh', 'max'],
  esforcos_aplicaveis: ['low', 'medium', 'high', 'xhigh', 'max'], recomendado: false, ...m,
});

const CODEX = [
  modelo({ modelo: 'gpt-6.2-sol[1m]', nome: 'GPT-6.2 Sol', recomendado: true }),
  modelo({ modelo: 'gpt-6-astra[1m]', nome: 'GPT-6 Astra' }),
];
const ANTHROPIC = [
  modelo({ modelo: 'opus', nome: 'Claude Opus 5.5', modelo_resolvido: 'claude-opus-5-5' }),
  modelo({ modelo: 'haiku', nome: 'Claude Haiku 5.5', modelo_resolvido: 'claude-haiku-5-5', esforcos_aplicaveis: ['low', 'medium'] }),
];
const OPENCODE = [modelo({ modelo: 'deepseek-v4.1-flash[1m]', nome: 'DeepSeek V4.1 Flash', esforcos_aplicaveis: ['low', 'high', 'max'] })];
const CATALOGOS = { anthropic: ANTHROPIC, 'codex-proxy': CODEX, opencode: OPENCODE };

const NOMES = ['conferida', 'turno_livre', 'gravada', 'desligado', 'subindo', 'confirmada'] as const;

function troca(passos: Partial<Record<(typeof NOMES)[number], Partial<PassoDaTroca>>>, extra: Partial<TrocaDeMotor> = {}): TrocaDeMotor {
  return {
    id: 'op-1', slug: 'pavan',
    escolha: { familia: 'codex-proxy', modelo: 'gpt-6.2-sol[1m]', esforco: 'high', force: false },
    estado: 'andando', modelo_confirmado: null, criada_em: 1_000, encerrada_em: null,
    passos: NOMES.map((nome) => ({ nome, estado: 'pendente', detalhe: '', timestamp: 1_000, ...passos[nome] })),
    ...extra,
  };
}

describe('catálogo e escolha', () => {
  it('acha o modelo pelo alias, pelo id com [1m] e pelo resolvido', () => {
    assert.equal(achaNoCatalogo(CODEX, 'gpt-6.2-sol')?.nome, 'GPT-6.2 Sol');
    assert.equal(achaNoCatalogo(CODEX, 'GPT-6.2-SOL[1m]')?.nome, 'GPT-6.2 Sol');
    assert.equal(achaNoCatalogo(ANTHROPIC, 'claude-opus-5-5')?.modelo, 'opus');
    assert.equal(achaNoCatalogo(CODEX, 'gpt-9'), null);
  });

  it('o esforço sobrevive à troca de modelo quando cabe; senão médio; senão alto; senão o primeiro aceito', () => {
    assert.equal(esforcoQueCabe(CODEX[0]!, 'xhigh'), 'xhigh');
    assert.equal(esforcoQueCabe(OPENCODE[0]!, 'medium'), 'high');
    assert.equal(esforcoQueCabe(ANTHROPIC[1]!, 'max'), 'medium');
    assert.equal(esforcoQueCabe(CODEX[0]!, null), 'medium');
  });

  it('a gaveta abre no motor de agora; modelo fora do catálogo cai no recomendado', () => {
    assert.deepEqual(
      escolhaInicial(CATALOGOS, { familia: 'codex-proxy', modelo: 'gpt-6-astra[1m]', esforco: 'max' }),
      { familia: 'codex-proxy', modelo: 'gpt-6-astra[1m]', esforco: 'max' },
    );
    assert.deepEqual(
      escolhaInicial(CATALOGOS, { familia: 'codex-proxy', modelo: 'gpt-5-velho', esforco: null }),
      { familia: 'codex-proxy', modelo: 'gpt-6.2-sol[1m]', esforco: 'medium' },
    );
    assert.equal(escolhaInicial({}, { familia: 'opencode', modelo: null, esforco: null }), null);
  });

  it('volta ao último modelo da família pelo alias', () => {
    assert.equal(modeloAoVoltar(CODEX, 'gpt-6-astra[1m]')?.modelo, 'gpt-6-astra[1m]');
  });

  it('volta ao último modelo da família atual quando o modelo em uso não está no catálogo', () => {
    const ultimo = 'gpt-6-astra';
    assert.equal(modeloAoVoltar(CODEX, 'gpt-5-velho', ultimo), CODEX[1]);
    assert.equal(modeloAoVoltar(CODEX, null, ultimo), CODEX[1]);
    assert.equal(modeloAoVoltar(CODEX, 'gpt-6.2-sol', ultimo), CODEX[0]);
  });

  it('a gaveta abre no último modelo da família atual quando o modelo em uso não está no catálogo', () => {
    for (const modelo of [null, 'gpt-5-velho']) {
      assert.deepEqual(
        escolhaInicial(CATALOGOS, { familia: 'codex-proxy', modelo, esforco: 'max' }, { 'codex-proxy': 'gpt-6-astra' }),
        { familia: 'codex-proxy', modelo: 'gpt-6-astra[1m]', esforco: 'max' },
      );
    }
  });

  it('seleciona o modelo padrão Anthropic pelo id resolvido', () => {
    assert.equal(modeloAoVoltar([ANTHROPIC[1]!, ANTHROPIC[0]!], 'claude-opus-5-5')?.modelo, 'opus');
  });

  it('sem o último modelo no catálogo, escolhe o recomendado ou o primeiro', () => {
    assert.equal(modeloAoVoltar(CODEX, 'gpt-5-velho'), CODEX[0]);
    assert.equal(modeloAoVoltar(ANTHROPIC, undefined), ANTHROPIC[0]);
    assert.equal(modeloAoVoltar([], 'opus'), null);
  });

  it('Aplicar só vale para escolha diferente da de agora', () => {
    const agora = { familia: 'codex-proxy' as const, modelo: 'gpt-6.2-sol', esforco: 'high' };
    assert.equal(mesmaEscolha({ familia: 'codex-proxy', modelo: 'gpt-6.2-sol[1m]', esforco: 'high' }, agora, CODEX), true);
    assert.equal(mesmaEscolha({ familia: 'codex-proxy', modelo: 'gpt-6.2-sol[1m]', esforco: 'max' }, agora, CODEX), false);
    assert.equal(mesmaEscolha({ familia: 'anthropic', modelo: 'opus', esforco: 'high' }, agora, CODEX), false);
  });

  it('a frase sob o Aplicar conta o que vai acontecer', () => {
    assert.equal(previsaoDoAplicar('Pavan', 'GPT-6.2 Sol', 'high', false, true), 'Pavan religa no GPT-6.2 Sol, esforço alto. Uns 15 s.');
    assert.equal(previsaoDoAplicar('Pavan', 'GPT-6.2 Sol', 'high', false, false), 'Pavan sobe no GPT-6.2 Sol, esforço alto. Uns 15 s.');
    assert.match(previsaoDoAplicar('Pavan', 'Claude Opus 5.5', 'max', true, true), /^Troca na sessão aberta, sem religar/);
  });
});

describe('os quatro momentos', () => {
  const agora = 100_000;
  it('sem troca, ou troca dispensada, ou resultado velho: Escolher', () => {
    assert.equal(momentoDaTela(null, agora, null), 'escolher');
    const ok = troca({}, { estado: 'ok', encerrada_em: agora - 1_000 });
    assert.equal(momentoDaTela(ok, agora, 'op-1'), 'escolher');
    assert.equal(momentoDaTela(ok, agora + RESULTADO_VALE_MS + 1_000, null), 'escolher');
  });

  it('andando é Acompanhar mesmo dispensada (a dispensa é do resultado)', () => {
    assert.equal(momentoDaTela(troca({}), agora, 'op-1'), 'acompanhar');
  });

  it('encerrada recente: Pronto ou Falhou, como o servidor marcou', () => {
    assert.equal(momentoDaTela(troca({}, { estado: 'ok', encerrada_em: agora }), agora, null), 'pronto');
    assert.equal(momentoDaTela(troca({}, { estado: 'falhou', encerrada_em: agora }), agora, null), 'falhou');
  });
});

describe('os passos', () => {
  it('formata a duração como a tela pede', () => {
    assert.equal(formataDuracao(200), '0,2 s');
    assert.equal(formataDuracao(14_300), '14 s');
    assert.equal(formataDuracao(65_000), '1 min 5 s');
    assert.equal(formataDuracao(-5), '0,0 s');
  });

  it('cada passo leva o tempo desde o anterior; o em voo conta até agora; pendente não tem tempo', () => {
    const t = troca({
      conferida: { estado: 'ok', timestamp: 1_200, detalhe: 'Família, modelo e esforço conferidos.' },
      turno_livre: { estado: 'ok', timestamp: 1_300, detalhe: 'Agente livre.' },
      gravada: { estado: 'ok', timestamp: 1_600 },
      desligado: { estado: 'ok', timestamp: 3_000, detalhe: 'Agente desligado.' },
      subindo: { estado: 'andando', timestamp: 3_000, detalhe: 'Disparando o boot da frota.' },
    });
    const linhas = linhasDosPassos(t, 'Pavan', 9_000);
    assert.deepEqual(linhas.map((l) => l.tempo), ['0,2 s', '0,1 s', '0,3 s', '1,4 s', '6,0 s', null]);
    assert.deepEqual(linhas.map((l) => l.rotulo), ['Escolha conferida', 'Turno livre', 'Motor gravado', 'Pavan desligado', 'Subindo', 'Confirmar o modelo']);
  });

  it('detalhe aparece no passo em voo, no que falhou e no modelo confirmado; o resto fica quieto', () => {
    const t = troca({
      conferida: { estado: 'ok', detalhe: 'Família, modelo e esforço conferidos.' },
      subindo: { estado: 'ok', detalhe: 'Boot disparado.' },
      confirmada: { estado: 'ok', detalhe: 'Modelo confirmado pelo Claude Code: gpt-6.2-sol.' },
    });
    const linhas = linhasDosPassos(t, 'Pavan', 0);
    assert.equal(linhas[0]!.detalhe, null);
    assert.equal(linhas[4]!.detalhe, null);
    assert.equal(linhas[5]!.detalhe, 'Modelo confirmado pelo Claude Code: gpt-6.2-sol.');
  });

  it('plano B do boot aparece mesmo com o passo ok', () => {
    const t = troca({ subindo: { estado: 'ok', detalhe: 'Fallback no boot: gpt-6.2-sol → gpt-6-astra' } });
    assert.match(linhasDosPassos(t, 'Pavan', 0)[4]!.detalhe ?? '', /^Fallback/);
  });

  it('tipo quente vale com texto novo e sem previsão de sessão mantida', () => {
    const t = troca({ desligado: { estado: 'ok', detalhe: 'A sessão segue ativa.' } }, { tipo: 'quente' });
    assert.equal(ehAQuente(t), true);
  });

  it('tipo boot prevalece sobre o detalhe e a previsão de troca a quente', () => {
    const passos = { subindo: { estado: 'andando' as const, detalhe: 'Aplicando na sessão aberta.' } };
    assert.equal(ehAQuente(troca(passos, { tipo: 'boot' }), true), false);
    assert.equal(ehAQuente(troca(passos, { tipo: null })), true);
  });

  it('troca a quente (Anthropic com a sessão aberta) não diz que desligou', () => {
    const t = troca({
      desligado: { estado: 'ok', detalhe: 'Sessão Anthropic mantida.' },
      subindo: { estado: 'andando', detalhe: 'Aplicando na sessão aberta.' },
    });
    assert.equal(ehAQuente(t), true);
    const linhas = linhasDosPassos(t, 'Pavan', 0);
    assert.equal(linhas[3]!.rotulo, 'Sessão mantida');
    assert.equal(linhas[4]!.rotulo, 'Aplicando na sessão');
    // Antes do servidor chegar lá, vale a previsão da tela.
    assert.equal(linhasDosPassos(troca({}), 'Pavan', 0, true)[3]!.rotulo, 'Manter a sessão');
    assert.equal(linhasDosPassos(troca({}), 'Pavan', 0, false)[3]!.rotulo, 'Desligar Pavan');
  });

  it('o progresso conta os passos feitos', () => {
    assert.equal(progresso(troca({ conferida: { estado: 'ok' }, turno_livre: { estado: 'ok' }, gravada: { estado: 'ok' } })), 0.5);
  });
});

describe('fim', () => {
  const rotula = (id: string) => (id === 'gpt-5.6-sol' ? 'GPT-5.6 Sol' : id);

  it('Pronto diz onde o agente está, o esforço, a hora e quanto levou', () => {
    // 13:22 em São Paulo = 16:22 UTC.
    const fim = Date.UTC(2026, 11, 6, 16, 22, 0);
    const t = troca({}, { estado: 'ok', criada_em: fim - 14_000, encerrada_em: fim });
    assert.deepEqual(resumoDoPronto(t, 'GPT-6.2 Sol', 'Pavan'), {
      titulo: 'Pavan está no GPT-6.2 Sol',
      texto: 'Esforço alto · confirmado às 13:22 em 14 s',
    });
  });

  it('subiu no modelo errado: diz em qual subiu e oferece tentar de novo', () => {
    const t = troca({ confirmada: { estado: 'falhou', detalhe: 'Subiu gpt-5.6-sol. Esperado: gpt-6.2-sol.' } }, { estado: 'falhou', modelo_confirmado: 'gpt-5.6-sol' });
    assert.deepEqual(resumoDaFalha(t, 'Pavan', true, rotula), {
      titulo: 'Subiu no modelo errado', texto: 'Pavan está no ar, mas no GPT-5.6 Sol', acao: 'tentar',
    });
  });

  it('agente no chão depois da falha: Ligar no lugar de Tentar de novo', () => {
    const t = troca({ subindo: { estado: 'falhou', detalhe: 'O boot da frota não foi disparado.' } }, { estado: 'falhou' });
    const falha = resumoDaFalha(t, 'Pavan', false, rotula);
    assert.equal(falha.titulo, 'Pavan está fora do ar');
    assert.equal(falha.acao, 'ligar');
  });

  it('turno que começou no meio: nada mudou, e tentar de novo pergunta', () => {
    const t = troca({ turno_livre: { estado: 'falhou', detalhe: 'O agente iniciou um turno. A troca exige confirmação.' } }, { estado: 'falhou' });
    assert.equal(resumoDaFalha(t, 'Pavan', true, rotula).titulo, 'Pavan começou um turno');
  });

  it('modelo não confirmado e falha genérica levam o detalhe do servidor', () => {
    const semRelato = troca({ confirmada: { estado: 'falhou', detalhe: 'Claude Code não confirmou o modelo em 60 s.' } }, { estado: 'falhou' });
    assert.equal(resumoDaFalha(semRelato, 'Pavan', true, rotula).titulo, 'O modelo não foi confirmado');
    const desligar = troca({ desligado: { estado: 'falhou', detalhe: 'O desligamento do agente não terminou.' } }, { estado: 'falhou' });
    assert.equal(resumoDaFalha(desligar, 'Pavan', true, rotula).texto, 'O desligamento do agente não terminou.');
  });
});
