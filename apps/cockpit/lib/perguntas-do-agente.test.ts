import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import {
  aplicaEventoDePergunta,
  montaResposta,
  respondePergunta,
  type PerguntaPendente,
} from './perguntas-do-agente.ts';

const pendente = {
  kind: 'pending',
  request_id: 'r1',
  created_at_ms: 1000,
  questions: [
    {
      question: 'Publico agora?',
      header: 'Publicar',
      options: [{ label: 'Sim', description: 'vai pra 3008' }, { label: 'Depois' }],
      multiSelect: false,
    },
  ],
};

describe('aplicaEventoDePergunta', () => {
  it('pending entra na lista com as opções lidas', () => {
    const lista = aplicaEventoDePergunta([], pendente);
    assert.equal(lista.length, 1);
    assert.equal(lista[0].requestId, 'r1');
    assert.deepEqual(lista[0].perguntas[0].options, [
      { label: 'Sim', description: 'vai pra 3008' },
      { label: 'Depois', description: '' },
    ]);
  });

  it('answered e timeout tiram a pergunta', () => {
    const lista = aplicaEventoDePergunta([], pendente);
    assert.equal(aplicaEventoDePergunta(lista, { kind: 'answered', request_id: 'r1' }).length, 0);
    assert.equal(aplicaEventoDePergunta(lista, { kind: 'timeout', request_id: 'r1' }).length, 0);
  });

  it('o mesmo pending repetido (reconexão reenvia o snapshot) não duplica', () => {
    const uma = aplicaEventoDePergunta([], pendente);
    assert.equal(aplicaEventoDePergunta(uma, pendente).length, 1);
  });

  it('histórico do buffer em ordem (pending → answered) termina vazio', () => {
    let lista: readonly PerguntaPendente[] = [];
    for (const e of [pendente, { kind: 'answered', request_id: 'r1' }]) {
      lista = aplicaEventoDePergunta(lista, e);
    }
    assert.equal(lista.length, 0);
  });

  it('evento ilegível ou de pergunta desconhecida devolve a mesma referência', () => {
    const lista = aplicaEventoDePergunta([], pendente);
    assert.equal(aplicaEventoDePergunta(lista, null), lista);
    assert.equal(aplicaEventoDePergunta(lista, { kind: 'pending' }), lista);
    assert.equal(aplicaEventoDePergunta(lista, { kind: 'answered', request_id: 'outra' }), lista);
    assert.equal(aplicaEventoDePergunta(lista, { kind: 'pending', request_id: 'r2', questions: [] }), lista);
  });
});

describe('montaResposta', () => {
  it('junta marcados e texto livre por vírgula, como o v1', () => {
    assert.equal(montaResposta(['A', 'B'], '  outra coisa '), 'A, B, outra coisa');
    assert.equal(montaResposta(['Sim'], ''), 'Sim');
    assert.equal(montaResposta([], 'livre'), 'livre');
  });
});

describe('respondePergunta', () => {
  const resposta = (status: number) => (async () => new Response(null, { status })) as typeof fetch;

  it('posta as respostas no endpoint do request', async () => {
    let url = '';
    let corpo = '';
    const fake = (async (u: string, init: RequestInit) => {
      url = u;
      corpo = String(init.body);
      return new Response('{"ok":true}', { status: 200 });
    }) as unknown as typeof fetch;
    assert.equal(await respondePergunta('r 1', ['Sim'], fake), 'ok');
    assert.equal(url, '/api/ask_user/answer/r%201');
    assert.deepEqual(JSON.parse(corpo), { answers: ['Sim'] });
  });

  it('404 = já respondida em outra tela; outro erro e rede = falhou', async () => {
    assert.equal(await respondePergunta('r1', ['x'], resposta(404)), 'ja-respondida');
    assert.equal(await respondePergunta('r1', ['x'], resposta(500)), 'falhou');
    const caiu = (async () => { throw new Error('rede'); }) as typeof fetch;
    assert.equal(await respondePergunta('r1', ['x'], caiu), 'falhou');
  });
});
