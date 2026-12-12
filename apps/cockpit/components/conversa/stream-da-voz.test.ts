import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { test } from 'node:test';

import * as retomada from './retomada-da-conversa.ts';
import * as janela from '../../lib/preaquece-conversa.ts';
import * as cache from '../../lib/spike/canario-stream-cache.ts';
import type { UseCanarioStreamOptions } from '../../lib/spike/use-canario-stream.ts';

const ts = createRequire(import.meta.url)('typescript');
function carrega(arquivo: string, deps: Record<string, unknown>) {
  const fonte = readFileSync(new URL(arquivo, import.meta.url), 'utf8');
  const js = ts.transpileModule(fonte, { compilerOptions: { module: ts.ModuleKind.CommonJS } }).outputText;
  const modulo = { exports: {} as any };
  new Function('require', 'module', 'exports', js)((nome: string) => deps[nome], modulo, modulo.exports);
  return modulo.exports;
}

function monta() {
  const urls: string[] = [];
  let fechadas = 0;
  class Fonte {
    onerror = null;
    constructor(url: string) { urls.push(url); }
    addEventListener() {}
    close() { fechadas++; }
  }
  let solta = () => {};
  const react = {
    useMemo: (fn: () => unknown) => fn(),
    useEffect() {},
    useRef: (current: unknown) => ({ current }),
    useState: (valor: unknown) => [valor],
    useSyncExternalStore(assina: (fn: () => void) => () => void, le: () => unknown) {
      solta();
      solta = assina(() => {});
      return le();
    },
  };
  const { useCanarioStream } = carrega('../../lib/spike/use-canario-stream.ts', {
    react, './canario-stream-cache.ts': cache,
  });
  // Executa os dois hooks até a assinatura real, sem montar o áudio e o microfone.
  const assinou = new Error('assinou');
  const { useModoConversa } = carrega('./use-modo-conversa.ts', {
    react,
    '@/lib/preaquece-conversa': janela,
    './use-aba-escondida': { useEscondida: () => false },
    './use-preferencias-conversa': { useCorteDaResposta() {} },
    './fala-da-vez': {},
    './fala-devolvida': {},
    '@/lib/spike/use-canario-stream': {
      useCanarioStream(opcoes: UseCanarioStreamOptions) {
        useCanarioStream({ ...opcoes, eventSourceConstructor: Fonte });
        throw assinou;
      },
    },
  });
  const voz = (ativa: boolean) =>
    assert.throws(() => useModoConversa('pavan', false, false, !ativa), e => e === assinou);
  return { urls, voz, fechadas: () => fechadas, opcoes: { slug: 'pavan', recentes: true, eventSourceConstructor: Fonte } };
}

test('chat e voz compartilham um SSE mesmo com limites diferentes', t => {
  t.after(() => cache.canarioStreamCache.disposeAll());
  const { urls, voz, opcoes } = monta();
  const chat = cache.canarioStreamCache.get({ ...opcoes, limit: janela.JANELA_INICIAL });
  chat.subscribe(() => {});
  voz(true);
  cache.canarioStreamCache.get({ ...opcoes, limit: 500 }).subscribe(() => {});
  assert.equal(urls.length, 1);
  assert.notEqual(cache.canarioStreamCache.get({ ...opcoes, sessionId: 'outra' }), chat);
});

test('voz inativa não abre o SSE e sai da assinatura ao voltar ao chat', t => {
  t.after(() => cache.canarioStreamCache.disposeAll());
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const { urls, voz, fechadas } = monta();
  voz(false);
  assert.equal(urls.length, 0);
  voz(true);
  assert.equal(urls.length, 1);
  assert.match(urls[0], /limit=40&/);
  voz(false);
  t.mock.timers.tick(5_000);
  assert.equal(fechadas(), 1);
  assert.equal(urls.length, 1);
});

test('só a marca de retomada anterior à janela pede 500 por HTTP', () => {
  const pedidos: number[][] = [];
  const stream = {
    status: 'live', geracao: 3, messages: [{ id: 10 }, { id: 11 }],
    completarHistorico: async (...args: number[]) => { pedidos.push(args); },
  };
  const { useRetomadaDaConversa } = carrega('./use-retomada-da-conversa.ts', {
    './retomada-da-conversa': retomada,
    react: {
      useState: (valor: unknown) => [estados.shift() ?? valor, () => {}],
      useCallback: (fn: unknown) => fn,
      useMemo: (fn: () => unknown) => fn(),
      useEffect: (fn: () => unknown) => fn(),
      useRef: (current: unknown) => ({ current }),
    },
  });
  const estados: unknown[] = [];
  const render = (ouvidoAte?: number) => {
    estados.push(ouvidoAte === undefined ? null : { ouvidoAte });
    return useRetomadaDaConversa({ slug: 'pavan', stream, estado: 'parado' });
  };
  assert.equal(render().buscando, false);
  assert.equal(render(10).buscando, false);
  assert.deepEqual(pedidos, []);
  assert.equal(render(5).buscando, true);
  assert.deepEqual(pedidos, [[3, 500]]);
});
