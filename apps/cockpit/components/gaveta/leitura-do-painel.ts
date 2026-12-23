/**
 * O que a gaveta mostra do `/painel`: a leitura própria quando já chegou; antes
 * dela, o painel guardado (`sincronizacao-painel`), que desenha na hora mas não
 * é `fresco` — quem age sobre a sessão espera a leitura de verdade.
 */
import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

export type Carga = 'ocioso' | 'carregando' | 'pronto' | 'indisponivel';

/** `falhou`: a última leitura que terminou deu errado. Com painel na mão, ele
 *  fica parado na tela (as novas tentativas não o tiram) e deixa de ser fresco:
 *  `fresco` quer dizer "a última leitura própria deu certo". */
export function leituraDoPainel(
  slug: string,
  lido: AgentPainelResponse | null,
  guardado: AgentPainelResponse | undefined,
  carga: Carga,
  falhou: boolean,
): { painel: AgentPainelResponse | null; carga: Carga; fresco: boolean; falhou: boolean } {
  const proprio = lido?.slug === slug ? lido : null;
  const painel = proprio ?? guardado ?? null;
  if (painel) return { painel, carga: 'pronto', fresco: proprio !== null && !falhou, falhou };
  return { painel: null, carga: carga === 'pronto' ? 'carregando' : carga, fresco: false, falhou };
}
