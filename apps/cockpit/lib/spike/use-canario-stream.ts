'use client';

import { useEffect, useMemo, useSyncExternalStore } from 'react';

import {
  canarioStreamCache,
  INITIAL_CACHED_CANARIO_STREAM_STATE,
} from './canario-stream-cache.ts';
import type {
  EventSourceConstructor,
} from './canario-stream-controller.ts';

export {
  createCanarioStream,
  type CanarioStreamState,
  type CanarioStreamStatus,
  type EventSourceConstructor,
  type EventSourceLike,
} from './canario-stream-controller.ts';

export type UseCanarioStreamOptions = {
  slug: string;
  ativo?: boolean;
  sessionId?: string | null;
  limit?: number;
  completarAte?: number;
  /** Faz o limite morder na cauda do histórico; ver o controller. */
  recentes?: boolean;
  eventSourceConstructor?: EventSourceConstructor;
};

const SERVER_STORE = {
  getSnapshot: () => INITIAL_CACHED_CANARIO_STREAM_STATE,
  subscribe: () => () => {},
};

export function useCanarioStream({
  slug,
  ativo = true,
  sessionId,
  limit = 500,
  completarAte,
  recentes = false,
  eventSourceConstructor,
}: UseCanarioStreamOptions) {
  const EventSourceImpl = eventSourceConstructor ??
    (globalThis.EventSource as unknown as EventSourceConstructor | undefined);

  const store = useMemo(() => {
    if (!ativo || !EventSourceImpl) return SERVER_STORE;
    return canarioStreamCache.get({
      slug,
      sessionId,
      limit,
      recentes,
      eventSourceConstructor: EventSourceImpl,
    });
  }, [ativo, EventSourceImpl, limit, recentes, sessionId, slug]);

  const snapshot = useSyncExternalStore(
    store.subscribe,
    store.getSnapshot,
    () => INITIAL_CACHED_CANARIO_STREAM_STATE,
  );
  const { geracao, status } = snapshot;
  useEffect(() => {
    if (!completarAte || status !== 'live' || !('completarHistorico' in store)) return;
    // Até um replay pré-aquecido espera o primeiro desenho do feed montado.
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(() => void store.completarHistorico(geracao, completarAte));
    });
    return () => cancelAnimationFrame(frame);
  }, [store, geracao, status, completarAte]);
  return useMemo(() => ({
    ...snapshot,
    completarHistorico: 'completarHistorico' in store ? store.completarHistorico : undefined,
  }), [snapshot, store]);
}
