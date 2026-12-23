/**
 * A última leitura de cada máquina, em memória: a tela da máquina nasce com ela
 * em vez de zerada. O `resumo` é escrito também pelo ciclo compartilhado
 * (`usa-resumo-da-maquina`).
 */
import type { Abertos, Resumo } from './maquinas.ts';

const resumos = new Map<string, Resumo>();
const listas = new Map<string, Abertos>();

export const ultimoResumo = (id: string): Resumo | undefined => resumos.get(id);
export const ultimosAbertos = (id: string): Abertos | undefined => listas.get(id);

export function guardaResumo(id: string, resumo: Resumo): void {
  resumos.set(id, resumo);
}

/** `undefined` esquece: a lista guardada deixou de valer. */
export function guardaAbertos(id: string, abertos: Abertos | undefined): void {
  if (abertos) listas.set(id, abertos);
  else listas.delete(id);
}
