import assert from 'node:assert/strict';
import { afterEach, test, type TestContext } from 'node:test';

import { aparenciaDe } from '../components/shell/aparencia-envio.ts';
import { criaPendencias } from '../components/shell/pendencias-de-envio.ts';
import { PRAZO_REDE_MS } from './aguarda-rede.ts';
import { createControleEnvio, type ControleEnvio } from './controle-envio.ts';
import { assinaEntrega, lePrevias, limpaEcoPendente, PRAZO_CC_MS, reconciliaPendentes, registraEcoPendente } from './eco-pendente.ts';

afterEach(limpaEcoPendente);

function navegador(t: TestContext, onLine: boolean) {
  const janela = new EventTarget();
  const pagina = Object.assign(new EventTarget(), { visibilityState: 'visible' });
  Object.assign(globalThis, { window: janela, document: pagina });
  Object.assign(navigator, { onLine });
  t.after(() => {
    Reflect.deleteProperty(globalThis, 'window');
    Reflect.deleteProperty(globalThis, 'document');
    Reflect.deleteProperty(navigator, 'onLine');
  });
  return () => {
    Object.assign(navigator, { onLine: true });
    janela.dispatchEvent(new Event('online'));
  };
}

const aceito = { tmux_delivered: true, sent_at: 1, event_boundary_id: 10 };

function cairDurantePost(erro: unknown): never {
  Object.assign(navigator, { onLine: false });
  throw erro;
}

test('offline → enviar → online faz um único POST com a chave do gesto', async (t) => {
  const online = navegador(t, false);
  const chave = crypto.randomUUID();
  const gerar = t.mock.method(crypto, 'randomUUID', () => chave);
  const posts: string[] = [];
  t.mock.method(globalThis, 'fetch', async (_url: string, init: RequestInit) => {
    assert.equal(init.method, 'POST');
    posts.push(JSON.parse(String(init.body)).idempotency_key);
    return Response.json(aceito);
  });
  const controle = createControleEnvio('tara');
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  assert.deepEqual(posts, []);
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'nao-confirmado');
  assert.equal(estado.rede?.chave, chave);
  assert.equal(gerar.mock.callCount(), 1);
  online();
  window.dispatchEvent(new Event('pageshow'));
  document.dispatchEvent(new Event('visibilitychange'));
  await new Promise<void>(resolve => setImmediate(resolve));
  assert.deepEqual(posts, [chave]);
  assert.equal(gerar.mock.callCount(), 1);
  assert.equal(controle.getEstado().fase, 'aceito');
});

for (const caso of ['entrega-incerta', '409 uncertain', '200 tmux_delivered:false', '503 com detail']) {
  test(caso + ' → online não faz outro POST', async (t) => {
    const online = navegador(t, true);
    const postar = t.mock.fn(async () => {
      if (caso === 'entrega-incerta') throw { status: 500, detail: 'entrega_incerta' };
      if (caso === '503 com detail') throw { status: 503, detail: 'limite_de_envios_em_curso' };
      if (caso === '409 uncertain') throw { status: 409, deliveryOutcome: 'uncertain' };
      return { ...aceito, tmux_delivered: false };
    });
    const controle = createControleEnvio('tara', { postar });
    t.after(() => controle.dispose());
    await controle.enviar('ok');
    online();
    await Promise.resolve();
    assert.equal(postar.mock.callCount(), 1);
  });
}

test('sem resposta mantém a bolha além dos 45 s e repete a chave ao voltar', async (t) => {
  const online = navegador(t, true);
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
  const chaves: string[] = [];
  const controle = createControleEnvio('tara', {
    postar: async (_, _texto, _origem, chave) => {
      chaves.push(chave);
      if (chaves.length === 1) cairDurantePost(new TypeError('perdeu a resposta'));
      return aceito;
    },
  });
  t.after(() => controle.dispose());
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  t.mock.timers.tick(PRAZO_CC_MS + 1);
  reconciliaPendentes('tara', []);
  assert.equal(lePrevias('tara').length, 1);
  online();
  await Promise.resolve();
  assert.deepEqual(chaves, [chaves[0], chaves[0]]);
  assert.equal(lePrevias('tara')[0]?.aguardandoRede, false);
  assert.equal(controle.getEstado().fase, 'aceito');
});

for (const evento of ['pageshow', 'visibilitychange']) {
  test(evento + ' retoma somente online e não renova o prazo da primeira falha', async (t) => {
    navegador(t, false);
    t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
    const postar = t.mock.fn(async () => cairDurantePost({ status: 408 }));
    const controle = createControleEnvio('tara', { postar });
    t.after(() => controle.dispose());
    const alvo = evento === 'pageshow' ? window : document;
    registraEcoPendente('tara', 'oi');
    await controle.enviar('oi');
    alvo.dispatchEvent(new Event(evento));
    assert.equal(postar.mock.callCount(), 0);
    t.mock.timers.tick(PRAZO_REDE_MS - 1);
    Object.assign(navigator, { onLine: true });
    alvo.dispatchEvent(new Event(evento));
    await Promise.resolve();
    assert.equal(postar.mock.callCount(), 1);
    assert.equal(lePrevias('tara')[0]?.aguardandoRede, true);
    t.mock.timers.tick(1);
    alvo.dispatchEvent(new Event(evento));
    assert.equal(postar.mock.callCount(), 1);
    assert.equal(lePrevias('tara').length, 0);
  });
}

test('eco da primeira tentativa cancela a retomada', async (t) => {
  const online = navegador(t, true);
  const postar = t.mock.fn(async () => cairDurantePost({ status: 502 }));
  const controle = createControleEnvio('tara', { postar });
  t.after(() => controle.dispose());
  assinaEntrega('tara', controle.confirmarPorEco);
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  assert.equal(lePrevias('tara')[0]?.aguardandoRede, true);
  reconciliaPendentes('tara', [{ texto: 'ok', criadoEmMs: Date.now() }]);
  online();
  assert.equal(controle.getEstado().fase, 'confirmado');
  assert.equal(postar.mock.callCount(), 1);
});

function armazenamento() {
  const dados = new Map<string, string>();
  return (sessao = 'a') => criaPendencias('tara', sessao, {
    getItem: k => dados.get(k) ?? null,
    setItem: (k, v) => dados.set(k, v),
    removeItem: k => dados.delete(k),
  });
}

function conectar(controle: ControleEnvio, lista: ReturnType<typeof criaPendencias>): void {
  controle.subscribe(() => {
    const atual = controle.getEstado();
    lista.reagir(atual.fase, atual.fase === 'nao-confirmado' ? atual.rede : undefined);
  });
  controle.restaurar(lista.espera());
}

test('502 online libera reenviar com a mesma chave e omite “sem rede” no balão', async (t) => {
  navegador(t, true);
  const lista = armazenamento()();
  const chaves: string[] = [];
  const controle = createControleEnvio('tara', {
    postar: async (_, _texto, _origem, chave) => {
      chaves.push(chave);
      if (chaves.length === 1) throw { status: 502 };
      return aceito;
    },
  });
  t.after(() => controle.dispose());
  conectar(controle, lista);
  lista.iniciar({ id: '1', texto: 'ok', origem: 'text' });
  registraEcoPendente('tara', 'ok');
  await controle.enviar('ok');
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'nao-confirmado');
  assert.equal(lista.ler().ativa, '1');
  const fase = lista.espera() ? 'enviando' : estado.fase;
  const [balao] = lePrevias('tara');
  assert.deepEqual({
    acoes: aparenciaDe(fase, 'Tara').acoes,
    semRede: !!balao.aguardandoRede,
  }, { acoes: ['reenviar', 'copiar'], semRede: false });
  assert.equal(estado.rede, undefined);
  assert.equal(chaves.length, 1);
  await controle.reenviar();
  assert.deepEqual(chaves, [chaves[0], chaves[0]]);
});

for (const conectado of [false, true]) {
  test('recarregar ' + (conectado ? 'online' : 'offline') + ' recupera só a mesma conversa, origem e chave', async (t) => {
    const online = navegador(t, true);
    const abrir = armazenamento();
    const lista = abrir();
    const posts: string[][] = [];
    const postar = async (slug: string, texto: string, origem: string, chave: string) => {
      posts.push([slug, texto, origem, chave]);
      if (posts.length === 1) cairDurantePost(new TypeError('rede caiu'));
      return { ...aceito, tmux_delivered: false };
    };
    const antes = createControleEnvio('tara', { postar });
    conectar(antes, lista);
    const fala = { id: '1', origem: 'stt', texto: 'teste' } as const;
    lista.iniciar(fala);
    await antes.enviar(fala.texto, undefined, fala.origem);
    antes.dispose();
    assert.equal(abrir('b').espera(), undefined);
    Object.assign(navigator, { onLine: conectado });
    const depois = createControleEnvio('tara', { postar });
    t.after(() => depois.dispose());
    conectar(depois, abrir());
    if (!conectado) {
      assert.equal(posts.length, 1);
      assert.equal(lePrevias('tara')[0]?.aguardandoRede, true);
      assert.equal(lePrevias('tara')[0]?.texto, '🎙 teste');
      online();
    }
    await Promise.resolve();
    assert.deepEqual(posts, [posts[0], posts[0]]);
    assert.ok(posts[0][3]);
    assert.equal(abrir().ler().copias[0]?.estado, 'incerta');
    assert.equal(abrir().espera(), undefined);
    online();
    assert.equal(posts.length, 2);
  });
}

test('cópia vencida após recarregar continua disponível sem autorização de envio', (t) => {
  t.mock.timers.enable({ apis: ['Date'] });
  const abrir = armazenamento();
  const lista = abrir();
  lista.iniciar({ id: '1', texto: 'oi', origem: 'text' });
  lista.reagir('nao-confirmado', { chave: 'k', desde: Date.now() });
  t.mock.timers.tick(PRAZO_REDE_MS);
  assert.equal(abrir().espera(), undefined);
  assert.equal(abrir().ler().copias[0]?.estado, 'incerta');
});
