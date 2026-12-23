/**
 * O que a gaveta mostra do `/painel`: a leitura própria quando já chegou; antes
 * dela, o painel guardado (`sincronizacao-painel`), que desenha na hora mas não
 * é `fresco` — quem age sobre a sessão espera a leitura de verdade.
 */
import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

export type Carga = 'ocioso' | 'carregando' | 'pronto' | 'indisponivel';

export function leituraDoPainel(
  slug: string,
  lido: AgentPainelResponse | null,
  guardado: AgentPainelResponse | undefined,
  carga: Carga,
): { painel: AgentPainelResponse | null; carga: Carga; fresco: boolean } {
  if (lido?.slug === slug) return { painel: lido, carga, fresco: true };
  if (guardado) return { painel: guardado, carga: carga === 'indisponivel' ? carga : 'pronto', fresco: false };
  return { painel: null, carga: carga === 'pronto' ? 'carregando' : carga, fresco: false };
}
