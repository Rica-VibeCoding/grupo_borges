import assert from 'node:assert/strict';
import { beforeEach, test, type TestContext } from 'node:test';
import { drena, monta, pendente } from '../gaveta/troca-bancada.test.ts';
import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import * as turno from '../../lib/turno-vivo.ts';
import * as escrita from '../../lib/escrita-viva.ts';
import { estadoDaBolinha } from './bolinha-estado.ts';
import { encerraOrfas, INTERROMPIDO } from '../feed/orfas-do-turno.ts';

const slug = 'teste';
beforeEach(turno.limpaTurnoVivo);
function chat(t: TestContext) {
  t.mock.timers.enable({ apis: ['Date', 'setTimeout'], now: 10000 });
  turno.publicaTurnoVivo(slug, undefined, 0, 'A');
  const leitura = pendente<Response>();
  t.mock.method(globalThis, 'fetch', () => leitura.promise.then((r) => r.clone()));
  let sse!: EventTarget & { onerror?: (e: Event) => void };
  let url = '';
  let envios = 0;
  Object.assign(globalThis, { window: new EventTarget(), document: new EventTarget(),
    EventSource: class extends EventTarget {
      constructor(destino: string) { super(); url = destino; sse = this; }
      close() {}
    } });
  const inicial = { agents: [{ slug, status: 'trabalhando' }] };
  const f = monta('../../lib/usa-frota-ao-vivo.ts', 'useFrotaAoVivo', {}, [inicial]);
  const resposta = pendente<{ motor: string; parado: boolean; pedido_limpo: boolean }>();
  const c = monta('../shell/usa-turno-do-agente.ts', 'usaTurnoDoAgente',
    { postAgentInterromper: () => { envios++; return resposta.promise; } }, [slug], {
      '../../lib/escrita-viva': escrita,
      './frota-provider': { usaFrota: () => f.render() },
    });
  f.render();
  t.after(() => { c.desmonta(); f.desmonta(); });
  return {
    render: c.render, leitura,
    evento(id: number, kind: string) {
      sse.dispatchEvent(new MessageEvent(kind, { data: JSON.stringify({ id, agent_slug: slug, kind }) }));
    },
    envios: () => envios,
    url: () => url,
    desconecta: () => sse.onerror?.(new Event('error')),
    confirma: (parado = true) => resposta.resolve({ motor: 'teste', parado, pedido_limpo: false }),
  };
}

test('fim em 100 ms vence o mínimo visual e o snapshot trabalhando após expirar', (t) => {
  const c = chat(t);
  c.evento(1, 'hook:UserPromptSubmit');
  t.mock.timers.tick(100);
  c.evento(2, 'hook:Stop');
  assert.equal(c.render().daFrota.status, 'ocioso');
  t.mock.timers.tick(3000);
  assert.equal(c.render().gerando, false);
});

test('sem stream vale a frota, após fim confirmado snapshot antigo não reacende Parar', (t) => {
  const c = chat(t);
  assert.equal(c.render().gerando, true);
  turno.publicaTurnoVivo(slug, false, 5, 'A');
  assert.equal(c.render().gerando, false);
});

test('fim confirmado apaga Pensando mesmo com snapshot trabalhando', () => {
  assert.equal(estadoDaBolinha({ status: 'trabalhando', turnoVivo: false, produzindo: false }), 'parado');
});

test('só trabalho posterior ao fim reacende antes da mensagem', (t) => {
  const c = chat(t);
  turno.publicaTurnoVivo(slug, false, 5, 'A');
  c.evento(4, 'hook:UserPromptSubmit');
  assert.equal(c.render().gerando, false);
  c.evento(6, 'hook:UserPromptSubmit');
  assert.equal(c.render().gerando, true);
});

for (const tardia of [false, true]) test(tardia ? 'resposta de A depois da troca para B' : 'novo turno externo recupera Parar', async (t) => {
  const c = chat(t);
  turno.publicaTurnoVivo(slug, true, 1, 'A');
  const pedido = c.render().interromper();
  await drena();
  if (tardia) turno.publicaTurnoVivo(slug, true, 2, 'B');
  c.confirma();
  await pedido;
  if (!tardia) {
    assert.equal(c.render().gerando, false);
    turno.publicaTurnoVivo(slug, false, 2, 'A');
    c.evento(3, 'hook:UserPromptSubmit');
  }
  assert.equal(c.render().gerando, true);
});

test('snapshot pedido antes do fim chega depois e não reabre o turno', async (t) => {
  const c = chat(t);
  t.mock.timers.tick(5000);
  turno.publicaTurnoVivo(slug, false, 7, 'A');
  c.leitura.resolve(Response.json({ agents: [{ slug, name: 'tardio', status: 'trabalhando' }] }));
  await drena();
  assert.equal(c.render().daFrota.name, 'tardio');
  assert.equal(c.render().gerando, false);
});

test('resposta tardia na mesma sessão: tokens mantêm o turno, fim e reinício no lote o trocam', async (t) => {
  const c = chat(t);
  const fala = (id: number, stop_reason: string | null = null) =>
    ({ id, kind: 'assistant', message: { role: 'assistant', stop_reason } }) as MessagePayload;
  turno.publicaFeed(slug, 'A', [fala(1)], true);
  const antes = turno.leTurno(slug);
  const pedido = c.render().interromper();
  await drena();
  turno.publicaFeed(slug, 'A', [fala(1), fala(2)], true);
  assert.equal(turno.leTurno(slug), antes);
  turno.publicaFeed(slug, 'A', [fala(2), fala(3, 'end_turn'), fala(4)], true);
  assert.equal(c.render().parando, false);
  c.confirma();
  await pedido;
  assert.equal(c.render().gerando, true);
});

test('sem despedida, resultado de ferramenta mantém interrupção e novo pedido externo a encerra', async (t) => {
  const c = chat(t);
  const user = (id: number, content: unknown) =>
    ({ id, kind: 'user', user_type: 'external', message: { role: 'user', content } }) as MessagePayload;
  turno.publicaFeed(slug, 'A', [user(1, 'primeiro')], true);
  c.confirma();
  await c.render().interromper();
  turno.publicaFeed(slug, 'A', [user(2, [{ type: 'tool_result', content: 'ok' }])], true);
  assert.equal(c.render().gerando, false);
  turno.publicaTurnoVivo(slug, true, 3);
  turno.publicaFeed(slug, 'A', [user(3, 'segundo')], true);
  assert.equal(c.render().gerando, true);
});

const ferramenta = { id: 100, kind: 'assistant', message: { role: 'assistant', stop_reason: 'tool_use',
  content: [{ type: 'tool_use', id: 'cmd', name: 'Bash', input: {} }] } } as MessagePayload;

test('prazo vence PreToolUse sem recuar o cursor nem encerrar o próximo pedido', (t) => {
  const c = chat(t);
  turno.publicaFeed(slug, 'A', [ferramenta], true);
  c.evento(101, 'hook:PreToolUse');
  turno.publicaFeed(slug, 'A', [ferramenta], false);
  turno.publicaTurnoVivo(slug, true, 101);
  assert.equal(c.render().gerando, false);
  c.evento(102, 'hook:UserPromptSubmit');
  turno.publicaFeed(slug, 'A', [ferramenta], false);
  assert.equal(c.render().gerando, true);
});

test('Stop antes do JSONL final encerra escrita, cursor, Parar e ferramenta sem resultado', (t) => {
  const c = chat(t);
  turno.publicaFeed(slug, 'A', [ferramenta], true);
  escrita.publicaEscritaViva(slug, true);
  t.after(escrita.limpaEscritaViva);
  c.evento(101, 'hook:Stop');
  const entrada = { isRunning: true, vencida: false, statusDaFrota: 'trabalhando', turno: turno.leTurno(slug) };
  const rodando = turno.turnoVivoDe(entrada);
  assert.equal(encerraOrfas([ferramenta], new Map(), !rodando).get('cmd')?.content, INTERROMPIDO);
  assert.equal(rodando, false);
  assert.equal(c.render().escrevendo, false);
  assert.equal(c.render().gerando, false);
});

test('reconexão recupera início pelo cursor, consulta disparada depois do Stop não é prova', async (t) => {
  const c = chat(t);
  c.evento(5, 'hook:Stop');
  c.desconecta();
  t.mock.timers.tick(5000);
  c.leitura.resolve(Response.json({ agents: [{ slug, name: 'novo', status: 'trabalhando' }] }));
  await drena();
  assert.equal(c.render().daFrota.name, 'novo');
  assert.equal(c.render().gerando, false);
  assert.match(c.url(), /[?&]since_id=5(&|$)/);
  c.evento(6, 'hook:UserPromptSubmit');
  assert.equal(c.render().gerando, true);
});

for (const troca of [false, true]) test('Parar durante import e primeira sessão, troca=' + troca, async (t) => {
  const c = chat(t);
  turno.esqueceTurno(slug);
  const pedido = c.render().interromper();
  turno.publicaFeed(slug, 'A', [ferramenta], true);
  if (troca) turno.publicaTurnoVivo(slug, true, 102, 'B');
  c.confirma();
  await pedido;
  assert.equal(c.envios(), troca ? 0 : 1);
  assert.equal(c.render().gerando, troca);
});

test('HTTP 200 com parado=false libera nova tentativa', async (t) => {
  const c = chat(t);
  c.confirma(false);
  await c.render().interromper();
  assert.equal(c.render().parando, false);
  assert.equal(c.render().gerando, true);
  await c.render().interromper();
  assert.equal(c.envios(), 2);
});

test('Stop após o prazo substitui o vencimento local pelo fim confirmado', (t) => {
  const c = chat(t);
  turno.publicaFeed(slug, 'A', [ferramenta], true);
  turno.publicaFeed(slug, 'A', [ferramenta], false);
  const vencido = turno.leTurno(slug);
  c.evento(102, 'hook:Stop');
  assert.notEqual(turno.leTurno(slug), vencido);
  assert.equal(c.render().gerando, false);
});
