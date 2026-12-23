'use client';

/**
 * O Histórico de conversas fora do pacote inicial (só abre por toque). Mora num
 * arquivo de cliente porque `dynamic` em Server Component não divide o pacote.
 * Trocar motor (4 KB) e MCPs (3,5 KB) rendem pouco demais e ficam no pacote.
 *
 * SEM `loading`, de propósito: a troca de visão é uma transição (a URL muda) e,
 * sem fronteira de Suspense própria, o React segura a visão que está na tela até
 * o pedaço chegar — nada pisca nem muda de altura. Com `loading`, o esqueleto
 * apareceria e a troca esperaria mais 300 ms (c70ce8de).
 */
import dynamic from 'next/dynamic';

export const PainelDeConversas = dynamic(() => import('./painel-de-conversas').then((m) => m.PainelDeConversas));

export function preCarregaConversas(): void {
  void import('./painel-de-conversas').catch(() => undefined);
}
