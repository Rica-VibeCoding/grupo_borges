import type { CachedCanarioStream, CachedCanarioStreamState } from '../../lib/spike/canario-stream-cache.ts';

// Espaço fixo na lista virtual: mudar o aviso não desloca a primeira mensagem.
export const ALTURA_TOPO = 32;

export function topoDoFeed(
  historico: CachedCanarioStreamState['historico'],
  geracao: number,
  completarHistorico?: CachedCanarioStream['completarHistorico'],
) {
  // Um grupo fechado pode conter a página inteira, sem haver o que rolar.
  const carregar = typeof historico === 'object' && completarHistorico
    ? () => completarHistorico(geracao, historico.quantidade + 200) : undefined;
  return {
    carregar,
    texto: historico === 'inicio' ? 'Início da conversa'
      : historico === 'carregando' ? 'Carregando mensagens anteriores…' : null,
    aoRolar(primeiro: number) {
      if (primeiro < 5) return carregar?.();
    },
  };
}
