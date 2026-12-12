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
        // A próxima rolagem pode tentar de novo. Nunca publicar na geração nova.
        if (!signal.aborted && borda === inicio) publish({ ...snapshot(), historico: { quantidade: inicio.quantidade } });
        return;
      }
      const state = snapshot();
      if (signal.aborted || borda !== inicio || state.sessaoResolvida !== sessao) return;
      const { mensagens, temMais } = pagina;
      borda = temMais && mensagens.length
        ? { ...inicio, id: mensagens[0].id, quantidade: inicio.quantidade + mensagens.length } : null;
      const historico = !borda ? 'inicio' : alvo > borda.quantidade ? 'carregando' : { quantidade: borda.quantidade };

      // Um id acima do cursor inicial chegou ao banco depois do replay.
      // Mesmo com timestamp antigo, é o live que o entrega (ou já entregou).
      const porId = new Map(state.messages.map(m => [m.id, m]));
      for (const m of mensagens) {
        if (inicio.cursor && m.id > inicio.cursor) continue;
        if (!porId.has(m.id)) porId.set(m.id, m);
      }
      if (porId.size === state.messages.length) {
        publish({ ...state, historico });
        continue;
      }
      const messages = [...porId.values()].sort((a, b) => hora(a) - hora(b) || a.id - b.id);
      publish({ ...state, historico, messages, isRunning: corridaEmVoo(false, messages) });
    }
  }

  return {
    inicia(id: number, quantidade: number, cursor: number) {
      borda = { id, quantidade, cursor };
      return { quantidade };
    },
    // Se a voz pedir mais durante a página do chat, só falta buscar a diferença.
    completar(ate: number) {
      if (!borda || ate <= borda.quantidade || !snapshot().sessaoResolvida) return Promise.resolve();
      alvo = Math.max(alvo, ate);
      if (emVoo) return emVoo;
      emVoo = completa().finally(() => {
        emVoo = undefined;
        alvo = 0;
      });
      publish({ ...snapshot(), historico: 'carregando' });
      return emVoo;
    },
    dispose: () => aborta.abort(),
  };
}
