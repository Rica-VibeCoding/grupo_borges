/**
 * A troca de motor vista pelo navegador: uma leitura por agente, compartilhada
 * pela gaveta, pelo chip do composer e pela faixa. Quem conduz é o servidor;
 * aqui só se pede (`pedirTroca`) e se lê (`GET …/atual`), a cada segundo
 * enquanto a troca anda. Sem timer de "deve ter subido": o fim é o que o
 * servidor marcar.
 */
import { AgentInputError, fetchTrocaDeMotorAtual, postTrocaDeMotor } from '@grupo_borges/cockpit-core/api';
import type { EscolhaDeMotor, TrocaDeMotor } from '@grupo_borges/cockpit-core/cockpit-types';

import { definirTrocaEmCurso, esquecerPainel } from './sincronizacao-painel.ts';

export const LEITURA_MS = 1_000;
// Parada, a troca ainda é relida de vez em quando: outra aba ou o iPhone podem
// tê-la começado, e esta aba precisa ver o "trocando" sem recarregar.
export const LEITURA_PARADA_MS = 5_000;

export type EstadoDaTroca = { troca: TrocaDeMotor | null; lida: boolean };

const VAZIO: EstadoDaTroca = { troca: null, lida: false };
const estados = new Map<string, EstadoDaTroca>();
const ouvintes = new Map<string, Set<(estado: EstadoDaTroca) => void>>();
const timers = new Map<string, ReturnType<typeof setTimeout>>();
const emVoo = new Set<string>();
// Conta as publicações por agente: leitura que saiu antes do POST não pisa nele.
const geracoes = new Map<string, number>();

export function leiaTroca(slug: string): EstadoDaTroca {
  return estados.get(slug) ?? VAZIO;
}

export function trocaEmCurso(slug: string): boolean {
  return leiaTroca(slug).troca?.estado === 'andando';
}

definirTrocaEmCurso(trocaEmCurso);

function publicar(slug: string, troca: TrocaDeMotor | null) {
  const antes = leiaTroca(slug).troca;
  // Começar ou terminar uma troca muda o motor: o painel guardado deixa de valer.
  const andava = antes?.estado === 'andando';
  const anda = troca?.estado === 'andando';
  if (andava !== anda || (anda && antes?.id !== troca?.id)) esquecerPainel(slug);
  geracoes.set(slug, (geracoes.get(slug) ?? 0) + 1);
  const estado = { troca, lida: true };
  estados.set(slug, estado);
  ouvintes.get(slug)?.forEach((ouvir) => ouvir(estado));
  agendar(slug);
}

function agendar(slug: string) {
  clearTimeout(timers.get(slug));
  timers.delete(slug);
  if (!ouvintes.get(slug)?.size) return;
  const espera = trocaEmCurso(slug) ? LEITURA_MS : LEITURA_PARADA_MS;
  timers.set(slug, setTimeout(() => {
    if (!trocaEmCurso(slug) && typeof document !== 'undefined' && document.hidden) return agendar(slug);
    void releiaTroca(slug);
  }, espera));
}

export async function releiaTroca(slug: string): Promise<void> {
  if (emVoo.has(slug)) return;
  emVoo.add(slug);
  const geracao = geracoes.get(slug) ?? 0;
  try {
    const troca = await fetchTrocaDeMotorAtual(slug);
    if ((geracoes.get(slug) ?? 0) === geracao) publicar(slug, troca);
    else agendar(slug);
  } catch {
    // Leitura que falhou não apaga o que está na tela; tenta no próximo ciclo.
    agendar(slug);
  } finally {
    emVoo.delete(slug);
  }
}

export function assinarTroca(slug: string, ouvir: (estado: EstadoDaTroca) => void): () => void {
  const inscritos = ouvintes.get(slug) ?? new Set();
  inscritos.add(ouvir);
  ouvintes.set(slug, inscritos);
  if (inscritos.size === 1) void releiaTroca(slug);
  return () => {
    inscritos.delete(ouvir);
    if (!inscritos.size) {
      clearTimeout(timers.get(slug));
      timers.delete(slug);
    }
  };
}

export type RespostaDoPedido =
  | { tipo: 'aceita' }
  | { tipo: 'ocupado' }
  | { tipo: 'recusada'; motivo: string };

/** Pede a troca. Turno em voo volta como `ocupado` — a tela pergunta e
 *  reenvia com `force`. Outra troca já andando: a tela passa a mostrar ela. */
export async function pedirTroca(slug: string, escolha: EscolhaDeMotor, force = false): Promise<RespostaDoPedido> {
  try {
    publicar(slug, await postTrocaDeMotor(slug, escolha, force));
    return { tipo: 'aceita' };
  } catch (erro) {
    if (erro instanceof AgentInputError && erro.detail === 'agent_busy_confirm_required') return { tipo: 'ocupado' };
    if (erro instanceof AgentInputError && erro.detail === 'troca_de_motor_em_curso') {
      await releiaTroca(slug);
      return { tipo: 'aceita' };
    }
    if (erro instanceof AgentInputError && erro.detail === 'recarga_mcp_em_curso') {
      return { tipo: 'recusada', motivo: 'Os MCPs estão recarregando. Tente de novo em alguns segundos.' };
    }
    const motivo = erro instanceof AgentInputError && erro.status === 422 && erro.detail && !erro.detail.startsWith('postTrocaDeMotor')
      ? erro.detail
      : 'O pedido não chegou ao servidor. Tente de novo.';
    return { tipo: 'recusada', motivo };
  }
}
