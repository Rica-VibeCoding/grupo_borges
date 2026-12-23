/**
 * O que Trocar motor mostra enquanto o painel ainda pode ser o guardado.
 */
import type { EscolhaDeMotor } from '@grupo_borges/cockpit-core/cockpit-types';

import { escolhaInicial } from '../shell/regua-da-troca.ts';

/** O que o dono tocou fica; sem toque, a escolha se refaz a cada leitura — e
 *  aparece quando o catálogo chega. */
export function escolhaNaTela(
  tocada: EscolhaDeMotor | null,
  ...leitura: Parameters<typeof escolhaInicial>
): EscolhaDeMotor | null {
  return tocada ?? escolhaInicial(...leitura);
}

/** Sem leitura fresca, ninguém afirma que o agente está fora do ar. */
export function noArNaTela({ fresco, dePe }: { fresco: boolean; dePe: boolean }): boolean {
  return fresco ? dePe : true;
}
