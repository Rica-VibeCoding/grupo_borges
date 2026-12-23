// Uma falha na pré-carga fica guardada 5 min e apareceria no toque: a tela de
// erro tenta de novo sozinha, espaçado e por agente, até a API voltar. Antes de
// refazer pergunta se ela responde: o refazer relê também o layout raiz, e a
// frota falhando ali derruba o app inteiro, não só esta tela.

export const INTERVALO_DA_TENTATIVA_MS = 10_000;
const PRAZO_DA_CONFERENCIA_MS = 4_000;

/** Última pergunta por agente: a tela de erro remonta a cada refazer que falha. */
const ultimas = new Map<string, number>();

/** A frota (layout raiz) e o agente (a página) respondem? 404 é resposta: vira "não existe". */
export async function apiResponde(slug: string, buscar: typeof fetch = fetch): Promise<boolean> {
  try {
    const pedido: RequestInit = { cache: 'no-store', signal: AbortSignal.timeout(PRAZO_DA_CONFERENCIA_MS) };
    const [frota, agente] = await Promise.all([
      buscar('/api/fleet', pedido),
      buscar(`/api/agents/${encodeURIComponent(slug)}`, pedido),
    ]);
    return frota.ok && (agente.ok || agente.status === 404);
  } catch {
    return false;
  }
}

export function criaTentativas(deps: {
  slug: string;
  responde: () => Promise<boolean>;
  refaz: () => void;
  escondida: () => boolean;
  aoTentar: (tentando: boolean) => void;
}) {
  let relogio: ReturnType<typeof setTimeout> | undefined;
  let emCurso = false;
  let desligada = false;

  function agenda(): void {
    clearTimeout(relogio);
    if (desligada || deps.escondida()) return;
    const ultima = ultimas.get(deps.slug);
    const falta = ultima === undefined ? 0 : Math.max(0, ultima + INTERVALO_DA_TENTATIVA_MS - Date.now());
    relogio = setTimeout(() => void tenta(), falta);
  }

  async function tenta(): Promise<void> {
    if (emCurso || desligada) return;
    clearTimeout(relogio);
    emCurso = true;
    ultimas.set(deps.slug, Date.now());
    deps.aoTentar(true);
    const ok = await deps.responde();
    emCurso = false;
    if (desligada) return;
    deps.aoTentar(false);
    if (ok && !deps.escondida()) deps.refaz();
    agenda();
  }

  return {
    liga: agenda,
    /** O botão: pergunta já. */
    tentaAgora: () => void tenta(),
    /** A aba sumiu (para) ou voltou (retoma). */
    visibilidade: agenda,
    desliga: () => {
      desligada = true;
      clearTimeout(relogio);
    },
  };
}
