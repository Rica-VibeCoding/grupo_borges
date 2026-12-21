'use client';

/**
 * Os dados do Histórico, em lotes de 20 vindos do servidor com filtro e busca
 * (`loja-do-historico.ts`). Duas entradas na tela: a BASE (Todas, sem busca),
 * que diz qual é a conversa de agora e se o motor guarda conversas, e a VISTA
 * (filtro + busca escolhidos), que é a lista. Quando o filtro é Todas sem
 * busca, as duas são a mesma.
 *
 * O cache é de cliente e vive fora do componente: reabrir o painel mostra a
 * lista de antes e relê o começo por baixo. Não é o `cache` do React (esse é
 * de servidor). A leitura segue a recomendação do react.dev para dado externo
 * mutável: `useSyncExternalStore` com snapshot imutável.
 */
import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react';

import type { Conversa } from '@grupo_borges/cockpit-core/api';

import type { FiltroDeConversa } from './conversas';
import { lojaDoHistorico, type EntradaDoHistorico, type LojaDoHistorico } from './loja-do-historico';
import { atualDaBase, buscaLimpa, chaveDoHistorico, linhasDaVista } from './paginas-do-historico';

const nada = () => undefined;

function usaEntrada(loja: LojaDoHistorico, chave: string): EntradaDoHistorico | undefined {
  const assina = useCallback((ouvinte: () => void) => loja.assina(chave, ouvinte), [loja, chave]);
  const le = useCallback(() => loja.entrada(chave), [loja, chave]);
  return useSyncExternalStore(assina, le, nada);
}

export function usaListaDoHistorico(agentSlug: string, filtro: FiltroDeConversa, busca: string, loja: LojaDoHistorico = lojaDoHistorico) {
  const chaveBase = chaveDoHistorico(agentSlug, 'todas', '');
  const chave = chaveDoHistorico(agentSlug, filtro, busca);
  const base = usaEntrada(loja, chaveBase);
  const vista = usaEntrada(loja, chave);

  // A chave já carrega agente, filtro e busca normalizada: mudar qualquer um
  // é outra entrada, nunca a lista de um agente pintada com o filtro de outro.
  useEffect(() => {
    loja.garante(agentSlug, 'todas', '');
  }, [loja, agentSlug]);
  useEffect(() => {
    loja.garante(agentSlug, filtro, busca);
  }, [loja, agentSlug, filtro, busca]);

  /** A régua do filtro vale de novo na tela; a de agora (vinda à parte em
   *  `conversa_atual`) mora no cartão "Em uso agora", nunca numa linha. */
  const atualId = atualDaBase(base)?.id ?? null;
  const linhas = useMemo(() => (vista ? linhasDaVista(vista.itens, filtro, atualId) : []), [vista, filtro, atualId]);

  // Busca nova ainda sem resposta: as linhas da busca anterior ficam na tela,
  // marcadas como provisórias (o ponto no campo diz que está indo), em vez de
  // piscar o esqueleto a cada pausa na digitação. Só com o MESMO agente e
  // filtro — trocar filtro ou agente nunca mostra a lista do outro.
  const [ultima, setUltima] = useState<{ slug: string; filtro: FiltroDeConversa; linhas: Conversa[] } | null>(null);
  if (vista?.lida && ultima?.linhas !== linhas) setUltima({ slug: agentSlug, filtro, linhas });
  const provisoria = !vista?.lida && !vista?.falha && ultima !== null && ultima.slug === agentSlug && ultima.filtro === filtro;

  const carregaMais = useCallback(() => loja.carregaMais(chave), [loja, chave]);
  const tentaDeNovo = useCallback(() => loja.tentaDeNovo(chave), [loja, chave]);
  const tentaBase = useCallback(() => loja.tentaDeNovo(chaveBase), [loja, chaveBase]);
  /** Algo mudou no servidor (troca): relê o começo sem desmontar a lista. */
  const rele = useCallback(() => loja.invalida(agentSlug), [loja, agentSlug]);
  const muda = useCallback((conversa: Conversa, campos: Partial<Conversa>) => loja.muda(agentSlug, { ...conversa, ...campos }), [loja, agentSlug]);
  const tira = useCallback((id: string) => loja.tira(agentSlug, id), [loja, agentSlug]);

  return { chave, base, vista, linhas: provisoria && ultima ? ultima.linhas : linhas, provisoria, carregaMais, tentaDeNovo, tentaBase, rele, muda, tira, loja };
}

/** Quanto a busca espera a mão parar antes de ir ao servidor. */
export const ESPERA_DA_BUSCA_MS = 300;

type Escolha = { slug: string; filtro: FiltroDeConversa; busca: string };
/** O filtro e a busca de cada agente sobrevivem a fechar e reabrir o painel,
 *  junto com o que foi lido para eles. */
const escolhas = new Map<string, Escolha>();

/** Filtro e busca do painel. `pedida` é a busca que já foi ao servidor: ela
 *  só muda quando a digitação para (ou na hora, quando o campo é limpo). */
export function usaEscolhaDoHistorico(agentSlug: string) {
  const lembrada = escolhas.get(agentSlug) ?? { slug: agentSlug, filtro: 'todas' as const, busca: '' };
  const [guardada, setGuardada] = useState<Escolha>(lembrada);
  const escolha = guardada.slug === agentSlug ? guardada : lembrada;
  const [pedida, setPedida] = useState<{ slug: string; busca: string }>({ slug: agentSlug, busca: escolha.busca });

  const muda = useCallback(
    (campos: Partial<Escolha>) => {
      const nova: Escolha = { filtro: 'todas', busca: '', ...escolhas.get(agentSlug), ...campos, slug: agentSlug };
      escolhas.set(agentSlug, nova);
      setGuardada(nova);
    },
    [agentSlug],
  );

  const { busca } = escolha;
  useEffect(() => {
    const t = setTimeout(() => setPedida({ slug: agentSlug, busca }), buscaLimpa(busca) ? ESPERA_DA_BUSCA_MS : 0);
    return () => clearTimeout(t);
  }, [agentSlug, busca]);

  const buscaPedida = pedida.slug === agentSlug ? pedida.busca : busca;
  return {
    filtro: escolha.filtro,
    busca,
    buscaPedida,
    digitando: buscaLimpa(busca) !== buscaLimpa(buscaPedida),
    escolheFiltro: (filtro: FiltroDeConversa) => muda({ filtro }),
    mudaBusca: (valor: string) => muda({ busca: valor }),
  };
}
