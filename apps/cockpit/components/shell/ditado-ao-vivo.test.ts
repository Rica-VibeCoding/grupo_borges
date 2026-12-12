import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { it } from 'node:test';

import * as fala from './fala-ao-vivo.ts';
import * as modo from './modo-da-fala.ts';
import * as voz from './voz.ts';
import type { FalaAoVivo } from './usa-fala-ao-vivo.ts';

const ts = createRequire(import.meta.url)('typescript') as typeof import('typescript');
const parcial = 'prepare o envio';
const inteiro = 'prepare o envio, mas espere minha aprovação';
const base = 'já escrito';

// Exercita os dois hooks e o despacho real, substituindo só as bordas do navegador e da API.
function compila(arquivo: string) {
  const fonte = readFileSync(new URL(arquivo, import.meta.url), 'utf8');
  const { outputText } = ts.transpileModule(fonte, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  });
  return new Function('require', 'exports', 'WebSocket', 'AudioWorkletNode', 'setTimeout',
    'requestAnimationFrame', outputText + '\nreturn exports;');
}
const canal = compila('./usa-fala-ao-vivo.ts');
const ciclo = compila('./ciclo-da-gravacao.ts');
const composer = compila('./usa-voz-do-composer.ts');

async function dita(blocos = 0, resposta: string | null = inteiro) {
  const arquivos: Blob[] = [];
  let texto = base;
  const refs: unknown[] = [];
  let indice = 0;
  const documento = { activeElement: null as unknown };
  const campo = {
    ownerDocument: documento, get value() { return texto; },
    selectionStart: 0, selectionEnd: 0, selectionDirection: 'none',
    focos: 0, selecoes: 0,
    focus() { this.focos++; documento.activeElement = this; },
    setSelectionRange(inicio: number, fim: number) {
      this.selecoes++;
      this.selectionStart = inicio;
      this.selectionEnd = fim;
    },
  };
  function edita(s: string) {
    if (s === texto) return;
    texto = s;
    // Atribuir outro valor ao textarea controlado leva o cursor ao fim.
    campo.selectionStart = campo.selectionEnd = s.length;
  }
  let aviso: voz.Impedimento | null = null;
  let fase: voz.FaseVoz = 'ociosa';
  let impedimento: voz.Impedimento | null = null;
  let aoVivo!: FalaAoVivo;
  let aoGravar!: (audio: Blob) => Promise<void>;
  let prazo = () => {};
  const porta = { onmessage: (_ev: { data: Float32Array }) => {} };
  class Socket {
    static CONNECTING = 0;
    static OPEN = 1;
    readyState = 0;
    onopen = () => {};
    onclose = () => {};
    onerror = () => {};
    onmessage = (_ev: { data: string }) => {};
    send() {}
    close() { this.readyState = 3; this.onclose(); }
    evento(dados: object) { this.onmessage({ data: JSON.stringify(dados) }); }
    final(transcript: string) {
      this.evento({ type: 'conversation.item.input_audio_transcription.completed', transcript });
    }
    constructor() { ws = this; }
  }
  let ws!: Socket;
  const modulos: Record<string, unknown> = {
    './fala-ao-vivo': fala, './voz': voz, './modo-da-fala': modo,
    react: {
      useRef: (current: unknown) => refs[indice++] ??= { current },
      useCallback: (fn: unknown) => fn,
      useEffect() {},
      useLayoutEffect: (fn: () => void) => fn(),
      useState: () => [aviso, (valor: voz.Impedimento | null) => { aviso = valor; }],
    },
    './usa-gravador': {
      usaGravador(op: { aoVivo: FalaAoVivo; aoGravar: typeof aoGravar }) {
        ({ aoVivo, aoGravar } = op);
        return { fase, impedimento };
      },
    },
    '@grupo_borges/cockpit-core/api': {
      postAgentLiveToken: async () => ({ token: 'teste' }),
      async postAgentTranscription(_: string, audio: Blob) {
        arquivos.push(audio);
        if (resposta === null) throw new Error('sem rede');
        return { text: resposta };
      },
    },
  };
  const importa = (nome: string) => modulos[nome];
  class No {
    port = porta;
    connect() {}
    disconnect() {}
  }
  modulos['./usa-fala-ao-vivo'] = canal(importa, {}, Socket, No, (fn: () => void) => { prazo = fn; });
  const { despachaGravacao } = ciclo(importa, {});
  let quadro = () => {};
  const { usaVozDoComposer } = composer(importa, {}, null, null, null, (fn: () => void) => { quadro = fn; });
  function render() {
    indice = 0;
    return usaVozDoComposer({
      texto, textareaRef: { current: campo }, setRecusa() {}, setOrigemDoRascunho() {},
      setTexto(valor: string | ((atual: string) => string)) {
        edita(typeof valor === 'string' ? valor : valor(texto));
      },
    });
  }
  render();
  await aoVivo.liga({} as MediaStream, {
    sampleRate: 48_000, audioWorklet: { async addModule() {} },
    createMediaStreamSource: () => new No(),
  } as unknown as AudioContext);
  for (let i = 0; i < blocos; i++) porta.onmessage({ data: new Float32Array(2048) });
  ws.readyState = Socket.OPEN;
  ws.onopen();
  ws.evento({ type: 'conversation.item.input_audio_transcription.delta', delta: parcial });

  async function termina(depoisDoCommit?: () => void, bruto = 'audio/ogg') {
    const fim = despachaGravacao({
      descartar: false, pedacos: [new Blob(['início']), new Blob([' fim'])], bruto,
      aoVivo, aoGravar,
      setFase: (valor: voz.FaseVoz) => { fase = valor; },
      setImpedimento: (valor: voz.Impedimento) => { impedimento = valor; },
    });
    depoisDoCommit?.();
    await fim;
    await new Promise<void>((resolve) => setImmediate(resolve));
    return { arquivos, get texto() { return texto; }, aviso: render().avisoDaVoz };
  }
  return { ws, termina, expira: () => prazo(), edita, campo, documento, pinta: () => quadro() };
}

it('socket fecha após parcial sem final → transcreve o arquivo inteiro', async () => {
  const { ws, termina } = await dita();
  ws.close();
  const { arquivos, texto } = await termina();
  assert.equal(arquivos.length, 1);
  assert.equal(await arquivos[0].text(), 'início fim');
  assert.equal(texto, base + '\n' + inteiro);
});

it('final vazio → transcreve o arquivo', async () => {
  const { ws, termina } = await dita();
  const { arquivos, texto } = await termina(() => ws.final(''));
  assert.equal(arquivos.length, 1);
  assert.equal(texto, base + '\n' + inteiro);
});

it('abertura lenta perde o bloco 201 → usa arquivo mesmo com final', async () => {
  const { ws, termina } = await dita(201);
  const { arquivos, texto } = await termina(() => ws.final('envio'));
  assert.equal(arquivos.length, 1);
  assert.equal(texto, base + '\n' + inteiro);
});

it('final completo sem lacuna, inclusive com fila de 200 → dispensa arquivo', async () => {
  const { ws, termina } = await dita(200);
  const { arquivos, texto } = await termina(() => { ws.final(inteiro); ws.close(); });
  assert.equal(arquivos.length, 0);
  assert.equal(texto, base + '\n' + inteiro);
});

it('timeout preserva a edição depois do parcial e ignora final atrasado', async () => {
  const { ws, termina, expira, edita } = await dita();
  edita(base + '\n' + parcial + ' (revisar)');
  const resultado = await termina(expira);
  assert.equal(resultado.texto, base + '\n' + inteiro + ' (revisar)');
  ws.final('atrasado');
  assert.equal(resultado.texto, base + '\n' + inteiro + ' (revisar)');
});

it('erro do fornecedor invalida o final e falha do arquivo mantém parcial com aviso', async () => {
  const { ws, termina } = await dita(0, null);
  ws.evento({ type: 'error' });
  const { texto, aviso } = await termina(() => ws.final('cortado'));
  assert.equal(texto, base + '\n' + parcial);
  assert.equal(aviso?.resumo, 'ditado pode estar incompleto');
});

it('erro no socket durante a espera e arquivo vazio → parcial com aviso', async () => {
  const { ws, termina } = await dita(0, '   ');
  const { texto, aviso } = await termina(() => { ws.onerror(); ws.close(); });
  assert.equal(texto, base + '\n' + parcial);
  assert.equal(aviso?.resumo, 'ditado pode estar incompleto');
});

it('arquivo local corrompido após queda → mantém parcial com aviso', async () => {
  const { ws, termina } = await dita();
  ws.close();
  const { arquivos, texto, aviso } = await termina(undefined, 'audio/webm');
  assert.equal(arquivos.length, 0);
  assert.equal(texto, base + '\n' + parcial);
  assert.equal(aviso?.resumo, 'ditado pode estar incompleto');
});

it('fechou durante a espera → substitui só o parcial mesmo se a base mudou', async () => {
  const { ws, termina, edita } = await dita();
  const { texto } = await termina(() => {
    edita('outra introdução\n' + parcial);
    ws.close();
  });
  assert.equal(texto, 'outra introdução\n' + inteiro);
});

it('edição durante a espera sobrevive ao final ao vivo', async () => {
  const { ws, termina, edita } = await dita();
  const { texto } = await termina(() => {
    edita('pedido 42\n' + parcial);
    ws.final(inteiro);
  });
  assert.equal(texto, 'pedido 42\n' + inteiro);
});

for (const canal of ['ao vivo', 'arquivo']) {
  it(`correção dentro do parcial preserva a edição e o final (${canal})`, async () => {
    const { ws, termina, edita } = await dita();
    const corrigido = base + '\nprepare o pedido 42';
    const { texto } = await termina(() => {
      edita(corrigido);
      ws.evento({ type: 'conversation.item.input_audio_transcription.delta', delta: ' agora' });
      if (canal === 'arquivo') ws.close();
      else ws.final(inteiro);
    });
    assert.equal(texto, corrigido + '\n' + inteiro);
  });
}

it('arquivo com parcial repetido conserva as duas ocorrências e o final', async () => {
  const { ws, termina, edita } = await dita();
  const repetido = base + '\n' + parcial + '\n' + parcial;
  const { texto } = await termina(() => { edita(repetido); ws.close(); });
  assert.equal(texto, repetido + '\n' + inteiro);
});

it('retorno do arquivo mantém o cursor no meio do texto', async () => {
  const { ws, termina, campo, documento, pinta } = await dita();
  const { texto } = await termina(() => {
    documento.activeElement = campo;
    campo.selectionStart = campo.selectionEnd = 3;
    ws.close();
  });
  pinta();
  assert.equal(texto, base + '\n' + inteiro);
  assert.equal(campo.selectionStart, 3);
  assert.equal(campo.selectionEnd, 3);
  assert.equal(campo.focos, 0);
});

it('retorno do arquivo sem foco não chama focus nem setSelectionRange', async () => {
  const { ws, termina, campo, documento, pinta } = await dita();
  documento.activeElement = {};
  await termina(() => ws.close());
  pinta();
  assert.equal(campo.focos, 0);
  assert.equal(campo.selecoes, 0);
});

it('envio antes da pintura não recebe foco nem seleção atrasados do arquivo', async () => {
  const { ws, termina, campo, documento, edita, pinta } = await dita();
  documento.activeElement = campo;
  await termina(() => ws.close());
  edita('');
  pinta();
  assert.equal(campo.focos, 0);
  assert.equal(campo.selecoes, 0);
});

it('número corrigido no fim do parcial não vira sufixo do final', async () => {
  const { ws, termina, edita } = await dita();
  ws.evento({ type: 'conversation.item.input_audio_transcription.delta', delta: ' 4' });
  const corrigido = base + '\n' + parcial + ' 42';
  const final = parcial + ' 4 amanhã';
  const { texto } = await termina(() => { edita(corrigido); ws.final(final); });
  assert.equal(texto, corrigido + '\n' + final);
});

it('delta que coincide com a correção do Rica não transforma edição em prévia', async () => {
  const { ws, termina, edita } = await dita();
  ws.evento({ type: 'conversation.item.input_audio_transcription.delta', delta: ' 4' });
  const corrigido = base + '\n' + parcial + ' 42';
  const { texto } = await termina(() => {
    edita(corrigido);
    ws.evento({ type: 'conversation.item.input_audio_transcription.delta', delta: '2' });
    ws.final(inteiro);
  });
  assert.equal(texto, corrigido + '\n' + inteiro);
});
