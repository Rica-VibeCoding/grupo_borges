import assert from 'node:assert/strict';
import { test } from 'node:test';

import {
  GRACA_FIM_DO_PANE_MS,
  HOLD_CONCLUSAO_MS,
  createControleCompact,
  type ArmazenamentoCompact,
} from './compact.ts';
import {
  ESCAPE_COMPACT_MS,
  ETA_COMPACT_PADRAO_MS,
} from '@grupo_borges/cockpit-core/compact-eta';

// Relógio, timers e storage falsos — o mesmo padrão do usa-envio/stream-coalescer:
// a máquina nunca toca Date.now nem setTimeout de verdade no teste.
function relogioFalso(inicial = 1_000_000) {
  let atual = inicial;
  return {
    agora: () => atual,
    avancar(ms: number) {
      atual += ms;
    },
  };
}

type TimerFalso = { callback: () => void; atrasoMs: number; cancelado: boolean };

function agendadorFalso() {
  const timers: TimerFalso[] = [];
  let proximoId = 0;
  return {
    timers,
    agendar(callback: () => void, atrasoMs: number) {
      const timer = { callback, atrasoMs, cancelado: false };
      timers.push(timer);
      return ++proximoId as unknown as ReturnType<typeof setTimeout>;
    },
    cancelar(id: ReturnType<typeof setTimeout>) {
      const idx = (id as unknown as number) - 1;
      if (timers[idx]) timers[idx].cancelado = true;
    },
    /** Dispara o timer mais recente não cancelado, se existir. */
    dispararUltimo() {
      const timer = [...timers].reverse().find((t) => !t.cancelado);
      assert.ok(timer, 'nenhum timer armado para disparar');
      timer.cancelado = true;
      timer.callback();
    },
  };
}

function storageFalso(): ArmazenamentoCompact & { mapa: Map<string, string> } {
  const mapa = new Map<string, string>();
  return {
    mapa,
    getItem: (k: string) => mapa.get(k) ?? null,
    setItem: (k: string, v: string) => void mapa.set(k, v),
  };
}

test('iniciar — entra em compactando com o ETA padrão e persiste o início', () => {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const storage = storageFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });

  c.iniciar();
  const estado = c.getEstado();
  assert.equal(estado.fase, 'compactando');
  assert.equal(estado.desdeMs, 1_000_000);
  assert.equal(estado.etaMs, ETA_COMPACT_PADRAO_MS);
  assert.match(storage.mapa.get('cockpit:compact:v1:caseiro') ?? '', /"inicio":1000000/);
  c.dispose();
});

test('concluir — mede do envio ao timestamp do resumo, segura 400ms e volta ao ocioso', () => {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const storage = storageFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });

  // O feed reporta a hora DO SERVIDOR antes do envio, como faz de verdade. É
  // dela que sai a largada; o relógio do browser só move o cronômetro.
  c.registrarRelogioDoServidor(1_000_000);
  c.iniciar();
  // O resumo nasceu 2min12s depois do envio (timestamp da MENSAGEM, não da detecção).
  c.concluir('uuid-resumo', 1_000_000 + 132_000);

  let estado = c.getEstado();
  assert.equal(estado.fase, 'concluindo');
  assert.equal(estado.duracaoMs, 132_000);
  assert.deepEqual(estado.ultimoConcluido, { uuid: 'uuid-resumo', duracaoMs: 132_000 });

  // A duração real entrou no histórico e o início foi limpo.
  const gravado = JSON.parse(storage.mapa.get('cockpit:compact:v1:caseiro') ?? '{}') as {
    duracoes: number[];
    inicio: number | null;
  };
  assert.deepEqual(gravado.duracoes, [132_000]);
  assert.equal(gravado.inicio, null);

  // Hold de 400ms: o timer mais recente é o do hold (o escape foi cancelado).
  const hold = agendador.timers.at(-1);
  assert.equal(hold?.atrasoMs, HOLD_CONCLUSAO_MS);
  agendador.dispararUltimo();

  estado = c.getEstado();
  assert.equal(estado.fase, 'ocioso');
  assert.equal(estado.desdeMs, null);
  // ultimoConcluido SOBREVIVE à volta pro ocioso — o cartão lê a duração dele.
  assert.deepEqual(estado.ultimoConcluido, { uuid: 'uuid-resumo', duracaoMs: 132_000 });
  c.dispose();
});

test('ETA da rodada seguinte sai da mediana das últimas 5 durações reais', () => {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const storage = storageFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });

  const duracoes = [93_000, 108_000, 136_000, 150_000, 163_000];
  for (const d of duracoes) {
    c.registrarRelogioDoServidor(relogio.agora());
    c.iniciar();
    c.concluir(`uuid-${d}`, relogio.agora() + d);
    agendador.dispararUltimo(); // hold → ocioso
    assert.equal(c.getEstado().fase, 'ocioso');
  }

  c.iniciar();
  assert.equal(c.getEstado().etaMs, 136_000); // mediana das 5
  c.dispose();
});

test('escape — 6min sem resumo vira sem-retorno, e um resumo tardio ainda conclui', () => {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage: null,
  });

  c.registrarRelogioDoServidor(1_000_000);
  c.iniciar();
  const escape = agendador.timers.at(-1);
  assert.equal(escape?.atrasoMs, ESCAPE_COMPACT_MS);
  agendador.dispararUltimo();

  assert.equal(c.getEstado().fase, 'sem-retorno');

  // O resumo chegou DEPOIS do escape (sinal atrasado, não perdido): acolhe.
  c.concluir('uuid-tardio', 1_000_000 + 400_000);
  const estado = c.getEstado();
  assert.equal(estado.fase, 'concluindo');
  assert.equal(estado.duracaoMs, 400_000);
  c.dispose();
});

test('cancelar — volta ao ocioso, limpa o início e não registra duração', () => {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const storage = storageFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });

  c.iniciar();
  c.cancelar();
  assert.equal(c.getEstado().fase, 'ocioso');
  const gravado = JSON.parse(storage.mapa.get('cockpit:compact:v1:caseiro') ?? '{}') as {
    duracoes?: number[];
    inicio: number | null;
  };
  assert.equal(gravado.inicio, null);
  assert.deepEqual(gravado.duracoes ?? [], []);
  c.dispose();
});

test('concluir fora da espera é ignorado — resumo antigo do replay não dispara nada', () => {
  const c = createControleCompact('caseiro', { storage: null });
  c.concluir('uuid-antigo');
  assert.equal(c.getEstado().fase, 'ocioso');
  assert.equal(c.getEstado().ultimoConcluido, null);
  c.dispose();
});

test('retomada — início jovem no storage reabre em compactando com escape pelo restante', () => {
  const storage = storageFalso();
  storage.setItem(
    'cockpit:compact:v1:caseiro',
    JSON.stringify({ duracoes: [], inicio: 900_000 }),
  );
  const relogio = relogioFalso(1_000_000); // 100s depois do início
  const agendador = agendadorFalso();

  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });

  // Nasce ociosa: no servidor não há storage, e o primeiro render dos dois
  // lados tem de bater. A espera entra no efeito, depois da hidratação.
  assert.equal(c.getEstado().fase, 'ocioso');

  c.retomarDoStorage();
  const estado = c.getEstado();
  assert.equal(estado.fase, 'compactando');
  assert.equal(estado.desdeMs, 900_000);
  // O início guardado já é a largada real (ver `reconciliar`): o relógio não
  // volta a zero na primeira leitura do pane depois do refresh.
  assert.equal(estado.noPane, true);
  // O escape não rearma 6min cheios — só o que falta.
  assert.equal(agendador.timers.at(-1)?.atrasoMs, ESCAPE_COMPACT_MS - 100_000);
  c.dispose();
});

test('retomada — início velho demais é limpo e a máquina nasce ociosa', () => {
  const storage = storageFalso();
  storage.setItem(
    'cockpit:compact:v1:caseiro',
    JSON.stringify({ duracoes: [], inicio: 1_000 }),
  );
  const c = createControleCompact('caseiro', {
    agora: () => 1_000 + ESCAPE_COMPACT_MS + 1,
    storage,
  });
  c.retomarDoStorage();
  assert.equal(c.getEstado().fase, 'ocioso');
  const gravado = JSON.parse(storage.mapa.get('cockpit:compact:v1:caseiro') ?? '{}') as {
    inicio: number | null;
  };
  assert.equal(gravado.inicio, null);
  c.dispose();
});

test('retomada — refresh com o /compact ainda na fila, depois dos 6 min, volta na fila', () => {
  const storage = storageFalso();
  storage.setItem(
    'cockpit:compact:v1:caseiro',
    JSON.stringify({ duracoes: [], inicio: 1_000, marco: null, fila: true }),
  );
  const agendador = agendadorFalso();
  const c = createControleCompact('caseiro', {
    agora: () => 1_000 + ESCAPE_COMPACT_MS + 60_000,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  });
  c.retomarDoStorage();
  assert.equal(c.getEstado().fase, 'compactando');
  assert.equal(c.getEstado().noPane, false, 'continua na fila, sem cronômetro do compact');
  assert.equal(agendador.timers.at(-1)?.atrasoMs, ESCAPE_COMPACT_MS);
  c.dispose();
});

test('storage quebrado (JSON inválido, durações sujas) não derruba a máquina', () => {
  const storage = storageFalso();
  storage.setItem('cockpit:compact:v1:caseiro', '{não é json');
  const c = createControleCompact('caseiro', { storage });
  assert.equal(c.getEstado().fase, 'ocioso');
  assert.equal(c.getEstado().etaMs, ETA_COMPACT_PADRAO_MS);
  c.dispose();
});

test('dispose — timers param de agir e transições não notificam mais', () => {
  const agendador = agendadorFalso();
  const c = createControleCompact('caseiro', {
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage: null,
  });
  let notificacoes = 0;
  c.subscribe(() => {
    notificacoes += 1;
  });

  c.iniciar();
  assert.equal(notificacoes, 1);
  c.dispose();

  c.cancelar(); // no-op pós-dispose
  assert.equal(notificacoes, 1);
  assert.equal(c.getEstado().fase, 'compactando'); // congelado no descarte
});

/**
 * O DEFEITO DE 05/08, no tamanho real.
 *
 * O iPhone do Rica estava adiantado em relação à VPS. A guarda que decidia a
 * conclusão comparava o timestamp do resumo (servidor) com `desdeMs`
 * (browser), então ela ficava falsa para sempre: `concluir` nunca disparava, o
 * composer ficava travado até o escape de 6 min, e a mensagem que ele mandou
 * nesse intervalo foi engolida pela trava.
 *
 * Com a largada no relógio do servidor, a deriva do celular deixa de existir
 * para esta conta.
 */
test('celular adiantado 3 min não impede o resumo de concluir o compact', () => {
  const DERIVA_MS = 180_000;
  const relogioDoBrowser = relogioFalso(1_000_000 + DERIVA_MS);
  const agendador = agendadorFalso();
  const c = createControleCompact('caseiro', {
    agora: relogioDoBrowser.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage: null,
  });

  c.registrarRelogioDoServidor(1_000_000);
  c.iniciar();
  assert.equal(c.getEstado().marcoServidorMs, 1_000_000);

  // O resumo nasce 164s depois no relógio DO SERVIDOR — e ainda assim é
  // ANTERIOR ao `desdeMs` do browser, que é o que travava tudo.
  const fimNoServidor = 1_000_000 + 164_000;
  assert.ok(fimNoServidor < c.getEstado().desdeMs!, 'o cenário perdeu a deriva que reproduz o bug');

  c.concluir('uuid-resumo', fimNoServidor);
  assert.equal(c.getEstado().fase, 'concluindo');
  assert.equal(c.getEstado().duracaoMs, 164_000);
  c.dispose();
});

test('retomada após refresh traz o marco do servidor junto do início', () => {
  const agendador = agendadorFalso();
  const storage = storageFalso();
  const dependencias = {
    agora: () => 1_000_500,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage,
  };

  const antes = createControleCompact('caseiro', dependencias);
  antes.registrarRelogioDoServidor(999_000);
  antes.iniciar();
  antes.dispose();

  const depois = createControleCompact('caseiro', dependencias);
  // NASCE OCIOSA — este é o conserto do hydration mismatch de estrutura
  // (3c58b8ec). No servidor não existe `localStorage`, então a máquina lá
  // nasce ociosa; se aqui ela nascesse `compactando`, a `BarraCompact`
  // existiria num lado e não no outro e o React reclamaria na hidratação.
  assert.equal(depois.getEstado().fase, 'ocioso');

  // A espera só é aplicada no efeito, DEPOIS da hidratação — e notificando,
  // senão o React não reconcilia (react#26095).
  let notificacoes = 0;
  depois.subscribe(() => {
    notificacoes += 1;
  });
  depois.retomarDoStorage();
  assert.equal(depois.getEstado().fase, 'compactando');
  assert.equal(notificacoes, 1, 'retomada muda sem avisar é retomada que não pinta');
  // Sem o marco persistido, a espera retomada não teria linha de base e o
  // primeiro resumo VELHO do replay concluiria na hora.
  assert.equal(depois.getEstado().marcoServidorMs, 999_000);

  // Idempotente: o registry compartilha a máquina e o StrictMode monta 2x.
  depois.retomarDoStorage();
  assert.equal(notificacoes, 1);
  depois.dispose();
});

/* -------------------------------------------------------------------------- */
/* Reconciliação com o pane do servidor                                        */
/* -------------------------------------------------------------------------- */

function controleComSinal() {
  const relogio = relogioFalso();
  const agendador = agendadorFalso();
  const c = createControleCompact('caseiro', {
    agora: relogio.agora,
    agendar: agendador.agendar,
    cancelar: agendador.cancelar,
    storage: null,
  });
  c.iniciar();
  return { c, agendador, relogio };
}

test('reconciliar — o relógio da barra só larga quando o pane acusa o compact (fila não conta)', () => {
  const { c, relogio } = controleComSinal();
  assert.equal(c.getEstado().noPane, false, 'logo depois do clique o compact pode estar na fila');
  relogio.avancar(120_000);
  c.reconciliar(false);
  assert.equal(c.getEstado().desdeMs, 1_000_000, 'pane ainda sem compact: nada muda');
  c.reconciliar(true);
  assert.equal(c.getEstado().noPane, true);
  assert.equal(c.getEstado().desdeMs, 1_120_000, 'a largada é a do compact de verdade, não a do clique');
  relogio.avancar(5_000);
  c.reconciliar(true);
  assert.equal(c.getEstado().desdeMs, 1_120_000, 'segunda leitura não rearma o relógio');
  c.dispose();
});

test('reconciliar — pane que nunca compactou não derruba a espera (o /compact pode estar na fila)', () => {
  const { c } = controleComSinal();
  c.reconciliar(false);
  c.reconciliar(false);
  assert.equal(c.getEstado().fase, 'compactando');
  c.dispose();
});

test('reconciliar — /compact na fila do turno em voo espera além dos 6 min e o prazo larga no início real', () => {
  const { c, agendador, relogio } = controleComSinal();
  relogio.avancar(ESCAPE_COMPACT_MS - 1_000);
  c.reconciliar(false, true);
  assert.equal(agendador.timers.at(-1)?.atrasoMs, ESCAPE_COMPACT_MS, 'a fila visível empurra o prazo');
  relogio.avancar(ESCAPE_COMPACT_MS - 1_000);
  c.reconciliar(false, true);
  assert.equal(c.getEstado().fase, 'compactando');
  assert.equal(c.getEstado().noPane, false, 'ainda na fila');
  c.reconciliar(true, false);
  assert.equal(c.getEstado().noPane, true);
  assert.equal(agendador.timers.at(-1)?.atrasoMs, ESCAPE_COMPACT_MS, 'o prazo do compact larga quando ele começa');
  c.dispose();
});

test('reconciliar — pane vazio antes de a fila aparecer não arma a graça (o Enter pode demorar)', () => {
  const { c, agendador } = controleComSinal();
  c.reconciliar(false, false);
  c.reconciliar(false, false);
  assert.equal(agendador.timers.filter((t) => !t.cancelado && t.atrasoMs === GRACA_FIM_DO_PANE_MS).length, 0);
  assert.equal(c.getEstado().fase, 'compactando');
  c.dispose();
});

test('reconciliar — a fila sumiu sem o compact começar: após a graça, sem retorno', () => {
  const { c, agendador } = controleComSinal();
  c.reconciliar(false, true);
  c.reconciliar(false, false);
  c.reconciliar(false, false);
  const graca = agendador.timers.filter((t) => !t.cancelado && t.atrasoMs === GRACA_FIM_DO_PANE_MS);
  assert.equal(graca.length, 1, 'a graça arma uma vez só');
  agendador.dispararUltimo();
  assert.equal(c.getEstado().fase, 'sem-retorno');
  c.dispose();
});

test('reconciliar — compactava e o pane parou sem resumo: após a graça a barra sai', () => {
  const { c, agendador } = controleComSinal();
  c.reconciliar(true);
  c.reconciliar(false);
  assert.equal(agendador.timers.at(-1)?.atrasoMs, GRACA_FIM_DO_PANE_MS);
  assert.equal(c.getEstado().fase, 'compactando', 'dá tempo do resumo chegar no feed');
  agendador.dispararUltimo();
  // O pane já provou que o compact acabou: aviso de "sem retorno" aqui seria
  // a barra mentindo do outro lado.
  assert.equal(c.getEstado().fase, 'ocioso');
  c.dispose();
});

test('reconciliar — o resumo chegando dentro da graça conclui normalmente', () => {
  const { c } = controleComSinal();
  c.reconciliar(true);
  c.reconciliar(false);
  c.concluir('uuid-resumo');
  assert.equal(c.getEstado().fase, 'concluindo');
  c.dispose();
});

test('reconciliar — pane voltando a compactar durante a graça cancela o fim', () => {
  const { c, agendador } = controleComSinal();
  c.reconciliar(true);
  c.reconciliar(false);
  c.reconciliar(true);
  // O que sobra armado é o escape original, não a graça.
  assert.notEqual(agendador.timers.at(-1)?.atrasoMs, GRACA_FIM_DO_PANE_MS);
  assert.equal(c.getEstado().fase, 'compactando');
  c.dispose();
});

test('reconciliar — leitura nula do pane não afirma nada', () => {
  const { c, agendador } = controleComSinal();
  c.reconciliar(true);
  c.reconciliar(null);
  assert.notEqual(agendador.timers.at(-1)?.atrasoMs, GRACA_FIM_DO_PANE_MS);
  assert.equal(c.getEstado().fase, 'compactando');
  c.dispose();
});

test('reconciliar — a duração medida não conta o tempo na fila', () => {
  const { c, relogio } = controleComSinal();
  c.registrarRelogioDoServidor(5_000_000);
  relogio.avancar(90_000);
  c.registrarRelogioDoServidor(5_090_000); // o agente seguiu no turno, na fila
  c.reconciliar(true);
  c.concluir('uuid-resumo', 5_130_000);
  assert.equal(c.getEstado().ultimoConcluido?.duracaoMs, 40_000);
  c.dispose();
});
