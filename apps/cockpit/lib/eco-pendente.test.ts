import assert from 'node:assert/strict';
import { beforeEach, describe, it } from 'node:test';

import {
  assinaPendentes,
  descartaEcoPendente,
  lePendentes,
  limpaEcoPendente,
  reconciliaPendentes,
  registraEcoPendente,
  temPendencia,
  assinaEntrega,
  PRAZO_CC_MS,
} from './eco-pendente.ts';

beforeEach(() => limpaEcoPendente());

function mensagensReais(...textos: string[]): Array<{ texto: string; criadoEmMs: number }> {
  const criadoEmMs = Date.now() + 1_000;
  return textos.map((texto) => ({ texto, criadoEmMs }));
}

describe('eco pendente — a bolha que nasce no gesto, antes de o eco voltar', () => {
  it('registra e devolve na ordem em que foi mandado', () => {
    registraEcoPendente('tara', 'primeira');
    registraEcoPendente('tara', 'segunda');

    assert.deepEqual(
      lePendentes('tara').map((p) => p.texto),
      ['primeira', 'segunda'],
    );
  });

  it('texto em branco não vira bolha', () => {
    registraEcoPendente('tara', '   ');
    assert.equal(lePendentes('tara').length, 0);
  });

  it('agentes não se misturam', () => {
    registraEcoPendente('tara', 'da tara');
    assert.equal(lePendentes('daniel').length, 0);
  });

  it('sem pendência devolve SEMPRE o mesmo array', () => {
    // `useSyncExternalStore` entra em laço infinito com snapshot novo a cada
    // leitura; `deepEqual` passaria exatamente no caso que quebra.
    assert.equal(lePendentes('tara'), lePendentes('tara'));
  });

  it('anexo mostra o envelope da imagem e reconcilia pela legenda', () => {
    const envelope =
      'Imagem enviada via cockpit:\n' +
      '/uploads/agents/tara/1786839427177-af0d6873f9d9.png\n' +
      'Caption: teste';

    registraEcoPendente('tara', 'teste', PRAZO_CC_MS, envelope);

    assert.equal(lePendentes('tara')[0]?.conteudo, envelope);
    reconciliaPendentes('tara', mensagensReais('teste'));
    assert.equal(lePendentes('tara').length, 0);
  });
});

describe('reconciliação — a pendência sai quando o eco entrega', () => {
  it('mensagem que chegou pelo eco some da lista otimista', () => {
    registraEcoPendente('tara', 'oi');
    reconciliaPendentes('tara', mensagensReais('conversa velha', 'oi'));

    assert.equal(lePendentes('tara').length, 0);
  });

  it('eco embrulhado como colagem casa com a bolha otimista', () => {
    registraEcoPendente('caseiro', 'Para de trazer isso\n\nListe os dispositivos');
    reconciliaPendentes(
      'caseiro',
      mensagensReais('\n\n<pasted_content id="f2de">\nPara de trazer isso\n\nListe os dispositivos \n</pasted_content id="f2de">\n'),
    );

    assert.equal(lePendentes('caseiro').length, 0);
  });

  it('duas iguais em sequência: o eco com uma só derruba UMA', () => {
    registraEcoPendente('tara', 'ok');
    registraEcoPendente('tara', 'ok');
    reconciliaPendentes('tara', mensagensReais('ok'));

    assert.equal(lePendentes('tara').length, 1);
  });

  it('mensagem antiga com a mesma legenda não remove o anexo novo', () => {
    registraEcoPendente('tara', 'teste');
    const envio = lePendentes('tara')[0]!;

    reconciliaPendentes('tara', [{ texto: 'teste', criadoEmMs: envio.emMs - 1 }]);

    assert.equal(lePendentes('tara').length, 1);
  });

  it('eco sem a mensagem preserva a bolha — é o caso da espera', () => {
    registraEcoPendente('tara', 'ainda subindo');
    reconciliaPendentes('tara', mensagensReais('conversa velha'));

    assert.equal(lePendentes('tara').length, 1);
  });

  it('poll que não muda nada NÃO notifica — senão o feed remonta a cada 3s', () => {
    registraEcoPendente('tara', 'esperando');
    let avisos = 0;
    assinaPendentes('tara', () => (avisos += 1));

    const antes = lePendentes('tara');
    reconciliaPendentes('tara', mensagensReais('outra coisa'));
    reconciliaPendentes('tara', mensagensReais('outra coisa'));

    assert.equal(avisos, 0);
    assert.equal(lePendentes('tara'), antes, 'mesmo array, não só igual');
  });

  it('reconciliar sem pendência nenhuma não explode nem notifica', () => {
    let avisos = 0;
    assinaPendentes('tara', () => (avisos += 1));
    reconciliaPendentes('tara', mensagensReais('qualquer coisa'));
    assert.equal(avisos, 0);
  });

  it('a entrega avisa quem está ouvindo', () => {
    let avisos = 0;
    const desassina = assinaPendentes('tara', () => (avisos += 1));

    registraEcoPendente('tara', 'oi');
    assert.equal(avisos, 1);

    reconciliaPendentes('tara', mensagensReais('oi'));
    assert.equal(avisos, 2);

    desassina();
    registraEcoPendente('tara', 'depois de sair');
    assert.equal(avisos, 2);
  });
});

describe('temPendencia — o prazo do composer pergunta por aqui', () => {
  it('falso sem envio, verdadeiro com envio em curso, falso depois da entrega', () => {
    assert.equal(temPendencia('tara'), false);

    registraEcoPendente('tara', 'subindo');
    assert.equal(temPendencia('tara'), true);

    reconciliaPendentes('tara', mensagensReais('subindo'));
    assert.equal(temPendencia('tara'), false);
  });

  it('agente sem pendência não segura o alarme do vizinho', () => {
    registraEcoPendente('tara', 'só dela');
    assert.equal(temPendencia('daniel'), false);
  });
});

describe('prazo independente do feed', () => {
  it('sem eco, cada prévia vence no próprio prazo e avisa o feed', (t) => {
    t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
    registraEcoPendente('tara', 'primeira');
    const segunda = registraEcoPendente('tara', 'segunda', PRAZO_CC_MS + 100);
    let avisos = 0;
    assinaPendentes('tara', () => avisos++);
    t.mock.timers.tick(PRAZO_CC_MS - 1);
    assert.equal(avisos, 0);
    t.mock.timers.tick(1);
    assert.equal(avisos, 1);
    assert.deepEqual(lePendentes('tara').map(p => p.id), [segunda]);
    t.mock.timers.tick(100);
    assert.equal(temPendencia('tara'), false);
  });

  it('ao voltar ao primeiro plano confere o prazo mesmo com timers suspensos', (t) => {
    t.mock.timers.enable({ apis: ['Date', 'setTimeout'] });
    const aba = Object.assign(new EventTarget(), { visibilityState: 'visible' });
    Object.defineProperty(globalThis, 'document', { configurable: true, value: aba });
    t.after(() => {
      limpaEcoPendente();
      Reflect.deleteProperty(globalThis, 'document');
    });
    registraEcoPendente('tara', 'sem eco');
    t.mock.timers.setTime(PRAZO_CC_MS + 1);
    aba.dispatchEvent(new Event('visibilitychange'));
    assert.equal(temPendencia('tara'), false);
  });

  it('reconciliar mesmo sem mensagem nova é o que expira', () => {
    registraEcoPendente('tara', 'nunca chega');
    const p = lePendentes('tara')[0] as { emMs: number };
    p.emMs = Date.now() - 200_000;

    reconciliaPendentes('tara', []); // o caso ocioso chama assim mesmo

    assert.equal(temPendencia('tara'), false);
  });
});

describe('descarte por falha — a bolha que o POST provou que não saiu', () => {
  it('sem descarte, uma pendência de tentativa que falhou fica órfã até o prazo de 3 min', () => {
    // Reproduz o achado [2] da auditoria (09/08): `registraEcoPendente` roda
    // em `composer.tsx:402`, ANTES do `await envio.enviar`. Quando o POST
    // rejeita com erro HTTP real (409 "Tara ocupada", rede, 4xx/5xx), a
    // máquina de envio vai pra `falhou` — mas nada nesta lista sabia disso.
    registraEcoPendente('tara', 'texto que nunca saiu');

    // O POST rejeitou (simulado — nada aqui reconcilia nem descarta), e a
    // tela já mostra a faixa "não saiu". A bolha, sem intervenção, continua
    // pintando "enviado" no feed.
    assert.equal(temPendencia('tara'), true, 'a bolha ainda está lá, contradizendo a faixa de erro');
  });

  it('descartaEcoPendente remove só a pendência da tentativa que falhou, por id', () => {
    const id1 = registraEcoPendente('tara', 'primeira tentativa');
    const id2 = registraEcoPendente('tara', 'primeira tentativa'); // mesmo texto, reenvio
    assert.ok(id1 && id2 && id1 !== id2, 'duas tentativas geram ids distintos mesmo com texto igual');

    descartaEcoPendente('tara', id1!);

    assert.deepEqual(
      lePendentes('tara').map((p) => p.id),
      [id2],
      'só a tentativa que falhou some — a outra continua esperando o eco',
    );
  });

  it('descartar id que não existe (já reconciliado, já expirado) não explode nem mexe no resto', () => {
    registraEcoPendente('tara', 'fica');
    descartaEcoPendente('tara', 'eco-inexistente');
    assert.equal(lePendentes('tara').length, 1);
  });
});

describe('recibo de entrega — o que desfaz o âmbar', () => {
  it('a entrega avisa com o TEXTO, que é o que a máquina casa', () => {
    const recebidos: string[] = [];
    assinaEntrega('tara', (t) => recebidos.push(t));

    registraEcoPendente('tara', 'oi');
    reconciliaPendentes('tara', mensagensReais('oi'));

    assert.deepEqual(recebidos, ['oi']);
  });

  it('a bolha morre aos 45s — o teto é o silêncio que o Rica aguenta', () => {
    // A pendência segura o prazo do alarme de entrega, então o teto dela é o
    // tempo que o Rica fica com a mensagem na tela sem ninguém dizer se ela
    // entrou. Se este caso ficar vermelho porque alguém esticou o número, leia
    // o porquê em `PRAZO_CC_MS`.
    registraEcoPendente('canarinho', 'no claude code', PRAZO_CC_MS);
    const p = lePendentes('canarinho')[0] as { emMs: number };
    p.emMs = Date.now() - 60_000;

    reconciliaPendentes('canarinho', mensagensReais('outra coisa'));

    assert.equal(lePendentes('canarinho').length, 0, '60s já passou dos 45s');
  });

  it('quem não diz o prazo herda o do Claude Code', () => {
    registraEcoPendente('tara', 'sem prazo declarado');
    assert.equal((lePendentes('tara')[0] as { prazoMs: number }).prazoMs, PRAZO_CC_MS);
  });

  it('pendência que só EXPIROU não vira recibo — nada provou a entrega', () => {
    const recebidos: string[] = [];
    assinaEntrega('tara', (t) => recebidos.push(t));

    registraEcoPendente('tara', 'perdida');
    // Envelhece à força: o prazo é de 3 min.
    const p = lePendentes('tara')[0] as { emMs: number };
    p.emMs = Date.now() - 200_000;
    reconciliaPendentes('tara', mensagensReais('outra coisa'));

    assert.equal(lePendentes('tara').length, 0, 'saiu da lista');
    assert.deepEqual(recebidos, [], 'mas NÃO foi anunciada como entregue');
  });
});
