import { afterEach, test } from 'node:test';
import assert from 'node:assert/strict';

import * as lateral from './lateral.ts';
const { alternar, ler, perguntar, prepararConclusaoPraPrincipal, TETO_DA_PERGUNTA, textoPraPrincipal, veioDaLateral } = lateral;

const json = (corpo: unknown, status = 200) =>
  new Response(JSON.stringify(corpo), { status, headers: { 'Content-Type': 'application/json' } });
const fetchOriginal = globalThis.fetch;

afterEach(() => { globalThis.fetch = fetchOriginal; });

test('histórico de todas as portas substitui a espera, preserva o envio e troca de sid', async () => {
  const slug = 'historico';
  const telegram = { pergunta: 'Que foto?', resposta: '**Uma foto.**', foto: true, origem: 'telegram', quando: '2026-12-17T04:00:00.000Z' };
  const cockpit = { pergunta: 'E agora?', resposta: 'Arquivo novo.', foto: false, origem: 'cockpit', quando: '2026-12-17T04:00:01.000Z' };
  let historico = { sid: 'sessao-1', historico: [telegram] };
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    assert.equal(url, `/api/agents/${slug}/lateral`);
    return json(init?.method === 'POST'
      ? { estado: 'respondida', ok: true, texto: cockpit.resposta, quando: cockpit.quando }
      : historico);
  }) as typeof fetch;

  alternar(slug, true);
  assert.equal(typeof lateral.atualizarHistorico, 'function');
  const signal = new AbortController().signal;
  await lateral.atualizarHistorico(slug, signal);
  assert.equal(ler(slug).trocas[0].origem, 'telegram');
  assert.equal(ler(slug).trocas[0].resposta, telegram.resposta);
  assert.equal(ler(slug).trocas[0].foto, true);
  await perguntar(slug, cockpit.pergunta);
  assert.equal(ler(slug).trocas[0].resposta, cockpit.resposta);
  historico = { ...historico, historico: [telegram, cockpit] };
  await lateral.atualizarHistorico(slug, signal);
  assert.deepEqual(ler(slug).trocas.map(t => t.pergunta), [cockpit.pergunta, telegram.pergunta]);
  assert.equal(ler(slug).trocas[0].resposta, cockpit.resposta);
  prepararConclusaoPraPrincipal(slug, ler(slug).trocas[0].id)(true);
  alternar(slug, true);
  await lateral.atualizarHistorico(slug, signal);
  assert.equal(ler(slug).trocas[0].enviada, true);
  historico = { sid: 'sessao-2', historico: [] };
  await lateral.atualizarHistorico(slug, signal);
  assert.deepEqual(ler(slug).trocas, []);
});

test('se o histórico chega antes do POST, a confirmação não duplica a troca', async () => {
  const slug = 'ordem';
  const troca = { pergunta: 'E agora?', resposta: 'Pronto.', foto: false, origem: 'cockpit', quando: '2026-12-17T04:00:00.000Z' };
  let confirmar!: (resposta: Response) => void;
  const post = new Promise<Response>(resolve => { confirmar = resolve; });
  globalThis.fetch = (async (_url, init) => init?.method === 'POST'
    ? post : json({ sid: 'sessao', historico: [troca] })) as typeof fetch;
  const envio = perguntar(slug, troca.pergunta);
  await lateral.atualizarHistorico(slug, new AbortController().signal);
  confirmar(json({ estado: 'respondida', ok: true, texto: troca.resposta, quando: troca.quando }));
  await envio;
  assert.deepEqual(ler(slug).trocas.map(t => t.resposta), [troca.resposta]);
});

test('sobe uma foto pela lateral e manda só o caminho gravado na pergunta', async () => {
  const foto = new File(['foto'], 'foto.heic', { type: 'image/heic' });
  const caminho = '/uploads/agents/teste-foto/foto.jpg';
  const urls: string[] = [];
  globalThis.fetch = (async (url: string, init?: RequestInit) => {
    urls.push(url);
    assert.equal(init?.method, 'POST');
    if (init?.body instanceof FormData) {
      assert.deepEqual([...init.body.keys()], ['file']);
      assert.equal((init.body.get('file') as File).name, foto.name);
      return json({ path: caminho });
    }
    const corpo = JSON.parse(String(init?.body));
    assert.deepEqual(corpo, { id: ler('teste-foto').trocas[0].id, pergunta: 'O que aparece?', imagem: caminho });
    return json({ estado: 'respondida', texto: '**Uma lista**\n\n- item' });
  }) as typeof fetch;

  await perguntar('teste-foto', ' O que aparece? ', foto);
  assert.deepEqual(urls, ['/api/agents/teste-foto/file/lateral', '/api/agents/teste-foto/lateral']);
  const [troca] = ler('teste-foto').trocas;
  assert.equal(troca.foto, foto.name);
  assert.equal(troca.resposta, '**Uma lista**\n\n- item');
  assert.equal(troca.falhou, false);
});

test('se a foto falha no upload, mostra a recusa na troca e não manda pergunta sem ela', async () => {
  const foto = new File(['foto'], 'foto.gif', { type: 'image/gif' });
  const urls: string[] = [];
  globalThis.fetch = (async (url: string) => {
    urls.push(url);
    return json({ detail: 'A foto está corrompida.' }, 422);
  }) as typeof fetch;

  await perguntar('teste-foto-recusada', 'O que aparece?', foto);
  assert.deepEqual(urls, ['/api/agents/teste-foto-recusada/file/lateral']);
  const [troca] = ler('teste-foto-recusada').trocas;
  assert.equal(troca.falhou, true);
  assert.equal(troca.resposta, 'A foto está corrompida.');
});

test('uma consulta que cai no meio não condena a pergunta', async () => {
  let gets = 0;
  globalThis.fetch = (async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      assert.deepEqual(Object.keys(JSON.parse(String(init.body))), ['id', 'pergunta']);
      return json({ estado: 'pensando' });
    }
    gets += 1;
    if (gets === 1) throw new TypeError('Load failed');
    return json({ estado: 'respondida', ok: true, texto: 'feito' });
  }) as typeof fetch;
  await perguntar('teste-queda', 'e aí?');
  const [troca] = ler('teste-queda').trocas;
  assert.equal(troca.falhou, false);
  assert.equal(troca.resposta, 'feito');
  assert.equal(gets, 2);
});

test('pergunta acima do teto não vai pra API e avisa em texto', async () => {
  let chamadas = 0;
  globalThis.fetch = (async () => {
    chamadas += 1;
    return json({});
  }) as typeof fetch;
  await perguntar('teste-teto', 'x'.repeat(TETO_DA_PERGUNTA + 1));
  const [troca] = ler('teste-teto').trocas;
  assert.equal(chamadas, 0);
  assert.equal(troca.falhou, true);
  assert.match(troca.resposta ?? '', /limite/);
});

test('detalhe que não é texto (422 do FastAPI) não vira [object Object]', async () => {
  globalThis.fetch = (async () => json({ detail: [{ msg: 'x' }] }, 422)) as typeof fetch;
  await perguntar('teste-422', 'oi');
  const [troca] = ler('teste-422').trocas;
  assert.doesNotMatch(troca.resposta ?? '', /object/);
});

test('a fala mandada da lateral pro principal é reconhecida pelo feed', () => {
  const texto = textoPraPrincipal({ id: 'x', pergunta: 'Teste', resposta: 'ok', falhou: false, enviada: false });
  assert.equal(veioDaLateral(texto), true);
  assert.equal(veioDaLateral('Fecha a cozinha do Marcelo'), false);
});

test('aceite tardio marca a troca enviada e preserva a lateral reaberta', async () => {
  globalThis.fetch = async () => json({ estado: 'respondida', texto: 'feito' });
  const slug = 'teste-aceite-tardio';
  alternar(slug);
  await perguntar(slug, 'primeira pergunta');
  const [primeira] = ler(slug).trocas;
  const aoConcluirPost = prepararConclusaoPraPrincipal(slug, primeira.id);

  alternar(slug, false);
  alternar(slug);
  await perguntar(slug, 'segunda pergunta');
  aoConcluirPost(true);

  const { aberta, trocas: [segunda, anterior] } = ler(slug);
  assert.equal(anterior.enviada, true);
  assert.equal(aberta, true);
  assert.equal(segunda.enviada, false);

  prepararConclusaoPraPrincipal(slug, segunda.id)(true);
  assert.equal(ler(slug).aberta, false);
});
