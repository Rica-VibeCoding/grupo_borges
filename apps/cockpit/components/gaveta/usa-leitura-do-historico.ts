'use client';

/**
 * As mensagens de uma conversa na leitura, em lotes de 20 (`loja-da-leitura.ts`).
 * Abrir lê as mais novas; reabrir mostra o que já estava lido e só relê se a
 * conversa mudou. A versão é lida na abertura: a lista relida por baixo
 * enquanto a leitura está aberta não troca as mensagens debaixo da mão.
 */
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore } from 'react';

import type { Conversa } from '@grupo_borges/cockpit-core/api';

import { chaveDaLeitura, lojaDaLeitura, type LojaDaLeitura } from './loja-da-leitura';

const nada = () => undefined;

export function usaLeituraDoHistorico(agentSlug: string, conversa: Pick<Conversa, 'id' | 'atualizada_em'>, loja: LojaDaLeitura = lojaDaLeitura) {
  const chave = chaveDaLeitura(agentSlug, conversa.id);
  const assina = useCallback((ouvinte: () => void) => loja.assina(chave, ouvinte), [loja, chave]);
  const le = useCallback(() => loja.entrada(chave), [loja, chave]);
  const entrada = useSyncExternalStore(assina, le, nada);

  const versao = useRef(conversa.atualizada_em);
  useLayoutEffect(() => {
    versao.current = conversa.atualizada_em;
  });
  useEffect(() => {
    loja.garante(agentSlug, conversa.id, versao.current);
  }, [loja, agentSlug, conversa.id]);

  const anteriores = useCallback(() => loja.carregaAnteriores(chave), [loja, chave]);
  const tentaDeNovo = useCallback(() => loja.tentaDeNovo(chave), [loja, chave]);
  const acoes = useMemo(() => ({ anteriores, tentaDeNovo, continua: () => loja.continuaProcura(chave) }), [anteriores, tentaDeNovo, loja, chave]);
  return { entrada, acoes, tentaDeNovo };
}
