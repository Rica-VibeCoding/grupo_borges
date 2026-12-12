import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { corridaEmVoo } from './corrida-em-voo.ts';
import type { CanarioStreamState } from './tipos-do-stream.ts';
import { buscaAnteriores } from './url-e-volta-do-stream.ts';

export const hora = (m: MessagePayload) => Date.parse(m.timestamp) || m.created_at * 1000;

export function criaHistorico(
  slug: string,
  snapshot: () => CanarioStreamState,
  publish: (state: CanarioStreamState) => void,
) {
  const aborta = new AbortController();
  const { signal } = aborta;
  let borda: { id: number; quantidade: number; cursor: number } | null = null;
  let emVoo: Promise<void> | undefined;
  let alvo = 0;

  async function completa() {
    const sessao = snapshot().sessaoResolvida;
    while (sessao && borda && alvo > borda.quantidade && !signal.aborted) {
      const inicio = borda;
      const limite = alvo - inicio.quantidade;
      let pagina;
      try {
        pagina = await buscaAnteriores(slug, sessao, inicio.id, limite, signal);
      } catch {
        // Falha no histórico não interrompe o live. Tenta de novo na revisita.
        return;
      }
      const state = snapshot();
      if (signal.aborted || borda !== inicio || state.sessaoResolvida !== sessao) return;
      const { mensagens, temMais } = pagina;
      borda = temMais && mensagens.length
        ? { ...inicio, id: mensagens[0].id, quantidade: inicio.quantidade + mensagens.length } : null;

      // Um id acima do cursor inicial chegou ao banco depois do replay.
      // Mesmo com timestamp antigo, é o live que o entrega (ou já entregou).
      const porId = new Map(state.messages.map(m => [m.id, m]));
      for (const m of mensagens) {
        if (inicio.cursor && m.id > inicio.cursor) continue;
        if (!porId.has(m.id)) porId.set(m.id, m);
      }
      if (porId.size === state.messages.length) continue;
      const messages = [...porId.values()].sort((a, b) => hora(a) - hora(b) || a.id - b.id);
      publish({ ...state, messages, isRunning: corridaEmVoo(false, messages) });
    }
  }

  return {
    inicia(id: number, quantidade: number, cursor: number) {
      borda = { id, quantidade, cursor };
    },
    // Se a voz pedir mais durante a página do chat, só falta buscar a diferença.
    completar(ate: number) {
      if (!borda || ate <= borda.quantidade) return Promise.resolve();
      alvo = Math.max(alvo, ate);
      emVoo ??= completa().finally(() => {
        emVoo = undefined;
        alvo = 0;
      });
      return emVoo;
    },
    dispose: () => aborta.abort(),
  };
}
