import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { it } from 'node:test';
import ts from 'typescript';
import * as comandos from './comandos-do-cockpit.ts';
import * as modo from './modo-da-fala.ts';
import type { FaseVoz } from './voz.ts';

// Executa o submit do Composer e o keydown do CampoDoComposer com a mesma
// porta de saída. O JSX só recolhe as props, sem montar a frota e o feed.
function compila(nome: string) {
  const fonte = readFileSync(new URL(nome, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(fonte, {
    fileName: nome,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  return new Function('require', 'exports', outputText + '\nreturn exports;');
}
const composer = compila('./composer.tsx');
const campo = compila('./campo-do-composer.tsx');

function monta(faseVoz: FaseVoz, lateral = false) {
  const enviados: string[] = [];
  const props: Record<string, any> = {};
  function jsx(tipo: string, p: object) { props[tipo] = p; }
  const modulos: Record<string, unknown> = {
    react: {
      useRef: (current: unknown) => ({ current }), useId() {}, useEffect() {},
      useState: (inicial: unknown) => [inicial, () => {}],
    },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    'motion/react': { motion: { textarea: 'textarea' } },
    '../../lib/lateral': {
      usaLateral: () => ({ aberta: lateral, trocas: [] }),
      perguntar: (_slug: string, texto: string) => enviados.push(texto),
    },
    '../../lib/usa-rascunho': { usaRascunho: () => ['ditado', () => {}, 'stt', () => {}] },
    '../../lib/usa-anexo': { usaAnexo: () => ({}), arquivoRetido: () => null },
    './usa-pesquisa': { usaPesquisaAtiva() {} },
    './usa-turno-do-agente': { usaTurnoDoAgente: () => ({}) },
    './usa-teclado-touch': { usaTecladoTouch: () => false },
    './usa-forma-da-caixa': { usaAlturaDoCampo() {}, usaMiniaturaRecolhida() {} },
    './modo-da-fala': modo,
    './comandos-do-cockpit': comandos,
    './usa-envio-do-composer': {
      usaEnvioDoComposer: () => ({
        voz: { faseVoz, modo: modo.modoDaFala({ faseVoz, falaFalhou: false }) },
        estadoCompact: { fase: 'ocioso' },
        enviar: async (texto: string) => enviados.push(texto),
      }),
    },
    './caixa-do-composer': { CaixaDoComposer: 'caixa' },
    './campo-do-composer': { CampoDoComposer: 'campo' },
    './base-da-caixa': { BaseDaCaixa: 'base' },
  };
  const importa = (id: string) => modulos[id] ?? {};
  composer(importa, {}).Composer({ agentSlug: 'teste' });
  campo(importa, {}).CampoDoComposer(props.campo);
  return {
    enviados, visivel: props.base.despachoEmCena,
    enviar: () => props.caixa.aoSubmeter({ preventDefault() {} }),
    enter: (nativeEvent = {}) => props.textarea.onKeyDown({ key: 'Enter', nativeEvent, preventDefault() {} }),
  };
}

for (const gesto of ['enviar', 'enter'] as const) {
  it(`${gesto} durante transcrevendo não despacha o provisório`, () => {
    for (const lateral of [false, true]) {
      const tela = monta('transcrevendo', lateral);
      tela[gesto]();
      assert.deepEqual(tela.enviados, []);
      assert.equal(tela.visivel, false);
    }
  });
  it(`${gesto} volta a despachar após a transcrição`, () => {
    const tela = monta('ociosa');
    assert.equal(tela.visivel, true);
    tela[gesto]();
    assert.deepEqual(tela.enviados, ['ditado']);
  });
}

it('Enter do IME continua sem enviar', () => {
  const tela = monta('ociosa');
  tela.enter({ isComposing: true });
  tela.enter({ isComposing: false, keyCode: 229 });
  assert.deepEqual(tela.enviados, []);
});
