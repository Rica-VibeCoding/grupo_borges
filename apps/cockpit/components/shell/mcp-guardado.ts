/**
 * A última lista de MCPs de cada agente, em memória: o painel a mostra na
 * abertura e revalida por baixo. Alternar ou recarregar invalida — no começo e
 * no fim —, e leitura que cruzou uma mudança não entra.
 */
import type { McpServer } from '@grupo_borges/cockpit-core/api';

const guardados = new Map<string, McpServer[]>();
const epocas = new Map<string, number>();
const mudando = new Map<string, number>();

export function mcpGuardado(slug: string): McpServer[] | undefined {
  return guardados.get(slug);
}

/** Marca de uma leitura que começa agora. */
export function marcaDoMcp(slug: string): number {
  return epocas.get(slug) ?? 0;
}

/** Guarda se nenhuma mudança cruzou a leitura; diz se ela vale. */
export function guardaMcp(slug: string, servers: McpServer[], marca: number): boolean {
  if (marca !== marcaDoMcp(slug) || mudando.get(slug)) return false;
  guardados.set(slug, servers);
  return true;
}

function invalida(slug: string) {
  guardados.delete(slug);
  epocas.set(slug, marcaDoMcp(slug) + 1);
}

/** Devolve o que chamar quando a mudança terminar. */
export function comecaMudancaDoMcp(slug: string): () => void {
  mudando.set(slug, (mudando.get(slug) ?? 0) + 1);
  invalida(slug);
  return () => {
    mudando.set(slug, (mudando.get(slug) ?? 1) - 1);
    invalida(slug);
  };
}

export type CargaDoMcp = 'carregando' | 'pronto' | 'indisponivel';

/** Leitura que falhou: a lista que já está na tela fica; sem lista, é o erro. */
export function depoisDaFalha(carga: CargaDoMcp): CargaDoMcp {
  return carga === 'pronto' ? carga : 'indisponivel';
}
