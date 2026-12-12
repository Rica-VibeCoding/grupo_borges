import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { createStreamCoalescer } from '@grupo_borges/cockpit-core/stream-coalescer';

import { aplicaEventoDePergunta } from '../perguntas-do-agente.ts';
import { corridaEmVoo } from './corrida-em-voo.ts';
import { buildStreamUrl, buscaAnteriores, ouveAVoltaDaPagina } from './url-e-volta-do-stream.ts';
import { criaPrazoDePublicacao } from './prazo-de-publicacao.ts';
import type {
  CanarioStreamController, CanarioStreamOptions, CanarioStreamState,
  ClearTimer, EventSourceLike, SetTimer, TimerHandle,
} from './tipos-do-stream.ts';

export type {
  CanarioStreamController, CanarioStreamOptions, CanarioStreamState,
  CanarioStreamStatus, EventSourceConstructor, EventSourceLike,
} from './tipos-do-stream.ts';

const hora = (m: MessagePayload) => Date.parse(m.timestamp) || m.created_at * 1000;

export const INITIAL_CANARIO_STREAM_STATE: CanarioStreamState = {
  messages: [],
  sessaoResolvida: null,
  isRunning: false,
  isLoading: false,
  status: 'connecting',
  descartados: 0,
  perguntas: [],
};

export function createCanarioStream(
  options: CanarioStreamOptions,
): CanarioStreamController {
  const limit = options.limit ?? 500;
  const reconnectDelayMs = options.reconnectDelayMs ?? 1_000;
  const heartbeatTimeoutMs = options.heartbeatTimeoutMs ?? 35_000;
  const schedule: SetTimer = options.setTimeoutFn ??
    ((callback, delayMs) => setTimeout(callback, delayMs) as unknown as TimerHandle);
  const cancel: ClearTimer = options.clearTimeoutFn ?? ((handle) => clearTimeout(handle));

  let state = INITIAL_CANARIO_STREAM_STATE;
  let source: EventSourceLike | null = null;
  let reconnectTimer: TimerHandle | undefined;
  let watchdogTimer: TimerHandle | undefined;
  let disposed = false;
  let generation = 0;
  let cursorDaCauda = 0;
  let rewindId = 0;
  let borda: { id: number; quantidade: number } | null = null;
  const historico = new AbortController();
  const listeners = new Set<() => void>();

  function publish(next: CanarioStreamState): void {
    if (disposed) return;
    state = next;
    for (const listener of listeners) listener();
  }

  // Janela coberta no Chrome pausa rAF; texto para voz não pode esperar o próximo desenho.
  const prazo = criaPrazoDePublicacao(() => coalescer.flushNow(), schedule, cancel);
  const criaCoalescer = () => createStreamCoalescer<MessagePayload>({
    schedule: options.scheduleFrameFn,
    cancel: options.cancelFrameFn,
    idOf: (message) => message.id,
    onFlush(batch) {
      prazo.cancela();
      const messages = state.messages.concat(batch);
      // Na reconexão o intervalo chega por id, inclusive antes da última resposta.
      const intercalar = batch.some((m, i) => {
        const anterior = messages[state.messages.length + i - 1];
        return anterior && hora(m) < hora(anterior);
      });
      if (intercalar) messages.sort((a, b) => hora(a) - hora(b));
      const isRunning = intercalar ? corridaEmVoo(false, messages) : corridaEmVoo(state.isRunning, batch);
      publish({ ...state, messages, isRunning });
    },
  });
  let coalescer = criaCoalescer();
  const ultimoId = () => Math.max(cursorDaCauda, coalescer.lastId() ?? 0) || undefined;

  function clearWatchdog(): void {
    if (watchdogTimer !== undefined) {
      cancel(watchdogTimer);
      watchdogTimer = undefined;
    }
  }

  function armWatchdog(): void {
    clearWatchdog();
    watchdogTimer = schedule(() => {
      watchdogTimer = undefined;
      reconnect();
    }, heartbeatTimeoutMs);
  }

  function closeSource(): void {
    source?.close();
    source = null;
  }

  function reconnect(): void {
    if (disposed || reconnectTimer !== undefined) return;
    generation += 1;
    closeSource();
    clearWatchdog();
    prazo.cancela();
    publish({ ...state, isLoading: false, status: 'reconnecting' });
    reconnectTimer = schedule(() => {
      reconnectTimer = undefined;
      connect();
    }, reconnectDelayMs);
  }

  function connect(): void {
    if (disposed) return;

    // Fecha defensivamente antes de criar: a invariável é no máximo uma
    // conexão EventSource aberta, inclusive durante troca de rede/retry.
    closeSource();
    const connectionGeneration = ++generation;
    const sinceId = ultimoId();
    const streamUrl = buildStreamUrl(options.slug, options.sessionId, limit, sinceId, options.recentes ?? false);
    const nextSource = new options.eventSourceConstructor(streamUrl);
    source = nextSource;
    // A cauda vem em ordem cronológica. Só confirmar o maior id no replay-end,
    // pois cair entre 2 e 1 exige pedir a cauda inteira de novo.
    let cauda: Map<number, MessagePayload> | undefined;
    let total: number | undefined;

    const isCurrent = () =>
      !disposed && generation === connectionGeneration && source === nextSource;

    nextSource.addEventListener('replay-start', (event) => {
      if (!isCurrent()) return;
      prazo.cancela();
      let sessaoResolvida: string | null = null;
      let revisao = 0;
      try {
        const dado = JSON.parse(event.data);
        if (typeof dado.session_id === 'string') sessaoResolvida = dado.session_id;
        total = dado.total;
        if (Number.isSafeInteger(dado.rewind_id)) revisao = dado.rewind_id;
      } catch { /* Replay sem sessão não prova a chegada ao destino. */ }
      // A API já filtrou pelo cursor antigo. O cache descarta também o lote
      // pendente e pede outra cauda, sem fixar a sessão que o desktop deixou.
      if (sinceId !== undefined && (sessaoResolvida !== state.sessaoResolvida || revisao !== rewindId)) {
        if (options.onSessionReset) return options.onSessionReset();
        coalescer.dispose();
        coalescer = criaCoalescer();
        cursorDaCauda = 0;
        publish({ ...state, messages: [], sessaoResolvida: null, isRunning: false, status: 'connecting' });
        return connect();
      }
      rewindId = revisao;
      coalescer.beginReplay();
      if (options.recentes && ultimoId() === undefined) cauda = new Map();
      // Perguntas zeram: o servidor reenvia logo depois o que segue pendente, e
      // a que morreu num restart da API não volta (o long-poll dela morreu junto).
      publish({ ...state, sessaoResolvida, isLoading: true, status: 'replaying', perguntas: [] });
      armWatchdog();
    });

    nextSource.addEventListener('message', (event) => {
      if (!isCurrent()) return;
      try {
        const payload = JSON.parse(event.data) as MessagePayload;
        const lastId = ultimoId();
        if (
          !Number.isSafeInteger(payload.id) || cauda?.has(payload.id) ||
          (lastId !== undefined && payload.id <= lastId)
        ) {
          // Incrementa sem publicar: um publish por evento descartado geraria
          // re-render por evento. O contador sai no próximo flush natural.
          state = { ...state, descartados: state.descartados + 1 };
          return;
        }
        if (cauda) cauda.set(payload.id, payload);
        else coalescer.push(payload);
        if (state.status === 'live') prazo.agenda();
        armWatchdog();
      } catch {
        // Evento malformado não deve derrubar o transporte nem mover o cursor.
      }
    });

    nextSource.addEventListener('replay-end', (event) => {
      if (!isCurrent()) return;
      if (cauda) {
        try {
          const { last_id } = JSON.parse(event.data);
          if (Number.isSafeInteger(last_id)) cursorDaCauda = last_id;
        } catch { /* Sem cursor do servidor, vale o maior id recebido. */ }
        // Congela a borda antes do live, inclusive se ele intercalar um evento antigo.
        const primeira = cauda.values().next().value;
        borda = primeira && (total ?? cauda.size) >= limit
          ? { id: primeira.id, quantidade: cauda.size } : null;
        for (const payload of cauda.values()) coalescer.push(payload);
        cauda = undefined;
      }
      coalescer.endReplay();
      publish({ ...state, isLoading: false, status: 'live' });
      armWatchdog();
    });

    nextSource.addEventListener('session-reset', () => {
      if (isCurrent()) options.onSessionReset?.();
    });

    nextSource.addEventListener('conversa-trocada', (event) => {
      if (!isCurrent()) return;
      let dado: unknown = null;
      try {
        dado = JSON.parse(event.data);
      } catch {
        // Aviso ilegível ainda é aviso: a conversa mudou, o stream recomeça sem marco.
      }
      options.onConversaTrocada?.(dado);
    });

    nextSource.addEventListener('ask_user', (event) => {
      if (!isCurrent()) return;
      let dado: unknown = null;
      try {
        dado = JSON.parse(event.data);
      } catch { /* Evento ilegível não muda a lista. */ }
      const perguntas = aplicaEventoDePergunta(state.perguntas, dado);
      if (perguntas !== state.perguntas) publish({ ...state, perguntas });
    });

    nextSource.addEventListener('heartbeat', () => {
      if (isCurrent()) armWatchdog();
    });

    nextSource.onerror = () => {
      if (isCurrent()) reconnect();
    };

    armWatchdog();
  }

  connect();

  const paraDeOuvirAVolta = (options.aoVoltarDoFundo ?? ouveAVoltaDaPagina)(() => {
    if (disposed) return;
    if (reconnectTimer !== undefined) {
      cancel(reconnectTimer);
      reconnectTimer = undefined;
    }
    connect();
  });

  return {
    getSnapshot: () => state,
    async completarHistorico(ate) {
      const sessao = state.sessaoResolvida;
      if (!borda || !sessao || ate <= borda.quantidade || disposed) return;
      const inicio = borda;
      borda = null;
      let pagina: MessagePayload[];
      try {
        pagina = await buscaAnteriores(options.slug, sessao, inicio.id, ate - inicio.quantidade, historico.signal);
      } catch {
        // Falha no histórico não interrompe o live. Tenta de novo na revisita.
        if (!disposed && state.sessaoResolvida === sessao) borda = inicio;
        return;
      }
      if (disposed || state.sessaoResolvida !== sessao || !pagina.length) return;
      // Um id acima do cursor inicial chegou ao banco depois do replay.
      // Mesmo com timestamp antigo, é o live que o entrega (ou já entregou).
      const porId = new Map(state.messages.map(m => [m.id, m]));
      for (const m of pagina) {
        if (cursorDaCauda && m.id > cursorDaCauda) continue;
        if (!porId.has(m.id)) porId.set(m.id, m);
      }
      if (porId.size === state.messages.length) return;
      const messages = [...porId.values()].sort((a, b) => hora(a) - hora(b) || a.id - b.id);
      publish({ ...state, messages, isRunning: corridaEmVoo(false, messages) });
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      historico.abort();
      generation += 1;
      closeSource();
      clearWatchdog();
      if (reconnectTimer !== undefined) {
        cancel(reconnectTimer);
        reconnectTimer = undefined;
      }
      coalescer.dispose();
      prazo.cancela();
      paraDeOuvirAVolta();
      listeners.clear();
    },
  };
}
