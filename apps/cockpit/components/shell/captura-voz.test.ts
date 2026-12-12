import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { it } from 'node:test';
import * as jsx from 'react/jsx-runtime';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';
import * as modo from './modo-da-fala.ts';
import * as voz from './voz.ts';

// Renderiza a base, o slot do microfone e a captura reais sem montar o Next.
const vazio = () => null;
const modulos: Record<string, any> = {
  'react/jsx-runtime': jsx,
  'motion/react': { motion: { div: ({ children }: React.PropsWithChildren) => children } },
  'next/link': { default: vazio },
  '../ui/input-group': { InputGroupButton: 'button' },
  '../../lib/alvo-de-toque': {},
  './gaveta-anexo': { BotaoAnexo: vazio },
  './chip-do-motor': { ChipDoMotor: vazio },
  './troca-de-fileira': {},
  './modo-da-fala': modo,
  './voz': voz,
};
for (const nome of ['./icones', './captura-voz', './slots-da-base', './base-da-caixa']) {
  const fileName = nome + '.tsx';
  const { outputText } = ts.transpileModule(readFileSync(new URL(fileName, import.meta.url), 'utf8'), {
    fileName,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
  });
  new Function('require', 'exports', outputText)((id: string) => modulos[id], modulos[nome] = {});
}

function base(faseVoz: voz.FaseVoz, segundos = 0, dx = 0, dy = 0) {
  const gravador = { segundos, gesto: voz.gestoDe(dx, dy), progresso: voz.progressoDoGesto(dx, dy) };
  const html = renderToStaticMarkup(jsx.jsx(modulos['./base-da-caixa'].BaseDaCaixa, {
    faseVoz, gravador, modo: modo.modoDaFala({ faseVoz, falaFalhou: false }),
    vozAparencia: voz.aparenciaDaVoz(faseVoz, { segundos }), niveisVoz: [50], anexo: {},
  }));
  return { html, texto: html.replace(/<[^>]*>/g, '') };
}

it('base exibe m:ss desde o primeiro segundo e na virada do minuto', () => {
  for (const [segundos, tempo] of [[0, '0:00'], [59, '0:59'], [60, '1:00'], [607, '10:07']] as const) {
    assert.ok(base('gravando', segundos).texto.includes(tempo), 'faltou ' + tempo);
  }
});

it('gravando mostra pista e progresso do cadeado à metade da subida', () => {
  const { html, texto } = base('gravando', 7, 0, -voz.LIMIAR_TRAVA / 2);
  assert.match(texto, /‹ deslize para cancelar/);
  assert.ok(html.includes('data-onda="true"') && !html.includes('sr-only'));
  assert.ok(html.includes('var(--ck-state-running) 50%') && html.includes('data-trava="aberta"'));
});

it('no limiar o cadeado arma e orienta soltar', () => {
  const { html, texto } = base('gravando', 2, 0, -voz.LIMIAR_TRAVA);
  assert.match(texto, /solte para travar/);
  assert.ok(html.includes('data-trava="armada"') && texto.includes('✓'));
});

it('arrastar para cancelar não preenche o cadeado', () => {
  assert.equal(voz.progressoDoGesto(-voz.LIMIAR_CANCELA / 2, -10), 0);
  assert.match(base('cancelando', 2, -voz.LIMIAR_CANCELA).texto, /solte para descartar/);
});

it('travada conserva o tempo e os controles sem pistas de arraste', () => {
  const { html, texto } = base('travada', 75);
  assert.match(texto, /1:15/);
  assert.match(html, /Parar e revisar/);
  assert.match(html, /Descartar áudio/);
  assert.doesNotMatch(html, /data-trava|deslize/);
});

it('pedindo mostra espera visível sem cronômetro nem cadeado', () => {
  const { html, texto } = base('pedindo', 5);
  assert.match(html, /<span class="sr-only">liberando o microfone/);
  assert.ok(html.includes('data-onda="true"'));
  assert.doesNotMatch(html, /\d+:\d\d|data-trava/);
});
