'use client';

// O eco otimista do feed: as bolhas do Rica (texto e anexo) antes de o log
// saber que elas existem. Saiu de `feed-da-conversa.tsx` (02/10) — o hook que
// assina os dois stores e reconcilia as prévias com o stream.

import { useEffect, useMemo, useSyncExternalStore } from 'react';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import {
  assinaPendentes,
  lePrevias,
  aplicaEcos,
  type EcoPendente,
} from '@/lib/eco-pendente.ts';
import {
  assinaAnexosPendentes,
  leAnexosPendentes,
  reconciliaAnexosPendentes,
  type AnexoPendente,
} from '@/lib/anexo-pendente.ts';
import type { criaFeedComEco } from '@/lib/spike/feed-com-eco.ts';

export function usaEcoOtimista(
  agentSlug: string,
  messages: MessagePayload[],
  feed: ReturnType<typeof criaFeedComEco>,
) {
  // O ECO OTIMISTA, agora TAMBÉM aqui. Este ramo passou meses sem ele apoiado
  // numa frase que estava escrita como fato em dois arquivos — *"no Claude Code
  // o eco volta pelo stream em milissegundos"*. Medi em 15/08 no `:3008`, com o
  // agente OCIOSO: o campo esvazia em 0,1 s e a bolha só aparece **18,9 s**
  // depois. São 18,8 segundos de tela muda entre o toque e qualquer sinal de
  // que a mensagem existe — o que o Rica descreve como *"o composer engole a
  // mensagem"*. A régua da NN/g põe o limite de atenção em 10 s
  // (nngroup.com/articles/response-times-3-important-limits): entregávamos
  // quase o dobro disso de nada.
  // Quando vence, a prévia continua identificada até chegar o recibo tardio.
  const assina = useMemo(() => (fn: () => void) => assinaPendentes(agentSlug, fn), [agentSlug]);
  const le = useMemo(() => () => lePrevias(agentSlug), [agentSlug]);
  const pendentes = useSyncExternalStore(assina, le, () => SEM_PENDENCIA);
  // O ANEXO tem store próprio (`anexo-pendente.ts`): ele não segura o alarme
  // do texto, e casa pelo nome do arquivo no servidor, não pelo texto.
  const assinaAnexos = useMemo(() => (fn: () => void) => assinaAnexosPendentes(agentSlug, fn), [agentSlug]);
  const leAnexos = useMemo(() => () => leAnexosPendentes(agentSlug), [agentSlug]);
  const anexosPendentes = useSyncExternalStore(assinaAnexos, leAnexos, () => SEM_ANEXO);

  const { itens, lote } = useMemo(
    () => feed(messages, pendentes, anexosPendentes),
    [feed, messages, pendentes, anexosPendentes],
  );
  useEffect(() => {
    if (lote) aplicaEcos(agentSlug, lote.entregues);
  }, [agentSlug, lote]);
  useEffect(() => {
    if (lote) reconciliaAnexosPendentes(agentSlug, lote.textos);
  }, [agentSlug, lote, anexosPendentes]);

  return itens;
}

const SEM_PENDENCIA: readonly EcoPendente[] = Object.freeze([]);
const SEM_ANEXO: readonly AnexoPendente[] = Object.freeze([]);
