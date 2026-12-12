import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { it } from 'node:test';
import ts from 'typescript';
import * as modo from './modo-da-fala.ts';
import * as voz from './voz.ts';
import * as porta from './porta-de-envio.ts';

// Hooks reais do ditado e envio, com as bordas de rede, reprodução e React simuladas.
function monta() {
  let slug = 'tara';
  let texto = 'antes';
  let resposta = '';
  let parcial = '';
  const arquivos: Blob[] = [];
  const urls: Blob[] = [];
  const revogadas: string[] = [];
  const botoes = new Map<string, () => void | Promise<void>>();
  const player = { src: '', pausas: 0, toques: 0, paused: true,
    pause() { this.pausas++; }, async play() { this.toques++; }, removeAttribute() {}, load() {} };
  const refs: any[] = [];
  let indice = 0;
  let efeitos: (() => void)[] = [];
  const limpezas = new Map<number, () => void>();
  function efeito(fn: () => void | (() => void), deps: unknown[]) {
    const i = indice++;
    if (deps && refs[i] && deps.every((v, j) => refs[i][j] === v)) return;
    refs[i] = deps;
    efeitos.push(() => {
      limpezas.get(i)?.();
      limpezas.delete(i);
      const limpa = fn();
      if (limpa) limpezas.set(i, limpa);
    });
  }
  const jsx = (tipo: unknown, props: any) => {
    if (tipo === 'audio') props.ref.current = player;
    if (tipo === 'button') botoes.set(props.children, props.onClick);
    if (typeof tipo === 'function') tipo(props);
  };
  function setTexto(v: string | ((s: string) => string)) {
    texto = typeof v === 'function' ? v(texto) : v;
  }
  let gravador: any;
  const modulos: Record<string, any> = {
    react: {
      useRef: (current: unknown) => refs[indice++] ??= { current },
      useCallback: (fn: unknown) => fn, useMemo: (fn: () => unknown) => fn(),
      useSyncExternalStore: (_: unknown, ler: () => unknown) => ler(),
      useState(valor: unknown) {
        const i = indice++;
        if (!(i in refs)) refs[i] = valor;
        return [refs[i], (v: unknown) => { refs[i] = v; }];
      },
      useEffect: efeito, useLayoutEffect: efeito,
    },
    'react/jsx-runtime': { jsx, jsxs: jsx },
    './voz': voz, './modo-da-fala': modo, './porta-de-envio': porta,
    './usa-gravador': { usaGravador(op: unknown) { gravador = op; return { fase: 'ociosa' }; } },
    './usa-fala-ao-vivo': { usaFalaAoVivo: (op: object) => ({ ...op, get parcial() { return parcial; } }) },
    '@grupo_borges/cockpit-core/api': { async postAgentTranscription(agente: string, blob: Blob) {
      assert.equal(agente, 'tara');
      arquivos.push(blob);
      if (!resposta) throw new Error('Failed to fetch');
      return { text: resposta };
    } },
    '@grupo_borges/cockpit-core/ids': { safeUUID: () => 'id' },
    '../../lib/usa-anexo': { arquivoRetido: () => null },
    '../../lib/spike/use-canario-stream': { useCanarioStream: () => ({}) },
    './pendencias-de-envio': { criaPendencias: () => ({
      recuperarProvisorias() {}, iniciar() {}, espera() {}, enfileirar: () => true,
      ler: () => ({ fila: [], copias: [] }),
    }) },
    '../../lib/usa-envio': { usaEnvio: () => ({ estado: { fase: 'ocioso' }, restaurar() {}, enviar() {} }) },
    '../../lib/compact': { usaCompact: () => ({ estado: { fase: 'ocioso' } }) },
    './usa-recusa-da-porta': { usaRecusaDaPorta: () => ({ setRecusa() {} }) },
    './usa-canal-entrega': { usaCanalEntrega: () => ({}) },
    './aparencia-envio': { aparenciaDe: () => ({}) },
    './usa-drenagem-da-fila': { usaDrenagemDaFila() {} },
    './pesquisa-canario': { podePesquisar() {}, prefixaPesquisa: (t: string) => t },
    '../../lib/voo-do-envio': { voaParaBolha: (_: unknown, fn: () => void) => fn() },
    '../../lib/eco-pendente': { registraEcoPendente() {} },
  };
  for (const nome of ['ciclo-da-gravacao.ts', 'usa-voz-do-composer.ts', 'usa-envio-do-composer.ts', 'escuta-do-ditado.tsx', 'linha-da-voz.tsx']) {
    const fonte = readFileSync(new URL(nome, import.meta.url), 'utf8');
    const js = ts.transpileModule(fonte, {
      fileName: nome,
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
    }).outputText;
    new Function('require', 'exports', 'URL', js)(
      (id: string) => modulos[id] ?? {}, modulos['./' + nome.split('.')[0]] = {}, {
        createObjectURL: (audio: Blob) => 'blob:' + urls.push(audio),
        revokeObjectURL: (url: string) => revogadas.push(url),
      });
  }
  function render() {
    indice = 0;
    efeitos = [];
    botoes.clear();
    const envio = modulos['./usa-envio-do-composer'].usaEnvioDoComposer({
      agentSlug: slug, texto, setTexto, setOrigemDoRascunho() {}, textareaRef: { current: null },
      principal: [texto, setTexto, 'stt', () => {}], vooEmCursoRef: { current: false },
      anexo: { estado: { fase: 'ocioso' } }, turno: { setInterrompido() {} },
    });
    modulos['./linha-da-voz'].LinhaDaVoz(envio.voz);
    // O player é o último filho. Quando deixa de aparecer, o React
    // desmonta só esse filho e executa a limpeza do efeito da URL.
    for (const [i, limpar] of limpezas) {
      if (i < indice) continue;
      limpar();
      limpezas.delete(i);
    }
    refs.length = indice;
    efeitos.forEach((fn) => fn());
    return envio;
  }
  async function grava(aoVivo = false, previa = 'pedido') {
    render();
    gravador.aoVivo.aoComecar();
    parcial = previa;
    if (parcial) gravador.aoVivo.aoTexto(parcial, aoVivo);
    await modulos['./ciclo-da-gravacao'].despachaGravacao({
      descartar: false, bruto: 'audio/mp4', pedacos: [new Blob(['0000ftyp']), new Blob(['fim'])],
      aoGravar: gravador.aoGravar, aoVivo: { parcial, fecha: async () => aoVivo },
      setFase() {}, setImpedimento() {},
    });
    await new Promise<void>((resolve) => setImmediate(resolve));
    return render().voz;
  }
  function desmonta() {
    limpezas.forEach((fn) => fn());
    limpezas.clear();
    refs.length = 0;
  }
  return { render, grava, urls, revogadas, arquivos, botoes, player, desmonta, setTexto,
    troca(agente: string) { desmonta(); slug = agente; return render().voz; },
    get texto() { return texto; }, responde(s: string) { resposta = s; } };
}

it('falha do arquivo → Transcrever de novo reutiliza o mesmo Blob e preenche o campo', async () => {
  const c = monta();
  const tela = await c.grava();
  assert.equal(c.arquivos.length, 1);
  assert.equal(tela.audioGuardado, c.arquivos[0]);
  assert.match(tela.avisoDaVoz.saida, /áudio.*guardado.*nada foi enviado ao agente/i);
  c.setTexto('correção\npedido');
  c.responde('pedido completo');
  const fim = c.botoes.get('Transcrever de novo')!();
  assert.equal(c.render().voz.faseVoz, 'transcrevendo');
  await fim;
  c.render();
  assert.equal(c.arquivos.length, 2);
  assert.equal(c.arquivos[1], c.arquivos[0]);
  assert.equal(c.texto, 'correção\npedido completo');
  assert.equal(c.render().voz.avisoDaVoz, null);
  // Deu certo: a escuta sai de cena, a conversa não ganha faixa extra.
  assert.equal(c.botoes.has('Ouvir'), false);
});

for (const acao of ['descartar', 'enviar']) {
  it(acao + ' libera o Blob e revoga a URL da escuta', async () => {
    const c = monta();
    await c.grava();
    assert.equal(c.urls[0], c.arquivos[0]);
    assert.equal(c.player.toques, 0);
    await c.botoes.get('Ouvir')!();
    assert.equal(c.player.toques, 1);
    if (acao === 'descartar') c.botoes.get('Descartar áudio')!();
    else await c.render().enviar(c.texto);
    c.render();
    assert.deepEqual(c.revogadas, ['blob:1']);
    assert.equal(c.troca('tara').audioGuardado, null);
    assert.equal(c.botoes.has('Ouvir'), false);
    assert.equal(c.texto, acao === 'descartar' ? 'antes\npedido' : '');
  });
}

it('trocar de agente desmonta a escuta e só o dono recupera o áudio', async () => {
  const c = monta();
  await c.grava();
  assert.equal(c.troca('barsi').audioGuardado, null);
  assert.equal(c.botoes.has('Ouvir'), false);
  assert.deepEqual(c.revogadas, ['blob:1']);
  assert.equal(c.troca('tara').audioGuardado, c.arquivos[0]);
  assert.ok(c.botoes.has('Transcrever de novo'));
  assert.equal(c.urls[1], c.arquivos[0]);
});

it('final ao vivo que deu certo não abre faixa de escuta nem pede outra transcrição', async () => {
  const c = monta();
  await c.grava(true);
  assert.equal(c.arquivos.length, 0);
  assert.equal(c.render().voz.audioGuardado, null);
  assert.equal(c.botoes.has('Ouvir'), false);
});

it('retorno da nova tentativa sem prévia aguarda o dono do rascunho', async () => {
  const c = monta();
  await c.grava(false, '');
  c.responde('ditado da Tara');
  const fim = c.botoes.get('Transcrever de novo')!();
  c.troca('barsi');
  c.setTexto('do Barsi');
  await fim;
  assert.equal(c.render().voz.audioGuardado, null);
  assert.equal(c.texto, 'do Barsi');
  c.setTexto('antes');
  c.troca('tara');
  assert.equal(c.texto, 'antes\nditado da Tara');
  assert.equal(c.render().voz.audioGuardado, null);
});

it('recusa e reenvio de outra mensagem preservam a gravação', async () => {
  const c = monta();
  await c.grava();
  assert.equal(await c.render().enviar(' '), false);
  assert.equal(c.render().voz.audioGuardado, c.arquivos[0]);
  await c.render().enviar('da fila', true);
  assert.equal(c.render().voz.audioGuardado, c.arquivos[0]);
  assert.deepEqual(c.revogadas, []);
});
