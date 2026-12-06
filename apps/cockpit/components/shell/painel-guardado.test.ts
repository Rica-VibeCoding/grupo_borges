/**
 * O painel guardado por agente (28/09) — a semente que faz o chip do motor
 * nascer com o modelo de agora. A régua é a armadilha 3 do Pavan: o cache NÃO
 * pode ressuscitar o motor velho durante uma troca, nem depois dela.
 */
import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

import {
  definirTrocaEmCurso, esquecerPainel, painelGuardado, preaquecePainel, publicarPainel, sincronizarPainel,
  tomarPreaquecimento,
} from './sincronizacao-painel.ts';

const painel = (slug: string, modelo: string) =>
  ({ slug, model: { value: modelo, allowed: ['sonnet', 'haiku'] }, effort: { value: 'high', allowed: [] } }) as unknown as AgentPainelResponse;
const modeloGuardado = (slug: string) => painelGuardado(slug)?.model?.value ?? null;
const drenar = () => new Promise((resolve) => setImmediate(resolve));

/** Uma leitura do `/painel` que só volta quando o teste manda. */
function leituraPresa() {
  let soltar!: (p: AgentPainelResponse) => void;
  const buscar = () => new Promise<AgentPainelResponse>((resolve) => { soltar = resolve; });
  return { buscar, soltar: (p: AgentPainelResponse) => soltar(p) };
}

beforeEach(() => {
  definirTrocaEmCurso(() => false);
});

describe('painel guardado — a semente do chip do motor', () => {
  it('a leitura do chip e a publicação guardam; o chip que montar depois nasce com ela', async () => {
    const parar = sincronizarPainel('g1', async () => painel('g1', 'sonnet'), () => {}, () => {});
    await drenar();
    parar();
    assert.equal(modeloGuardado('g1'), 'sonnet');
    publicarPainel(painel('g1', 'haiku'), { fundo: true });
    assert.equal(modeloGuardado('g1'), 'haiku');
    assert.equal(painelGuardado('outro'), undefined, 'por slug: nada vaza para outro agente');
  });

  it('leitura que saiu ANTES de um esquecimento não guarda o que trouxe', async () => {
    const lenta = leituraPresa();
    const parar = sincronizarPainel('g2', lenta.buscar, () => {}, () => {});
    esquecerPainel('g2');
    lenta.soltar(painel('g2', 'sonnet'));
    await drenar();
    parar();
    assert.equal(painelGuardado('g2'), undefined);
  });

  it('troca em curso no servidor: o cache não semeia o motor velho, nem guarda leitura velha', async () => {
    publicarPainel(painel('g3', 'sonnet'));
    const emCurso = new Set<string>();
    definirTrocaEmCurso((slug) => emCurso.has(slug));
    const lenta = leituraPresa();
    const parar = sincronizarPainel('g3', lenta.buscar, () => {}, () => {});
    // O começo da troca esquece o agente (`troca-de-motor-cliente.ts`).
    emCurso.add('g3');
    esquecerPainel('g3');
    assert.equal(painelGuardado('g3'), undefined, 'o chip que montar agora não nasce no sonnet');
    lenta.soltar(painel('g3', 'sonnet'));
    await drenar();
    publicarPainel(painel('g3', 'sonnet'), { fundo: true });
    assert.equal(painelGuardado('g3'), undefined, 'leitura no meio da troca não entra');
    // O fim também esquece; a leitura seguinte, já fora da troca, vale.
    emCurso.delete('g3');
    esquecerPainel('g3');
    assert.equal(painelGuardado('g3'), undefined, 'troca encerrada: o sonnet não volta');
    const parar2 = sincronizarPainel('g3', async () => painel('g3', 'haiku'), () => {}, () => {});
    await drenar();
    parar2();
    parar();
    assert.equal(modeloGuardado('g3'), 'haiku');
  });

  it('preaquecimento no toque da tropa: guarda o painel e o chip toma a MESMA leitura, sem pedir outra', async () => {
    let pedidos = 0;
    const ler = async (slug: string) => { pedidos += 1; return painel(slug, 'sonnet'); };
    preaquecePainel('g7', ler);
    preaquecePainel('g7', ler);
    assert.equal(pedidos, 1, 'dois toques seguidos, uma leitura');
    await drenar();
    assert.equal(modeloGuardado('g7'), 'sonnet');
    const tomada = tomarPreaquecimento('g7');
    assert.ok(tomada);
    assert.equal((await tomada).model?.value, 'sonnet');
    assert.equal(tomarPreaquecimento('g7'), null, 'uma vez só');
    assert.equal(pedidos, 1);
  });

  it('preaquecimento velho (passou do prazo, ou houve troca no meio) não é tomado', async () => {
    let t = 0;
    const ler = async (slug: string) => painel(slug, 'sonnet');
    preaquecePainel('g8', ler, () => t);
    t = 3_000;
    assert.equal(tomarPreaquecimento('g8', () => t), null, 'passou do prazo');
    preaquecePainel('g9', ler);
    esquecerPainel('g9');
    await drenar();
    assert.equal(tomarPreaquecimento('g9'), null, 'troca depois do toque: a leitura descreve o motor de antes');
    assert.equal(painelGuardado('g9'), undefined);
  });

  it('publicação sem marca (gaveta, barra do chat) que saiu ANTES de uma troca não guarda o motor velho (review 28/09)', async () => {
    const gerado = (slug: string, modelo: string, em: number) => ({ ...painel(slug, modelo), generated_at: em }) as AgentPainelResponse;
    publicarPainel(gerado('g10', 'sonnet', 100));
    assert.equal(modeloGuardado('g10'), 'sonnet', 'sem troca nenhuma, a publicação vale');
    // Troca direta: o envio esquece o agente; a leitura da gaveta já estava na
    // rede (gerada no segundo 100, antes do POST) e volta DEPOIS dele.
    esquecerPainel('g10');
    publicarPainel(gerado('g10', 'sonnet', 100));
    assert.equal(painelGuardado('g10'), undefined, 'o motor velho não volta para o cache');
    // A leitura marcada, iniciada depois do esquecimento, vale — e passa a ser o piso.
    const parar = sincronizarPainel('g10', async () => gerado('g10', 'haiku', 101), () => {}, () => {});
    await drenar();
    parar();
    assert.equal(modeloGuardado('g10'), 'haiku');
    // Leitura velha da gaveta chegando por último não sobrescreve.
    publicarPainel(gerado('g10', 'sonnet', 100));
    publicarPainel(gerado('g10', 'sonnet', 101));
    assert.equal(modeloGuardado('g10'), 'haiku');
    // Publicação sem marca gerada DEPOIS do piso volta a valer.
    publicarPainel(gerado('g10', 'haiku', 102));
    assert.equal(painelGuardado('g10')?.generated_at, 102);
  });

});
