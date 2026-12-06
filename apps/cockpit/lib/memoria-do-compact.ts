// O que o `/compact` guarda no localStorage, por agente: as durações medidas
// (alimentam o ETA), o início da espera em curso e o marco do servidor. A
// leitura é desconfiada de propósito — storage de outra versão ou corrompido
// vira registro vazio, nunca exceção.

export type ArmazenamentoCompact = Pick<Storage, 'getItem' | 'setItem'>;

export type RegistroStorage = { duracoes?: unknown; inicio?: unknown; marco?: unknown; fila?: unknown };

function chaveStorage(agentSlug: string): string {
  return `cockpit:compact:v1:${agentSlug}`;
}

export function gravarRegistro(
  storage: ArmazenamentoCompact | null,
  slug: string,
  registro: { duracoes: number[]; inicio: number | null; marco: number | null; fila?: boolean },
): void {
  if (!storage) return;
  try {
    storage.setItem(chaveStorage(slug), JSON.stringify(registro));
  } catch {
    // Storage cheio/bloqueado não pode derrubar a espera — só a retomada
    // após navegação é perdida.
  }
}

export function lerRegistro(storage: ArmazenamentoCompact | null, slug: string): RegistroStorage {
  if (!storage) return {};
  try {
    const cru = storage.getItem(chaveStorage(slug));
    if (!cru) return {};
    const parsed: unknown = JSON.parse(cru);
    return parsed && typeof parsed === 'object' ? (parsed as RegistroStorage) : {};
  } catch {
    return {};
  }
}

export function duracoesDe(registro: RegistroStorage): number[] {
  if (!Array.isArray(registro.duracoes)) return [];
  return registro.duracoes.filter(
    (d): d is number => typeof d === 'number' && Number.isFinite(d) && d > 0,
  );
}

/** Quanto uma espera ainda NA FILA sobrevive a um refresh: a fila dura o turno, não 6 min. */
export const TETO_FILA_GUARDADA_MS = 2 * 60 * 60_000;

/** A espera guardada que ainda vale retomar, ou `null`. Na fila, o compact
 *  ainda não começou: o prazo de 6 min (`escapeMs`) só conta depois dele. */
export function esperaGuardada(
  registro: RegistroStorage,
  agoraMs: number,
  escapeMs: number,
): { inicio: number; marco: number | null; naFila: boolean } | null {
  const { inicio, marco } = registro;
  if (typeof inicio !== 'number' || !Number.isFinite(inicio)) return null;
  const naFila = registro.fila === true;
  const decorrido = agoraMs - inicio;
  if (decorrido < 0 || decorrido >= (naFila ? TETO_FILA_GUARDADA_MS : escapeMs)) return null;
  return { inicio, marco: typeof marco === 'number' && Number.isFinite(marco) ? marco : null, naFila };
}
