// PERGUNTAS DO AGENTE (MCP `ask_user`). O servidor segura o agente num
// long-poll de até 25 min esperando a resposta, e emite no stream de mensagens
// o evento `ask_user` — `pending` com as perguntas, depois `answered` ou
// `timeout`. O cockpit v2 nascia sem ouvir esse evento: a pergunta aparecia no
// feed como execução e não havia onde responder (só o v1 tinha o cartão).
//
// Peça pura: reduz a sequência de eventos à lista do que ainda espera o Rica.

export type OpcaoDaPergunta = { label: string; description: string };

export type Pergunta = {
  question: string;
  header: string;
  options: OpcaoDaPergunta[];
  multiSelect: boolean;
};

export type PerguntaPendente = {
  requestId: string;
  perguntas: Pergunta[];
  criadaEmMs: number | null;
};

function lePergunta(bruta: unknown): Pergunta | null {
  if (typeof bruta !== 'object' || bruta === null) return null;
  const q = bruta as Record<string, unknown>;
  if (typeof q.question !== 'string') return null;
  const options = Array.isArray(q.options)
    ? q.options.flatMap((o) => {
        if (typeof o !== 'object' || o === null) return [];
        const { label, description } = o as Record<string, unknown>;
        if (typeof label !== 'string') return [];
        return [{ label, description: typeof description === 'string' ? description : '' }];
      })
    : [];
  return {
    question: q.question,
    header: typeof q.header === 'string' ? q.header : '',
    options,
    multiSelect: q.multiSelect === true,
  };
}

/** Aplica um evento `ask_user` à lista. Evento ilegível devolve a MESMA lista
 *  (referência), para não publicar estado à toa. */
export function aplicaEventoDePergunta(
  lista: readonly PerguntaPendente[],
  evento: unknown,
): readonly PerguntaPendente[] {
  if (typeof evento !== 'object' || evento === null) return lista;
  const e = evento as Record<string, unknown>;
  const requestId = e.request_id;
  if (typeof requestId !== 'string' || requestId === '') return lista;
  const semEla = lista.filter((p) => p.requestId !== requestId);

  if (e.kind === 'pending') {
    const perguntas = Array.isArray(e.questions)
      ? e.questions.map(lePergunta).filter((q): q is Pergunta => q !== null)
      : [];
    if (perguntas.length === 0) return lista;
    const criadaEmMs = typeof e.created_at_ms === 'number' ? e.created_at_ms : null;
    return [...semEla, { requestId, perguntas, criadaEmMs }];
  }
  if (e.kind === 'answered' || e.kind === 'timeout') {
    return semEla.length === lista.length ? lista : semEla;
  }
  return lista;
}

/** Resposta de uma pergunta: o rótulo escolhido, os marcados juntos por
 *  vírgula, ou o texto livre — o mesmo formato que o v1 mandava. */
export function montaResposta(marcados: readonly string[], textoLivre: string): string {
  const livre = textoLivre.trim();
  return [...marcados, ...(livre ? [livre] : [])].join(', ');
}

/** 404 = outra tela já respondeu ou o prazo venceu: a pergunta não existe mais. */
export type DesfechoDaResposta = 'ok' | 'ja-respondida' | 'falhou';

export async function respondePergunta(
  requestId: string,
  respostas: string[],
  fetchImpl: typeof fetch = fetch,
): Promise<DesfechoDaResposta> {
  try {
    const res = await fetchImpl(`/api/ask_user/answer/${encodeURIComponent(requestId)}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answers: respostas }),
    });
    if (res.ok) return 'ok';
    return res.status === 404 ? 'ja-respondida' : 'falhou';
  } catch {
    return 'falhou';
  }
}
