import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { it } from 'node:test';
import ts from 'typescript';
import * as modo from './modo-da-fala.ts';
import * as voz from './voz.ts';
import type { usaVozDoComposer } from './usa-voz-do-composer.ts';

const drena = () => new Promise<void>((resolve) => setImmediate(resolve));
const dedo = { preventDefault() {}, currentTarget: {} } as React.PointerEvent;

// Exercita os hooks e o despacho por arquivo juntos, sem DOM nem microfone real.
function monta(negado = false) {
  const valores: unknown[] = [];
  let indice = 0;
  let aberto = false;
  let segundo: () => void;
  const modulos: Record<string, any> = {
    react: {
      useCallback: (fn: unknown) => fn,
      useEffect() {},
      useSyncExternalStore: (_: unknown, ler: () => unknown) => ler(),
      useLayoutEffect() {},
      useRef: (current: unknown) => valores[indice++] ??= { current },
      useState(inicial: unknown) {
        const i = indice++;
        if (!(i in valores)) valores[i] = typeof inicial === 'function' ? inicial() : inicial;
        return [valores[i], (v: unknown) => {
          valores[i] = typeof v === 'function' ? v(valores[i]) : v;
        }];
      },
    },
    './voz': voz,
    './modo-da-fala': modo,
    './usa-fala-ao-vivo': {
      usaFalaAoVivo: () => ({ liga: async () => {}, fecha: async () => false }),
    },
    '@grupo_borges/cockpit-core/api': {
      async postAgentTranscription() { throw new Error('stt_failed'); },
    },
  };
  const ambiente = {
    navigator: { mediaDevices: {
      async getUserMedia() {
        if (negado) throw new DOMException('bloqueado', 'NotAllowedError');
        aberto = true;
        return { getTracks: () => [{ stop() { aberto = false; } }] };
      },
    } },
    setInterval(fn: () => void) { segundo = fn; return 1; },
    clearInterval() {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
  };
  for (const nome of ['./ciclo-da-gravacao', './usa-gesto-de-voz', './usa-gravador', './usa-voz-do-composer']) {
    const fonte = readFileSync(new URL(nome + '.ts', import.meta.url), 'utf8');
    const js = ts.transpileModule(fonte, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    }).outputText;
    new Function('require', 'exports', ...Object.keys(ambiente), js)(
      (id: string) => modulos[id], modulos[nome] = {}, ...Object.values(ambiente),
    );
  }
  modulos['./ciclo-da-gravacao'].montaGravador = () => ({
    analisador: { frequencyBinCount: 128 },
    gravador: {
      mimeType: 'audio/webm',
      start() {},
      stop(this: MediaRecorder) {
        queueMicrotask(() => {
          const data = new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0, 0, 0, 0])]);
          this.ondataavailable!({ data } as BlobEvent);
          this.onstop!(new Event('stop'));
        });
      },
    },
  });
  function render(): ReturnType<typeof usaVozDoComposer> {
    indice = 0;
    return modulos['./usa-voz-do-composer'].usaVozDoComposer({ texto: '', setRecusa() {} });
  }
  return {
    render,
    aberto: () => aberto,
    passaSegundo: () => segundo(),
    aperta: () => render().gravador.handlers.onPointerDown(dedo),
    solta: () => render().gravador.handlers.onPointerUp(dedo),
  };
}

it('segunda gravação sem texto ao vivo limpa a falha do arquivo e mostra Parar e Descartar', async () => {
  const c = monta();
  c.aperta();
  await drena();
  c.solta();
  c.passaSegundo();
  c.render().gravador.enviarTravada();
  await drena();
  assert.equal(c.aberto(), false);
  assert.match(c.render().avisoDaVoz!.resumo, /transcrição falhou/);
  const anterior = c.render().audioGuardado;
  assert.equal(anterior?.type, 'audio/webm');

  c.aperta();
  const avisoNoGesto = c.render().avisoDaVoz;
  await drena();
  c.solta();
  assert.equal(c.aberto(), true);
  // BaseDaCaixa e SlotDeEntrada mostram os dois botões somente neste modo.
  assert.equal(c.render().modo, 'travada');
  assert.equal(avisoNoGesto, null);
  assert.equal(c.render().avisoDaVoz, null);
  c.render().gravador.descartarTravada();
  await drena();
  assert.equal(c.aberto(), false);
  assert.equal(c.render().audioGuardado, anterior);
  assert.ok(c.render().transcreverDeNovo);
});

it('dispensar aviso durante a captura mantém a gravação sob controle', async () => {
  const c = monta();
  c.aperta();
  await drena();
  c.solta();
  c.passaSegundo();
  c.render().gravador.enviarTravada();
  await drena();
  const tela = c.render();
  assert.ok(tela.avisoDaVoz);
  c.aperta();
  await drena();
  c.solta();
  tela.descartarAudio();
  tela.gravador.limparImpedimento();
  assert.equal(c.render().avisoDaVoz, null);
  assert.equal(c.aberto(), true);
  assert.equal(c.render().modo, 'travada');
  c.render().gravador.descartarTravada();
  await drena();
  assert.equal(c.aberto(), false);
});

it('permissão negada antes de soltar conserva o aviso de bloqueio', async () => {
  const c = monta(true);
  c.aperta();
  await drena();
  assert.equal(c.render().faseVoz, 'impedida');
  c.solta();
  assert.equal(c.render().faseVoz, 'impedida');
  assert.match(c.render().avisoDaVoz!.resumo, /microfone bloqueado/);
  assert.equal(c.aberto(), false);
});

for (const negado of [true, false]) {
  it(`toque curto aguarda a permissão depois de soltar (${negado ? 'negada' : 'concedida'})`, async () => {
    const c = monta(negado);
    c.aperta();
    c.solta();
    assert.equal(c.render().faseVoz, 'pedindo');
    await drena();
    assert.equal(c.render().faseVoz, negado ? 'impedida' : 'travada');
    assert.equal(c.aberto(), !negado);
  });
}

it('Parar antes de 1 s avisa que a gravação foi curta e não despacha', async () => {
  const c = monta();
  c.aperta();
  await drena();
  c.solta();
  assert.equal(c.render().modo, 'travada');
  assert.equal(c.render().avisoDaVoz, null);
  c.render().gravador.enviarTravada();
  await drena();
  assert.equal(c.aberto(), false);
  const { avisoDaVoz, audioGuardado } = c.render();
  assert.equal(audioGuardado, null);
  assert.equal(avisoDaVoz?.resumo, 'gravação muito curta');
  assert.equal(avisoDaVoz?.saida, 'segure para falar');
  c.aperta();
  assert.equal(c.render().avisoDaVoz, null);
  await drena();
  c.solta();
  c.render().gravador.descartarTravada();
  await drena();
  assert.equal(c.render().avisoDaVoz, null);
});
