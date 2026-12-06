import type { RotuloDaJanela } from './maquinas';

/** Um motor que não é da Anthropic (DeepSeek, Codex), com a cota que a operadora devolve. */
export type ProvedorDeCota = {
  id: string;
  nome: string;
  plano: string;
  /** `cota` em fração 0..1, `reset` em epoch segundos. A semana vem primeiro. */
  janelas: { rotulo: RotuloDaJanela; cota: number; reset: number | null }[];
};

export async function fetchCotasDosProvedores(signal?: AbortSignal): Promise<{ provedores: ProvedorDeCota[] }> {
  const res = await fetch('/api/cotas', { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`cotas: ${res.status}`);
  return res.json();
}
