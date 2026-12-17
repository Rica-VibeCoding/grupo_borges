'use client';

/**
 * A CONVERSA LATERAL — pergunta ao agente sem parar o turno dele.
 *
 * Quem responde é o mod `pergunta-lateral`, de dentro da sessão viva (o mesmo
 * contexto do `/btw`: vê a conversa até o último envio, sem ferramenta, fora do
 * histórico). A API só leva a pergunta até a caixa dele e devolve a resposta:
 * POST `/api/agents/{slug}/lateral` responde na hora ou com `pensando`, e o
 * GET do mesmo id é consultado até sair dali.
 *
 * As trocas ficam na memória da aba, por agente, como no terminal: fechar o
 * painel não apaga, recarregar a página apaga. Teto de 5, a mais nova em cima.
 */
import { useSyncExternalStore } from 'react';
import { enviaAnexo, ErroAnexo } from './anexo.ts';

export type Troca = {
  id: string;
  pergunta: string;
  foto?: string;
  /** `null` enquanto o mod pensa. */
  resposta: string | null;
  falhou: boolean;
  enviada: boolean;
};

type EstadoLateral = { aberta: boolean; abertura: number; trocas: Troca[] };

const TETO_DE_TROCAS = 5;
const INTERVALO_DA_CONSULTA_MS = 1500;
/** O prazo do servidor (90 s) e folga: até ali uma consulta que caiu se repete. */
const DESISTE_DA_CONSULTA_MS = 100_000;
/** O `max_length` da API. */
export const TETO_DA_PERGUNTA = 2000;
const VAZIO: EstadoLateral = { aberta: false, abertura: 0, trocas: [] };

const estados = new Map<string, EstadoLateral>();
const ouvintes = new Map<string, Set<() => void>>();

export function ler(slug: string): EstadoLateral {
  return estados.get(slug) ?? VAZIO;
}

function gravar(slug: string, muda: (atual: EstadoLateral) => EstadoLateral) {
  estados.set(slug, muda(ler(slug)));
  ouvintes.get(slug)?.forEach((avisa) => avisa());
}

function mudaTroca(slug: string, id: string, muda: Partial<Troca>) {
  gravar(slug, (e) => ({ ...e, trocas: e.trocas.map((t) => (t.id === id ? { ...t, ...muda } : t)) }));
}

/** O que a API recusou, na língua de quem lê. Detalhe desconhecido sai como veio. */
export function motivoDaRecusa(status: number, detalhe: string): string {
  if (detalhe === 'mod_ausente') return 'O agente ainda não tem a conversa lateral: religue ele para ganhar.';
  if (detalhe === 'lateral_em_curso') return 'Já tem uma pergunta lateral em andamento neste agente.';
  return `Sem resposta (${status}${detalhe ? ` ${detalhe}` : ''}).`;
}

type Corpo = { estado?: string; ok?: boolean; texto?: string; detail?: string };

async function consultar(slug: string, id: string, resposta: Response): Promise<void> {
  let atual = resposta;
  for (;;) {
    const corpo: Corpo = await atual.json().catch(() => ({}));
    if (!atual.ok) {
      const detalhe = typeof corpo.detail === 'string' ? corpo.detail : '';
      mudaTroca(slug, id, { resposta: motivoDaRecusa(atual.status, detalhe), falhou: true });
      return;
    }
    if (corpo.estado !== 'pensando') {
      const ok = corpo.estado === 'respondida' && corpo.ok !== false;
      mudaTroca(slug, id, { resposta: (corpo.texto ?? '').trim() || 'Resposta vazia.', falhou: !ok });
      return;
    }
    atual = await consultaDeNovo(slug, id);
  }
}

/** Uma consulta que caiu (iPhone em segundo plano, Tailscale piscando) não
 *  condena a pergunta: o servidor segue com ela até o prazo dele. */
async function consultaDeNovo(slug: string, id: string): Promise<Response> {
  const desiste = Date.now() + DESISTE_DA_CONSULTA_MS;
  for (;;) {
    await new Promise((pronto) => setTimeout(pronto, INTERVALO_DA_CONSULTA_MS));
    try {
      return await fetch(`/api/agents/${encodeURIComponent(slug)}/lateral/${encodeURIComponent(id)}`);
    } catch (erro) {
      if (Date.now() > desiste) throw erro;
    }
  }
}

export async function perguntar(slug: string, texto: string, foto?: File): Promise<void> {
  const pergunta = texto.trim();
  if (!pergunta) return;
  // Fora de https (Tailscale por IP) o navegador não expõe `randomUUID`.
  const id =
    globalThis.crypto?.randomUUID?.() ??
    'xxxxxxxx-xxxx-4xxx-8xxx-xxxxxxxxxxxx'.replace(/x/g, () => Math.floor(Math.random() * 16).toString(16));
  const grande = pergunta.length > TETO_DA_PERGUNTA;
  gravar(slug, (e) => ({
    ...e,
    trocas: [
      grande
        ? { id, pergunta: `${pergunta.slice(0, 120)}…`, resposta: `Grande demais: o limite é ${TETO_DA_PERGUNTA} caracteres. O texto continua na caixa.`, falhou: true, enviada: false }
        : { id, pergunta, foto: foto?.name, resposta: null, falhou: false, enviada: false },
      ...e.trocas,
    ].slice(0, TETO_DE_TROCAS),
  }));
  if (grande) return;
  try {
    const imagem = foto ? (await enviaAnexo(slug, foto, '', { lateral: true })).path : undefined;
    const resposta = await fetch(`/api/agents/${encodeURIComponent(slug)}/lateral`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id, pergunta, imagem }),
    });
    await consultar(slug, id, resposta);
  } catch (erro) {
    mudaTroca(slug, id, { resposta: erro instanceof ErroAnexo ? erro.message : 'Sem conexão com o cockpit.', falhou: true });
  }
}

const PREFIXO_PRA_PRINCIPAL = 'Da conversa lateral:';

/** O texto que vai pro principal: pergunta e resposta, como o mod do terminal manda. */
export function textoPraPrincipal(troca: Troca): string {
  return `${PREFIXO_PRA_PRINCIPAL}\n\nPergunta: ${troca.pergunta}\n\nResposta: ${troca.resposta}\n\nSiga a partir daqui.`;
}

/** A fala que chegou da lateral (cockpit ou `/lado` do terminal): o feed pinta no azul dela (Rica, 06/12). */
export function veioDaLateral(texto: string): boolean {
  return texto.trimStart().startsWith(PREFIXO_PRA_PRINCIPAL);
}

export function marcarEnviada(slug: string, id: string) {
  mudaTroca(slug, id, { enviada: true });
}

export function alternar(slug: string, aberta?: boolean) {
  gravar(slug, (e) => {
    const proxima = aberta ?? !e.aberta;
    return { ...e, aberta: proxima, abertura: proxima && !e.aberta ? e.abertura + 1 : e.abertura };
  });
}

export function alternarAoToque(slug: string, aoAbrir?: () => void) {
  alternar(slug);
  if (ler(slug).aberta) aoAbrir?.();
}

export function prepararConclusaoPraPrincipal(slug: string, id: string) {
  const { abertura } = ler(slug);
  return (aceito: boolean) => {
    if (!aceito) return;
    marcarEnviada(slug, id);
    const atual = ler(slug);
    if (atual.aberta && atual.abertura === abertura) alternar(slug, false);
  };
}

export function usaLateral(slug: string): EstadoLateral {
  return useSyncExternalStore(
    (avisa) => {
      const lista = ouvintes.get(slug) ?? new Set();
      lista.add(avisa);
      ouvintes.set(slug, lista);
      return () => lista.delete(avisa);
    },
    () => ler(slug),
    () => VAZIO,
  );
}
