import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  abasDaCasa,
  energiaDe,
  faixaDaEnergia,
  FalhaDaEnergia,
  faixaDoQwen,
  intervaloDaEnergia,
  intervaloDoQwen,
  semMaquina,
  textoDaFalhaDoQwen,
  textoDoImpacto,
  trechosDaEnergia,
  type EnergiaMaquina,
} from './energia.ts';

function maq(parcial: Partial<EnergiaMaquina> & Pick<EnergiaMaquina, 'id' | 'nome'>): EnergiaMaquina {
  return { ligado: true, ligar: { pode: false, motivo: 'falta a tomada' }, em_andamento: null, ...parcial };
}

const ARSENAL = maq({ id: 'arsenal', nome: 'Arsenal' });
const PC = maq({ id: 'pc', nome: 'PC', ligado: false, ligar: { pode: true, motivo: null } });
const NOTE = maq({ id: 'note', nome: 'Note', ligado: false, ligar: { pode: false, motivo: 'liga só na mão' } });

test('faixa ligada oferece Desligar; desligada oferece Ligar', () => {
  assert.deepEqual(faixaDaEnergia(ARSENAL), { estado: 'Ligado', ligado: true, acao: 'desligar', motivo: null });
  assert.deepEqual(faixaDaEnergia(PC), { estado: 'Desligado', ligado: false, acao: 'ligar', motivo: null });
});

test('sem caminho de ligar, o Ligar fica desabilitado com o motivo escrito', () => {
  assert.equal(faixaDaEnergia({ ...ARSENAL, ligado: false }).motivo, 'falta a tomada');
  assert.equal(faixaDaEnergia(NOTE).motivo, 'liga só na mão');
  assert.equal(faixaDaEnergia({ ...NOTE, ligar: { pode: false, motivo: null } }).motivo, 'sem caminho para ligar');
});

test('ação em curso: sem botão, palavra com reticências, e a leitura acelera para 5 s', () => {
  assert.deepEqual(faixaDaEnergia({ ...ARSENAL, em_andamento: 'desligando' }).acao, null);
  assert.equal(faixaDaEnergia({ ...PC, em_andamento: 'ligando' }).estado, 'Ligando…');
  assert.equal(intervaloDaEnergia([ARSENAL, { ...PC, em_andamento: 'ligando' }]), 5_000);
  assert.equal(intervaloDaEnergia([ARSENAL, PC]), 15_000);
  assert.equal(intervaloDaEnergia(null), 15_000);
});

test('o que cai junto, em frases', () => {
  const agentes = ['Canário', 'Estúdio', 'Fluyt Com', 'Fluyt Fin', 'Fluyt Pós', 'Note'];
  assert.deepEqual(textoDoImpacto({ agentes, chromes: 1, em_uso: true, aviso: null }), [
    '6 agentes',
    '1 Chrome',
  ]);
  assert.deepEqual(textoDoImpacto({ agentes: [], chromes: 0, em_uso: null, aviso: null }), []);
});

test('linha da home: só ligado ou desligado', () => {
  assert.deepEqual(trechosDaEnergia(PC), [{ texto: 'desligado', alerta: false }]);
  assert.deepEqual(trechosDaEnergia(ARSENAL), [{ texto: 'ligado', alerta: false }]);
  assert.equal(trechosDaEnergia({ ...PC, em_andamento: 'ligando' })[0].texto, 'ligando…');
});

test('abas: remota com painel, depois as que só têm energia, a local por último', () => {
  const casa = [
    { id: 'arsenal', nome: 'Arsenal', local: false },
    { id: 'vps', nome: 'VPS', local: true },
  ];
  assert.deepEqual(
    abasDaCasa(casa, [ARSENAL, PC, NOTE]).map((a) => [a.id, a.energia, a.local]),
    [
      ['arsenal', true, false],
      ['pc', true, false],
      ['note', true, false],
      ['vps', false, true],
    ],
  );
  assert.equal(energiaDe({ id: 'x', nome: 'ARSENAL' }, [ARSENAL])?.id, 'arsenal');
  assert.equal(energiaDe({ id: 'vps', nome: 'VPS' }, [ARSENAL]), null);
});

test('Qwen: ligado oferece Desligar, desligado oferece Ligar, em curso fica sem botão', () => {
  assert.deepEqual(faixaDoQwen({ estado: 'ligado', em_andamento: null }), { estado: 'Ligado', acao: 'desligar' });
  assert.deepEqual(faixaDoQwen({ estado: 'desligado', em_andamento: null }), { estado: 'Desligado', acao: 'ligar' });
  assert.deepEqual(faixaDoQwen({ estado: 'ligando', em_andamento: null }), { estado: 'Ligando…', acao: null });
  assert.deepEqual(faixaDoQwen({ estado: 'desligado', em_andamento: 'ligando' }), { estado: 'Ligando…', acao: null });
  assert.deepEqual(faixaDoQwen({ estado: 'ligado', em_andamento: 'desligando' }), { estado: 'Desligando…', acao: null });
  assert.deepEqual(faixaDoQwen({ estado: 'pc_desligado', em_andamento: null }), { estado: 'PC sem resposta', acao: null });
});

test('Qwen: subindo ou descendo, relê a cada 5 s; parado, a cada 15 s', () => {
  assert.equal(intervaloDoQwen({ estado: 'ligando', em_andamento: null }), 5_000);
  assert.equal(intervaloDoQwen({ estado: 'ligado', em_andamento: 'desligando' }), 5_000);
  assert.equal(intervaloDoQwen({ estado: 'ligado', em_andamento: null }), 15_000);
  assert.equal(intervaloDoQwen(null), 15_000);
});

test('Qwen: erro em português — a API passa como veio, rede e teto viram frase da casa', () => {
  assert.equal(textoDaFalhaDoQwen(new FalhaDaEnergia('o PC está desligado')), 'o PC está desligado');
  assert.equal(textoDaFalhaDoQwen(new TypeError('Failed to fetch')), 'sem conexão com o servidor do cockpit');
  assert.equal(textoDaFalhaDoQwen(new DOMException('signal timed out', 'TimeoutError')), 'a leitura passou de 8 s');
  assert.equal(textoDaFalhaDoQwen(new DOMException('aborted', 'AbortError')), 'a leitura passou de 8 s');
  assert.equal(textoDaFalhaDoQwen(undefined), 'sem conexão com o servidor do cockpit');
});

test('sem conferir: "Conferindo…", sem botão, sem dizer desligado, e relê em 1,5 s', () => {
  const semSaber = { ...PC, conferido: false };
  assert.deepEqual(faixaDaEnergia(semSaber), { estado: 'Conferindo…', ligado: false, acao: null, motivo: null });
  assert.equal(trechosDaEnergia(semSaber)[0].texto, 'conferindo…');
  assert.equal(semMaquina(semSaber), false);
  assert.equal(semMaquina(PC), true);
  assert.equal(intervaloDaEnergia([ARSENAL, semSaber]), 1_500);
  assert.equal(faixaDaEnergia({ ...semSaber, em_andamento: 'ligando' }).estado, 'Ligando…');
});

test('Qwen sem conferir: "Conferindo…", sem botão, e relê em 1,5 s', () => {
  const q = { estado: 'pc_desligado' as const, em_andamento: null, conferido: false };
  assert.deepEqual(faixaDoQwen(q), { estado: 'Conferindo…', acao: null });
  assert.equal(intervaloDoQwen(q), 1_500);
  assert.equal(faixaDoQwen({ ...q, em_andamento: 'ligando' }).estado, 'Ligando…');
});
