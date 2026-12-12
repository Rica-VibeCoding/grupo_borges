import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createControleEnvio } from '../../lib/controle-envio.ts';
import { proximoDaFila, reagiuAsFases, soltaPausa } from './fila-de-envio.ts';
import { criaPendencias } from './pendencias-de-envio.ts';

function bancada() {
  const dados = new Map<string, string>();
  const guarda = {
    getItem: (chave: string) => dados.get(chave) ?? null,
    setItem: (chave: string, valor: string) => dados.set(chave, valor),
    removeItem: (chave: string) => dados.delete(chave),
  };
  return (slug = 'tara', sessao: string | null = 'a') => criaPendencias(slug, sessao, guarda);
}

const fala = { id: '1', texto: 'segunda\nlinha', origem: 'stt' } as const;
const livre = { compact: 'ocioso', envio: 'ocioso' } as const;

test('recarregar com uma mensagem na fila preserva a origem e espera decisão', () => {
  const abrir = bancada();
  abrir().enfileirar(fala);
  const volta = abrir();
  const { fila } = volta.ler();
  assert.deepEqual(fila.itens, [fala]);
  assert.equal(proximoDaFila(reagiuAsFases(fila, livre), livre), null);
  assert.equal(proximoDaFila(reagiuAsFases(fila, { ...livre, envio: 'confirmado' }), livre), null);
  assert.deepEqual(proximoDaFila(soltaPausa(fila), livre), fala);
  assert.deepEqual(abrir('outro').ler().fila.itens, []);
  assert.deepEqual(abrir('tara', 'b').ler().fila.itens, []);
  volta.retirar(fala.id);
  assert.deepEqual(abrir().ler().fila.itens, []);
});

test('recusada continua recuperável depois de outro envio e de recarregar', async (t) => {
  const abrir = bancada();
  const lista = abrir();
  let recusar = true;
  const controle = createControleEnvio('tara', {
    postar: async () => {
      if (recusar) throw { status: 422 };
      return { enfileirada: true, tmux_delivered: false, event_boundary_id: 2, sent_at: 1 };
    },
  });
  t.after(() => controle.dispose());
  controle.subscribe(() => lista.reagir(controle.getEstado().fase));
  lista.iniciar(fala, 10);
  await controle.enviar(fala.texto, undefined, fala.origem);
  assert.equal(controle.getEstado().fase, 'falhou');
  recusar = false;
  lista.iniciar({ ...fala, id: '2', origem: 'text' });
  await controle.enviar(fala.texto);
  assert.equal(controle.getEstado().fase, 'confirmado');
  const recusada = { ...fala, estado: 'recusada', emMs: 10 };
  assert.deepEqual(lista.ler().copias, [recusada]);
  assert.deepEqual(abrir().ler().copias, [recusada]);
  lista.iniciar(fala);
  await controle.enviar(fala.texto, undefined, fala.origem);
  assert.deepEqual(abrir().ler().copias, []);
});

test('interromper durante o despacho conserva só uma cópia incerta, fora da drenagem', () => {
  const abrir = bancada();
  const lista = abrir();
  lista.enfileirar(fala);
  lista.iniciar(fala, 10);
  for (const fase of ['enviando', 'aceito', 'nao-confirmado'] as const) {
    lista.reagir(fase);
    const { fila, copias } = abrir().ler();
    assert.equal(proximoDaFila(fila, livre), null);
    assert.deepEqual(copias, [{ ...fala, estado: 'incerta', emMs: 10 }]);
  }
  lista.reagir('confirmado');
  assert.deepEqual(abrir().ler().copias, []);
});

test('se a gravação falhar, enfileirar não autoriza limpar o campo', () => {
  const lista = criaPendencias('tara', 'a', {
    getItem: () => null,
    setItem: () => { throw new Error('sem espaço'); },
    removeItem: () => {},
  });
  assert.equal(lista.enfileirar(fala), false);
  assert.deepEqual(lista.ler().fila.itens, []);
  assert.equal(lista.ler().erro, true);
  lista.iniciar(fala, 10);
  lista.reagir('falhou');
  assert.deepEqual(lista.ler().copias, [{ ...fala, estado: 'recusada', emMs: 10 }]);
});

test('o primeiro replay recupera a fila provisória sem repetir o envio em curso', () => {
  const abrir = bancada();
  const antes = abrir('tara', null);
  antes.iniciar({ ...fala, id: 'outro' }, 10);
  antes.enfileirar(fala);
  abrir().recuperarProvisorias();
  const { fila, copias } = abrir().ler();
  assert.deepEqual(fila.itens, [fala]);
  assert.equal(proximoDaFila(fila, livre), null);
  assert.deepEqual(copias, [{ ...fala, id: 'outro', estado: 'incerta', emMs: 10 }]);
  const outra = abrir('tara', 'b');
  outra.recuperarProvisorias();
  assert.deepEqual(outra.ler().fila.itens, []);
  assert.deepEqual(outra.ler().copias, []);
});

test('primeiro replay e troca de sessão mantêm o POST ativo até o recibo', () => {
  const abrir = bancada();
  let atual = abrir('tara', null);
  atual.iniciar(fala);
  for (const sessao of ['a', null, 'b', 'c']) {
    const proxima = abrir('tara', sessao);
    proxima.recuperarProvisorias(atual);
    assert.equal(proxima.ler().ativa, fala.id);
    atual = proxima;
  }
  atual.reagir('confirmado');
  for (const sessao of [null, 'a', 'b', 'c']) {
    assert.deepEqual(abrir('tara', sessao).ler().copias, []);
  }
});

test('só o envio em curso muda de sessão, fila e recusa ficam na conversa', () => {
  const abrir = bancada();
  const antes = abrir();
  antes.iniciar(fala);
  antes.reagir('falhou');
  antes.enfileirar({ ...fala, id: '2' });
  antes.iniciar({ ...fala, id: '3' });
  const outra = abrir('tara', 'b');
  outra.recuperarProvisorias(antes);
  assert.equal(outra.ler().ativa, '3');
  assert.deepEqual(outra.ler().fila.itens, []);
  assert.deepEqual(abrir().ler().copias.map(c => c.id), ['1']);
  assert.deepEqual(abrir().ler().fila.itens.map(i => i.id), ['2']);
  outra.reagir('falhou');
  assert.equal(abrir('tara', 'b').ler().copias[0]?.estado, 'recusada');
});

test('o replay concilia a voz restaurada sem apagar a recusa ou usar eco antigo', () => {
  const abrir = bancada();
  const antes = abrir();
  antes.iniciar({ ...fala, id: 'recusa' }, 5);
  antes.reagir('falhou');
  antes.iniciar(fala, 10);
  const volta = abrir();
  const texto = '🎙 ' + fala.texto;
  volta.conciliar([{ texto, criadoEmMs: 9 }]);
  assert.equal(volta.ler().copias.length, 2);
  volta.conciliar([{ texto, criadoEmMs: 11 }]);
  assert.deepEqual(abrir().ler().copias.map(c => c.id), ['recusa']);
});

test('um eco tardio não quita duas mensagens iguais, nem após recarregar', () => {
  const abrir = bancada();
  const lista = abrir();
  const item = { ...fala, origem: 'text' } as const;
  lista.iniciar(item, 10);
  lista.reagir('entrega-incerta');
  lista.iniciar({ ...item, id: '2' }, 46_000);
  const eco = { texto: '<pasted_content id="1">\nsegunda\nlinha\n</pasted_content id="1">', criadoEmMs: 47_000 };
  lista.conciliar([eco]);
  assert.equal(lista.ler().ativa, '2');
  const volta = abrir();
  volta.conciliar([eco]);
  assert.deepEqual(volta.ler().copias.map(c => c.id), ['2']);
  volta.conciliar([eco, { ...eco, criadoEmMs: 48_000 }]);
  assert.deepEqual(abrir().ler().copias, []);
});
