// A URL do stream de mensagens e a volta da página do fundo. Saíram de
// `canario-stream-controller.ts` (12/12) pelo teto de 300 linhas.

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';

/** Teto por RESULTADO DE FERRAMENTA, em caracteres (09/08). Não corta nada que
 *  a tela mostre: todo renderer para em `LINHAS_DE_PRIMEIRA = 120`. O porquê
 *  medido está em `_corta_resultados_grandes`, no `apps/api/routers/agents.py`;
 *  quem não passa o parâmetro — o v1 — recebe tudo, como sempre. */
const TETO_RESULTADO_CHARS = 32_000;

function parametros(sessionId: string | null | undefined, limit: number) {
  const params = new URLSearchParams({
    limit: String(limit),
    maxResultChars: String(TETO_RESULTADO_CHARS),
    // Sem `signature` do thinking nem `message.usage`: ~20% do replay que
    // nenhuma tela lê (28/09). O porquê está em `services/feed_enxuto.py`.
    enxuto: '1',
  });
  if (sessionId) params.set('sessionId', sessionId);
  return params;
}

export async function buscaAnteriores(
  slug: string, sessao: string, antes: number, limite: number, signal: AbortSignal,
) {
  const params = parametros(sessao, limite);
  params.set('before_id', String(antes));
  const url = `/api/agents/${encodeURIComponent(slug)}/messages?${params}`;
  const resposta = await fetch(url, { signal, cache: 'no-store' });
  if (!resposta.ok) throw new Error(String(resposta.status));
  const pagina: { messages: MessagePayload[]; has_more: boolean } = await resposta.json();
  return { mensagens: pagina.messages.filter(m => m.session_id === sessao), temMais: pagina.has_more };
}

export function buildStreamUrl(
  slug: string,
  sessionId: string | null | undefined,
  limit: number,
  sinceId: number | undefined,
  recentes: boolean,
): string {
  const params = parametros(sessionId, limit);
  if (sinceId !== undefined) params.set('since_id', String(sinceId));
  // Só na PRIMEIRA conexão. Em reconexão existe cursor, e aí o que se quer é
  // tudo o que passou desde ele, em ordem — pedir "a cauda" abriria um buraco.
  if (recentes && sinceId === undefined) params.set('recentes', '1');
  return `/api/agents/${encodeURIComponent(slug)}/messages/stream?${params}`;
}

/** O iPhone congela a página fora do app e a conexão morre sem `error`; sem isto a volta
 *  esperava o vigia (até 35 s). Reabrir no `pageshow` e na volta da aba é o que o MDN manda. */
export function ouveAVoltaDaPagina(retoma: () => void): () => void {
  if (typeof document === 'undefined') return () => {};
  const aoMudarVisibilidade = () => {
    if (document.visibilityState === 'visible') retoma();
  };
  const aoMostrar = (evento: PageTransitionEvent) => {
    if (evento.persisted) retoma();
  };
  document.addEventListener('visibilitychange', aoMudarVisibilidade);
  window.addEventListener('pageshow', aoMostrar);
  return () => {
    document.removeEventListener('visibilitychange', aoMudarVisibilidade);
    window.removeEventListener('pageshow', aoMostrar);
  };
}
