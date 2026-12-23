/**
 * O que a tela de MCPs sabe da recarga, sem React: os textos e o destino da
 * pendência guardada no `sessionStorage`. O valor guardado é `'1'` (falta
 * recarregar) ou o id da recarga que este painel mandou e ainda não viu acabar.
 */
import type { AgentMcpReloadResponse, McpReloadEstado, McpReloadFase } from '@grupo_borges/cockpit-core/api';

export const FALTA_RECARREGAR = '1';

export const recargaAndando = (fase: McpReloadFase) => fase !== 'concluida' && fase !== 'falhou';

export const TEXTO_DA_FASE: Record<McpReloadFase, string> = {
  enviando: 'Enviando…',
  recarregando: 'Recarregando…',
  reconectando: 'Reconectando…',
  concluida: 'Recarregar',
  falhou: 'Recarregar',
};

export const TEXTO_DO_ESTADO: Record<McpReloadEstado, string> = {
  aguardando: 'Aguardando…',
  voltou: 'Voltou',
  falhou: 'Falhou',
  sem_confirmacao: 'Sem confirmação',
};

export type LeituraDaRecarga = {
  /** A recarga interessa a esta tela. */
  mostra: boolean;
  /** O que fica guardado; `null` apaga. */
  pendencia: string | null;
};

/** `seguida` é o id que este painel já estava acompanhando na tela. Só a recarga
 *  que ELE mandou quita a pendência: um toque depois do envio volta a guardar
 *  `'1'`, e esse sobrevive ao fim da recarga. */
export function leRecarga(
  recarga: Pick<AgentMcpReloadResponse, 'id' | 'fase'>,
  pendencia: string | null,
  seguida: string | null,
): LeituraDaRecarga {
  if (recargaAndando(recarga.fase)) return { mostra: true, pendencia };
  if (pendencia !== recarga.id) return { mostra: seguida === recarga.id, pendencia };
  return { mostra: true, pendencia: recarga.fase === 'concluida' ? null : FALTA_RECARREGAR };
}
