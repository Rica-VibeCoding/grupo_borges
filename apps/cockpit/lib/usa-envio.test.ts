import assert from 'node:assert/strict';
import { test } from 'node:test';

import { aparenciaDe } from '../components/shell/aparencia-envio.ts';
import { PRAZO_ECO_MS } from './envio.ts';
import { ATRASOS_DA_RETENTATIVA_MS } from './recusa-transitoria.ts';
import {
  createControleEnvio,
  type ConstrutorFonteEventosEnvio,
  type FonteEventosEnvio,
} from './usa-envio.ts';

type CallbackTimer = () => void;

function relogioFake(inicio = 1_000) {
  let agora = inicio;
  let proximoId = 0;
  const timers = new Map<number, { callback: CallbackTimer; quando: number }>();
  return {
    agora: () => agora,
    agendar(callback: CallbackTimer, atraso: number) {
      const id = ++proximoId;
      timers.set(id, { callback, quando: agora + atraso });
      return id as unknown as ReturnType<typeof setTimeout>;
    },
    cancelar(timer: ReturnType<typeof setTimeout>) {
      timers.delete(timer as unknown as number);
    },
    avancar(ms: number) {
      agora += ms;
      const vencidos = [...timers.entries()]
        .filter(([, timer]) => timer.quando <= agora)
        .sort((a, b) => a[1].quando - b[1].quando);
      for (const [id, timer] of vencidos) {
        timers.delete(id);
        timer.callback();
      }
    },
    quantidade: () => timers.size,
  };
}

function fonteFake() {
  const instancias: FakeFonte[] = [];

  class FakeFonte implements FonteEventosEnvio {
    readonly ouvintes = new Map<string, ((evento: { data: string }) => void)[]>();
    readonly url: string;
    onerror: (() => void) | null = null;
    fechada = false;

    constructor(url: string) {
      this.url = url;
      instancias.push(this);
    }

    addEventListener(
      tipo: string,
      ouvinte: (evento: { data: string }) => void,
    ): void {
      const atuais = this.ouvintes.get(tipo) ?? [];
      atuais.push(ouvinte);
      this.ouvintes.set(tipo, atuais);
    }

    close(): void {
      this.fechada = true;
    }

    emitirMensagem(id: number, papel: 'user' | 'assistant', texto: string): void {
      const data = JSON.stringify({
        id,
        message: { role: papel, content: texto },
      });
      for (const ouvinte of this.ouvintes.get('message') ?? []) {
        ouvinte({ data });
      }
    }

    /** Fecha o replay — é o que a sonda de fronteira espera para responder. */
    emitirFimDoReplay(): void {
      for (const ouvinte of this.ouvintes.get('replay-end') ?? []) {
        ouvinte({ data: '' });
      }
    }

    /** A sonda de fronteira é a única que pede a ponta recente do histórico. */
    ehSonda(): boolean {
      return this.url.includes('recentes=1');
    }
  }

  return {
    FonteEventos: FakeFonte as unknown as ConstrutorFonteEventosEnvio,
    instancias,
  };
}

function resposta(fronteira: number) {
  return {
    tmux_delivered: true,
    sent_at: 123,
    event_boundary_id: fronteira,
  };
}

for (const via of ['turno', 'fila', 'absorvida']) {
  for (const incerto of [true, false]) {
    test(`entrega ${via} confirma por delivery_id após ${incerto ? '409 incerto' : '200 sem eco'}`, async () => {
      const fonte = fonteFake();
      const relogio = relogioFake();
      let posts = 0;
      const controle = createControleEnvio('tara', {
        postar: async () => {
          posts += 1;
          if (incerto) throw Object.assign(new Error('incerto'), {
            status: 409, deliveryOutcome: 'uncertain', deliveryId: 'd1', eventBoundaryId: 40,
          });
          return { ...resposta(40), delivery_id: 'd1' };
        },
        FonteEventos: fonte.FonteEventos,
        agora: relogio.agora, agendar: relogio.agendar, cancelar: relogio.cancelar,
      });
      await controle.enviar('faz isso');
      if (!incerto) {
        // Outro item do feed pode avançar além do id do recibo antes do prazo.
        fonte.instancias[0]!.emitirMensagem(100, 'assistant', 'trabalhando');
        relogio.avancar(PRAZO_ECO_MS);
      }
      assert.equal(controle.getEstado().fase, 'nao-confirmado');
      const stream = fonte.instancias.find((item) => item.url.startsWith('/api/stream?'));
      assert.ok(stream, 'a confirmação deve ter replay desde a fronteira do POST');
      assert.match(stream.url, /since_id=40/);
      const emitir = (agent_slug: string, delivery_id: string, id: number) => {
        for (const ouvinte of stream.ouvintes.get('entrega.confirmada') ?? []) {
          ouvinte({ data: JSON.stringify({ id, agent_slug, payload: { agent_slug, delivery_id, via } }) });
        }
      };
      emitir('daniel', 'd1', 41);
      emitir('tara', 'outro', 42);
      assert.equal(controle.getEstado().fase, 'nao-confirmado');
      emitir('tara', 'd1', 43);
      assert.equal(controle.getEstado().fase, 'confirmado');
      assert.equal(posts, 1, 'confirmar nunca deve reenviar');
      assert.equal(stream.fechada, true);
      controle.dispose();
    });
  }
}

test('200 com delivery_id mantém a confirmação habitual pelo recibo da fila do CLI', async () => {
  const fonte = fonteFake();
  const controle = createControleEnvio('tara', {
    postar: async () => ({ ...resposta(40), delivery_id: 'd1' }),
    FonteEventos: fonte.FonteEventos,
  });
  await controle.enviar('faz isso');
  const data = JSON.stringify({ id: 41, kind: 'queued', content: 'faz isso', message: null });
  for (const ouvinte of fonte.instancias[0]!.ouvintes.get('message') ?? []) ouvinte({ data });
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'confirmado');
  assert.ok(estado.fase === 'confirmado' && estado.fila);
  controle.dispose();
});

test('confirmação de entrega reconecta com o mesmo delivery_id e sem novo POST', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  let posts = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => {
      posts += 1;
      throw Object.assign(new Error('incerto'), {
        status: 409, deliveryOutcome: 'uncertain', deliveryId: 'd1', eventBoundaryId: 0,
      });
    },
    FonteEventos: fonte.FonteEventos,
    agendar: relogio.agendar, cancelar: relogio.cancelar,
  });
  await controle.enviar('faz isso');
  fonte.instancias[0]!.onerror?.();
  relogio.avancar(1_000);
  assert.equal(fonte.instancias.length, 2);
  assert.match(fonte.instancias[1]!.url, /^\/api\/stream\?since_id=0/);
  const data = JSON.stringify({ id: 1, agent_slug: 'tara', payload: {
    agent_slug: 'tara', delivery_id: 'd1', via: 'turno',
  } });
  for (const ouvinte of fonte.instancias[0]!.ouvintes.get('entrega.confirmada') ?? []) ouvinte({ data });
  assert.equal(controle.getEstado().fase, 'nao-confirmado', 'a fonte fechada não confirma');
  for (const ouvinte of fonte.instancias[1]!.ouvintes.get('entrega.confirmada') ?? []) ouvinte({ data });
  assert.equal(controle.getEstado().fase, 'confirmado');
  assert.equal(posts, 1);
  controle.dispose();
});

test('POST instala a fronteira, fica aceito e o eco user confirma', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => resposta(40),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  const promessa = controle.enviar('faz isso');
  assert.equal(controle.getEstado().fase, 'enviando');
  await promessa;
  assert.equal(controle.getEstado().fase, 'aceito');
  assert.match(fonte.instancias[0]!.url, /since_id=40/);

  fonte.instancias[0]!.emitirMensagem(41, 'user', 'faz isso');
  assert.equal(controle.getEstado().fase, 'confirmado');
  assert.equal(fonte.instancias[0]!.fechada, true);
  assert.equal(relogio.quantidade(), 0);
});

test('erro de rede sem resposta fica não confirmado e não abre o stream', async () => {
  const fonte = fonteFake();
  const erro = new Error('rede caiu');
  const controle = createControleEnvio('tara', {
    postar: async () => {
      throw erro;
    },
    FonteEventos: fonte.FonteEventos,
  });

  await controle.enviar('faz isso');

  const estado = controle.getEstado();
  assert.equal(estado.fase, 'nao-confirmado');
  if (estado.fase === 'nao-confirmado') {
    assert.strictEqual(estado.erro, erro);
  }
  assert.equal(fonte.instancias.length, 0);
});

// `falhou` não foi aposentado quando o `tmux_delivered` saiu de lá: erro HTTP
// real continua sendo dele, e é a única fase em que a tela AFIRMA que a
// mensagem não saiu — porque ali ela sabe.
//
// O detalhe MUDOU em 15/08: um 409 que o back afirma não ter entregue passa
// primeiro pela retentativa (ver os três testes abaixo). Este caso usa um erro
// HTTP sem detalhe conhecido, que continua indo direto para o vermelho.
test('rejeição 422 do POST é falha real, e ali a tela afirma que não saiu', async () => {
  const erro = Object.assign(new Error('coisa nova'), { status: 422 });
  const resultados: boolean[] = [];
  const controle = createControleEnvio('tara', {
    postar: async () => {
      throw erro;
    },
  });

  await controle.enviar('faz isso', undefined, 'text', (aceito) => resultados.push(aceito));

  const fase = controle.getEstado().fase;
  assert.equal(fase, 'falhou');
  assert.deepEqual(resultados, [false]);
  assert.match(aparenciaDe(fase, 'Tara').frase ?? '', /não saiu/i);
});

test('409 incerto preserva a pendência e não afirma que a mensagem falhou', async () => {
  const relogio = relogioFake();
  const erro = Object.assign(new Error('agent_pane_unavailable'), {
    status: 409,
    detail: 'agent_pane_unavailable',
    deliveryOutcome: 'uncertain',
    safeToResend: false,
  });
  let pendenciasDesfeitas = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => {
      throw erro;
    },
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('faz isso', () => {
    pendenciasDesfeitas += 1;
  });

  assert.equal(controle.getEstado().fase, 'nao-confirmado');
  assert.equal(pendenciasDesfeitas, 0);
});

// O DEFEITO QUE O RICA VIVEU: mandou, deu parar, mandou de novo, e o 409 do
// pane pintou a tela de vermelho pedindo intervenção — quando a entrega
// seguinte, sem conserto nenhum, voltou 200. O composer agora insiste sozinho.
test('409 do pane não pinta a tela: a máquina espera e tenta de novo', async () => {
  const relogio = relogioFake();
  const fonte = fonteFake();
  const resultados: boolean[] = [];
  let chamadas = 0;
  const controle = createControleEnvio('canarinho', {
    postar: async () => {
      chamadas += 1;
      if (chamadas === 1) {
        throw Object.assign(new Error('agent_pane_unavailable'), {
          status: 409,
          detail: 'agent_pane_unavailable',
        });
      }
      return resposta(70);
    },
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('conta de 1 a 10', undefined, 'text', (aceito) => resultados.push(aceito));
  // Continua em `enviando`, e é o ponto: a porta segue recusando `envio-em-voo`,
  // então o que ele escrever nesses segundos vai para a fila, não para o
  // vermelho.
  assert.equal(controle.getEstado().fase, 'enviando');
  assert.deepEqual(resultados, []);

  relogio.avancar(ATRASOS_DA_RETENTATIVA_MS[0]);
  await Promise.resolve();
  await Promise.resolve();

  assert.equal(chamadas, 2);
  assert.equal(controle.getEstado().fase, 'aceito');
  assert.deepEqual(resultados, [true]);
});

test('esgotadas as tentativas, o vermelho volta — a recuperação não esconde o defeito', async () => {
  const relogio = relogioFake();
  let chamadas = 0;
  const controle = createControleEnvio('canarinho', {
    postar: async () => {
      chamadas += 1;
      throw Object.assign(new Error('agent_pane_unavailable'), {
        status: 409,
        detail: 'agent_pane_unavailable',
      });
    },
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('faz isso');
  for (const atraso of ATRASOS_DA_RETENTATIVA_MS) {
    relogio.avancar(atraso);
    await Promise.resolve();
    await Promise.resolve();
  }

  assert.equal(chamadas, ATRASOS_DA_RETENTATIVA_MS.length + 1);
  assert.equal(controle.getEstado().fase, 'falhou');
});

// Timer solto depois do dispose reabriria um POST para um agente que a tela já
// deixou — e a bolha otimista dele foi desfeita há muito.
test('dispose durante a espera cancela a retentativa', async () => {
  const relogio = relogioFake();
  let chamadas = 0;
  const controle = createControleEnvio('canarinho', {
    postar: async () => {
      chamadas += 1;
      throw Object.assign(new Error('agent_pane_unavailable'), {
        status: 409,
        detail: 'agent_pane_unavailable',
      });
    },
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('faz isso');
  controle.dispose();
  relogio.avancar(ATRASOS_DA_RETENTATIVA_MS[0]);
  await Promise.resolve();

  assert.equal(chamadas, 1);
  assert.equal(relogio.quantidade(), 0);
});

// `tmux_delivered: false` é ausência de prova, não erro: o `send_message` só
// devolve `true` com prova observável no pane, e pane em turno ativo não mostra
// essa prova embora o texto entre na fila. Mandar isso pra `falhou` era pior
// aqui do que no anexo — `falhou` oferece "tentar de novo" como caminho óbvio, e
// reenviar um texto que ENTROU faz o agente rodar o mesmo comando duas vezes.
//
// O teste trava a corrente inteira: da resposta do backend até a frase na tela.
test('tmux_delivered false vai para não confirmado, e a tela não afirma que não chegou', async () => {
  const controle = createControleEnvio('tara', {
    postar: async () => ({ ...resposta(10), tmux_delivered: false }),
  });

  await controle.enviar('faz isso');

  const fase = controle.getEstado().fase;
  assert.equal(fase, 'nao-confirmado');

  const naTela = aparenciaDe(fase, 'Tara');
  assert.match(naTela.frase ?? '', /não consegui confirmar/i);
  assert.match(naTela.frase ?? '', /confira no chat/i);
  assert.doesNotMatch(naTela.frase ?? '', /não saiu|não recebeu|não chegou|nada foi entregue/i);
});

test('timer externo ao redutor transforma aceito em não confirmado no prazo', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => resposta(10),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('sem eco');
  relogio.avancar(PRAZO_ECO_MS - 1);
  assert.equal(controle.getEstado().fase, 'aceito');
  relogio.avancar(1);
  assert.equal(controle.getEstado().fase, 'nao-confirmado');
});

test('mandar de novo só atua em não confirmado e preserva a proteção de texto idêntico', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  let chamadas = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => resposta(chamadas++ === 0 ? 10 : 11),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.reenviar();
  assert.equal(chamadas, 0);
  await controle.enviar('ok');
  relogio.avancar(PRAZO_ECO_MS);
  await controle.reenviar();
  assert.equal(chamadas, 2);

  fonte.instancias[1]!.emitirMensagem(12, 'user', 'ok');
  assert.equal(controle.getEstado().fase, 'aceito');
  fonte.instancias[1]!.emitirMensagem(13, 'user', 'ok');
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('HTTP 500 no reenvio continua permitindo outra tentativa', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  let chamadas = 0;
  let pendenciasDesfeitas = 0;
  const controle = createControleEnvio('tara', {
    postar: async () => {
      chamadas += 1;
      if (chamadas === 1) return resposta(10);
      throw Object.assign(new Error('erro do servidor'), { status: 500 });
    },
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('ok');
  relogio.avancar(PRAZO_ECO_MS);
  await controle.reenviar(() => {
    pendenciasDesfeitas += 1;
  });

  assert.equal(controle.getEstado().fase, 'nao-confirmado');
  assert.equal(pendenciasDesfeitas, 0);
});

test('dispose fecha fonte, mata timers e ignora POST que termina depois', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  let resolver!: (valor: ReturnType<typeof resposta>) => void;
  const pendente = new Promise<ReturnType<typeof resposta>>((resolve) => {
    resolver = resolve;
  });
  const controle = createControleEnvio('tara', {
    postar: async () => pendente,
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });
  let publicacoes = 0;
  controle.subscribe(() => {
    publicacoes += 1;
  });

  const envio = controle.enviar('demorado');
  assert.equal(publicacoes, 1);
  controle.dispose();
  resolver(resposta(20));
  await envio;

  assert.equal(publicacoes, 1);
  assert.equal(fonte.instancias.length, 0);
  assert.equal(relogio.quantidade(), 0);
});

test('reconexão preserva cursor e replaya a partir do último item observado', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => resposta(20),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
    atrasoReconexaoMs: 50,
  });

  await controle.enviar('alvo');
  fonte.instancias[0]!.emitirMensagem(21, 'assistant', 'trabalhando');
  fonte.instancias[0]!.onerror?.();
  assert.equal(fonte.instancias[0]!.fechada, true);

  relogio.avancar(50);
  assert.equal(fonte.instancias.length, 2);
  assert.match(fonte.instancias[1]!.url, /since_id=21/);
  fonte.instancias[1]!.emitirMensagem(22, 'user', 'alvo');
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('dispose durante reconexão cancela espera e impede nova fonte', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => resposta(30),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
    atrasoReconexaoMs: 50,
  });

  await controle.enviar('alvo');
  fonte.instancias[0]!.onerror?.();
  assert.equal(relogio.quantidade(), 2);
  controle.dispose();
  assert.equal(relogio.quantidade(), 0);

  relogio.avancar(50);
  assert.equal(fonte.instancias.length, 1);
});

test('texto DIGITADO que começa com o emoji não é descascado', async () => {
  // O falso positivo de descascar sempre: o eco viria igual ao digitado, e
  // tirar o prefixo de um lado só quebraria a comparação.
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('daniel', {
    postar: async () => resposta(5),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('🎙 é o nome do canal');
  fonte.instancias[0]!.emitirMensagem(6, 'user', '🎙 é o nome do canal');
  assert.equal(controle.getEstado().fase, 'confirmado');
});

test('rascunho transcrito preserva origem de voz depois da revisão', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  let origemPostada: string | undefined;
  const controle = createControleEnvio('daniel', {
    postar: async (_slug, _texto, origem) => {
      origemPostada = origem;
      return resposta(20);
    },
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('texto revisado', undefined, 'stt');
  assert.equal(origemPostada, 'stt');
  controle.confirmarPorEco('🎙 texto revisado');
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'confirmado');
  assert.equal('texto' in estado ? estado.texto : null, 'texto revisado');
});

/**
 * A RESTRIÇÃO QUE O CONTRATO CARREGA. O 202 vem com `tmux_delivered: false` —
 * o texto não foi colado em pane nenhum, foi guardado no banco. Sem tratar o
 * `enfileirada` ANTES, a guarda de baixo leria isso como ausência de prova e
 * levaria a máquina a `nao-confirmado`: vermelho na tela do Rica por uma
 * entrega garantida, que é exatamente o defeito que a fila existe para matar.
 *
 * Este teste é o que impede alguém de reordenar as duas guardas.
 */
test('202 da fila do servidor confirma, e não cai em não confirmado', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => ({
      tmux_delivered: false,
      sent_at: 123,
      event_boundary_id: 40,
      enfileirada: true,
    }),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('faz isso');

  const estado = controle.getEstado();
  assert.equal(estado.fase, 'confirmado');
  assert.equal(estado.fase === 'confirmado' && estado.fila, true);
  assert.equal(aparenciaDe(estado.fase, 'Tara', { emFila: true }).frase, 'entrou na fila');
});

/** Sem prazo armado: o recibo já é a confirmação, e um timer aqui viraria
 *  `nao-confirmado` sozinho em 12s. */
test('o 202 não arma prazo de eco', async () => {
  const fonte = fonteFake();
  const relogio = relogioFake();
  const controle = createControleEnvio('tara', {
    postar: async () => ({
      tmux_delivered: false,
      sent_at: 123,
      event_boundary_id: 40,
      enfileirada: true,
    }),
    FonteEventos: fonte.FonteEventos,
    agora: relogio.agora,
    agendar: relogio.agendar,
    cancelar: relogio.cancelar,
  });

  await controle.enviar('faz isso');
  relogio.avancar(PRAZO_ECO_MS * 10);
  assert.equal(controle.getEstado().fase, 'confirmado');
});

/**
 * O stream continua sendo observado: a drenagem acontece minutos depois, e é o
 * eco dela que apaga a marca. Sem `observar`, a promessa "entrou na fila"
 * ficaria na tela para sempre.
 */
test('o 202 abre o stream na fronteira, para ver a drenagem chegar', async () => {
  const fonte = fonteFake();
  const controle = createControleEnvio('tara', {
    postar: async () => ({
      tmux_delivered: false,
      sent_at: 123,
      event_boundary_id: 40,
      enfileirada: true,
    }),
    FonteEventos: fonte.FonteEventos,
  });

  await controle.enviar('faz isso');
  assert.match(fonte.instancias[0]!.url, /since_id=40/);

  fonte.instancias[0]!.emitirMensagem(41, 'user', 'faz isso');
  const estado = controle.getEstado();
  assert.equal(estado.fase, 'confirmado');
  assert.equal(estado.fase === 'confirmado' && estado.fila, undefined, 'drenou: a marca sai');
});
