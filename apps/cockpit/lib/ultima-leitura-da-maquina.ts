/**
 * A última leitura de cada máquina, em memória: a tela da máquina nasce com ela
 * em vez de zerada — só enquanto é recente. O `resumo` é escrito também pelo
 * ciclo compartilhado (`usa-resumo-da-maquina`).
 */
import type { Abertos, Resumo } from './maquinas.ts';

/** Passou disto, o número não se desenha como de agora. */
export const VALE_MS = 60_000;

type Guardado<T> = { valor: T; em: number };

const resumos = new Map<string, Guardado<Resumo>>();
const listas = new Map<string, Guardado<Abertos>>();
const epocas = new Map<string, number>();

function recente<T>(guardado: Guardado<T> | undefined, agora: number): T | undefined {
  return guardado && agora - guardado.em <= VALE_MS ? guardado.valor : undefined;
}

export const ultimoResumo = (id: string, agora = Date.now()): Resumo | undefined => recente(resumos.get(id), agora);
export const ultimosAbertos = (id: string, agora = Date.now()): Abertos | undefined => recente(listas.get(id), agora);

export function guardaResumo(id: string, resumo: Resumo, agora = Date.now()): void {
  resumos.set(id, { valor: resumo, em: agora });
}

/** Marca de uma leitura da lista que começa agora. */
export function marcaDosAbertos(id: string): number {
  return epocas.get(id) ?? 0;
}

/** Leitura que saiu antes de um esquecimento não entra. */
export function guardaAbertos(id: string, abertos: Abertos, marca: number, agora = Date.now()): void {
  if (marca === marcaDosAbertos(id)) listas.set(id, { valor: abertos, em: agora });
}

/** Algo foi fechado, ou a leitura falhou: a lista guardada deixou de valer. */
export function esquecerAbertos(id: string): void {
  listas.delete(id);
  epocas.set(id, marcaDosAbertos(id) + 1);
}
