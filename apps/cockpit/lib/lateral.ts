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
 * O GET sem id lê as seis trocas da sessão que o mod gravou, de qualquer porta.
 */
import { useSyncExternalStore } from 'react';
import { enviaAnexo, ErroAnexo } from './anexo.ts';

type Registro = {
  pergunta: string;
  resposta: string;
  foto: boolean;
  origem: 'cockpit' | 'telegram' | 'terminal';
  quando: string;
};

export type Troca = {
  id: string;
  pergunta: string;
  foto?: string | boolean;
  origem?: Registro['origem'];
  quando?: string;
  doHistorico?: boolean;
  /** `null` enquanto o mod pensa. */
  resposta: string | null;
  falhou: boolean;
  enviada: boolean;
};

type EstadoLateral = { aberta: boolean; abertura: number; sid?: string | null; trocas: Troca[] };

const TETO_DE_TROCAS_LOCAIS = 6;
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

type Corpo = { estado?: string; ok?: boolean; texto?: string; detail?: string; quando?: string };

export async function atualizarHistorico(slug: string, signal: AbortSignal): Promise<void> {
  const resposta = await fetch(`/api/agents/${encodeURIComponent(slug)}/lateral`, { cache: 'no-store', signal });
  if (!resposta.ok) return;
  const { sid, historico }: { sid: string | null; historico: Registro[] } = await resposta.json();
  if (signal.aborted) return;
  gravar(slug, (e) => {
    const anteriores = e.sid === undefined || e.sid === sid ? e.trocas : [];
    const porData = new Map(anteriores.map(t => [t.quando, t]));
    const datas = new Set(historico.map(t => t.quando));
    const maisAntiga = historico[0]?.quando;
    const locais = anteriores.filter(t => !t.doHistorico &&
      (!t.quando || (!datas.has(t.quando) && (!maisAntiga || t.quando >= maisAntiga))));
    const gravadas: Troca[] = historico.slice().reverse().map(t => {
      const anterior = porData.get(t.quando);
      return { ...t, id: anterior?.id ?? `${sid}:${t.quando}`, foto: anterior?.foto || t.foto,
        falhou: false, enviada: anterior?.enviada ?? false, doHistorico: true };
    });
    return { ...e, sid, trocas: [...locais, ...gravadas] };
  });
}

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
      if (ok && corpo.quando) {
        // O mod publica a troca antes da resposta. O GET pode ter chegado primeiro.
        gravar(slug, (e) => ({ ...e, trocas: e.trocas.some(t => t.doHistorico && t.quando === corpo.quando)
          ? e.trocas.filter(t => t.id !== id)
          : e.trocas.map(t => t.id === id ? { ...t, quando: corpo.quando, resposta: (corpo.texto ?? '').trim() } : t) }));
        return;
      }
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
      ...e.trocas.filter(t => !t.doHistorico).slice(0, TETO_DE_TROCAS_LOCAIS - 1),
      ...e.trocas.filter(t => t.doHistorico),
    ],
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
