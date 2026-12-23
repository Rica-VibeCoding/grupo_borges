// Ligar e Desligar as máquinas da casa (Rica, 05/11 14:59). Quem manda é a
// `cockpit-api` da VPS (`/api/energia`): um Arsenal desligado não se religa
// sozinho. Aqui moram o contrato, os fetchers e o texto que cada estado mostra.
// Sem React: testável em `node --test`. A VPS nunca entra aqui.

import type { MaquinaDaCasa, Trecho } from './linhas-das-maquinas.ts';

export type Andamento = 'ligando' | 'desligando' | null;

export type EnergiaMaquina = {
  id: string;
  nome: string;
  ligado: boolean;
  ligar: { pode: boolean; motivo: string | null };
  em_andamento: Andamento;
  /** `false`: a API ainda não ouviu a máquina, e `ligado` não diz nada. */
  conferido?: boolean;
};

export type Impacto = {
  agentes: string[];
  chromes: number;
  em_uso: boolean | null;
  aviso: string | null;
};

/** Falha que a API explicou (`{mensagem}` ou `{detail}`). */
export class FalhaDaEnergia extends Error {}

function base(): string {
  if (typeof window !== 'undefined') return '';
  return process.env.API_BACKEND_URL ?? 'http://127.0.0.1:8002';
}

async function falha(res: Response): Promise<FalhaDaEnergia> {
  try {
    const corpo = await res.json();
    const texto = corpo?.mensagem ?? corpo?.detail;
    if (typeof texto === 'string') return new FalhaDaEnergia(texto);
  } catch {
    /* corpo sem JSON: cai no código */
  }
  return new FalhaDaEnergia(`erro ${res.status}`);
}

export async function fetchEnergia(): Promise<EnergiaMaquina[]> {
  const res = await fetch(`${base()}/api/energia`, { cache: 'no-store' });
  if (!res.ok) throw await falha(res);
  return res.json();
}

export async function fetchImpacto(id: string): Promise<Impacto> {
  const res = await fetch(`/api/energia/${encodeURIComponent(id)}/impacto`, { cache: 'no-store' });
  if (!res.ok) throw await falha(res);
  return res.json();
}

export async function postDesligar(id: string): Promise<void> {
  const res = await fetch(`/api/energia/${encodeURIComponent(id)}/desligar`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ confirmo: true }),
  });
  if (!res.ok) throw await falha(res);
}

export async function postLigar(id: string): Promise<void> {
  const res = await fetch(`/api/energia/${encodeURIComponent(id)}/ligar`, { method: 'POST' });
  if (!res.ok) throw await falha(res);
}

/** Sem resposta da máquina ainda: a sonda da API fecha em até 3 s. */
const RELE_SEM_CONFERIR = 1_500;

/** 15 s parado; 5 s com uma ação em curso; 1,5 s enquanto houver máquina por conferir. */
export function intervaloDaEnergia(lista: EnergiaMaquina[] | null): number {
  if (lista?.some((m) => m.conferido === false)) return RELE_SEM_CONFERIR;
  return lista?.some((m) => m.em_andamento !== null) ? 5_000 : 15_000;
}

export type Faixa = {
  estado: string;
  ligado: boolean;
  /** O botão da faixa; `null` com uma ação em curso. */
  acao: 'desligar' | 'ligar' | null;
  /** Ligar sem caminho: desabilitado, com o motivo escrito ao lado. */
  motivo: string | null;
};

export function faixaDaEnergia(e: EnergiaMaquina): Faixa {
  if (e.em_andamento === 'desligando') return { estado: 'Desligando…', ligado: true, acao: null, motivo: null };
  if (e.em_andamento === 'ligando') return { estado: 'Ligando…', ligado: false, acao: null, motivo: null };
  if (e.conferido === false) return { estado: 'Conferindo…', ligado: false, acao: null, motivo: null };
  if (e.ligado) return { estado: 'Ligado', ligado: true, acao: 'desligar', motivo: null };
  return { estado: 'Desligado', ligado: false, acao: 'ligar', motivo: e.ligar.pode ? null : e.ligar.motivo ?? 'sem caminho para ligar' };
}

/** O que cai junto, só as contas: "6 agentes" e "1 Chrome" (Rica, 05/11: sucinto, sem os nomes). */
export function textoDoImpacto(impacto: Impacto): string[] {
  const linhas: string[] = [];
  const n = impacto.agentes.length;
  if (n > 0) linhas.push(`${n} ${n === 1 ? 'agente' : 'agentes'}`);
  if (impacto.chromes > 0) linhas.push(`${impacto.chromes} ${impacto.chromes === 1 ? 'Chrome' : 'Chromes'}`);
  return linhas;
}

/** A linha da home para quem só tem energia (PC, note), ou para a remota desligada. */
export function trechosDaEnergia(e: EnergiaMaquina): Trecho[] {
  const texto =
    e.em_andamento === 'desligando'
      ? 'desligando…'
      : e.em_andamento === 'ligando'
        ? 'ligando…'
        : e.conferido === false
          ? 'conferindo…'
          : e.ligado
            ? 'ligado'
            : 'desligado';
  return [{ texto, alerta: false }];
}

export type Aba = MaquinaDaCasa & { energia: boolean };

/**
 * As abas da casa: as remotas com painel, depois as que só têm energia (PC,
 * note), depois a local. Máquina com energia e painel (o Arsenal) é uma aba
 * só; casa pelo id ou pelo nome, sem diferenciar maiúscula.
 */
export function abasDaCasa(casa: MaquinaDaCasa[], energia: EnergiaMaquina[]): Aba[] {
  const chave = (s: string) => s.trim().toLocaleLowerCase('pt-BR');
  const comEnergia = (m: MaquinaDaCasa) =>
    !m.local && energia.some((e) => e.id === m.id || chave(e.nome) === chave(m.nome));
  const remotas = casa.filter((m) => !m.local).map((m) => ({ ...m, energia: comEnergia(m) }));
  const soEnergia = energia
    .filter((e) => !casa.some((m) => m.id === e.id || chave(m.nome) === chave(e.nome)))
    .map((e) => ({ id: e.id, nome: e.nome, local: false, energia: true }));
  const local = casa.filter((m) => m.local).map((m) => ({ ...m, energia: false }));
  return [...remotas, ...soEnergia, ...local];
}

/** Desligada de fato (ou caindo): "não sei" não conta. */
export function semMaquina(e: EnergiaMaquina): boolean {
  return (e.conferido !== false && !e.ligado) || e.em_andamento === 'desligando';
}

/** A entrada de energia de uma aba, pelo id ou pelo nome. */
export function energiaDe(aba: { id: string; nome: string }, energia: EnergiaMaquina[] | null): EnergiaMaquina | null {
  const chave = (s: string) => s.trim().toLocaleLowerCase('pt-BR');
  return energia?.find((e) => e.id === aba.id || chave(e.nome) === chave(aba.nome)) ?? null;
}

// O servidor do Qwen no PC (Rica, 08/12): a tarefa agendada `QwenServidor`,
// que come ~36 GB de RAM e não sobe com o PC. Liga e desliga por aqui, numa
// linha abaixo da faixa do PC; quem fala com o PC é a API (`/api/energia/pc/qwen`).

export type EstadoQwen = {
  estado: 'ligado' | 'ligando' | 'desligado' | 'pc_desligado';
  em_andamento: Andamento;
  /** `false`: o PC ainda não respondeu, e `estado` não diz nada. */
  conferido?: boolean;
};

/** Leitura do Qwen que passa disso vira "sem leitura": a API pendurada não congela a linha. */
export const TETO_DA_LEITURA_DO_QWEN = 8_000;

export async function fetchQwen(): Promise<EstadoQwen> {
  const res = await fetch('/api/energia/pc/qwen', {
    cache: 'no-store',
    signal: AbortSignal.timeout(TETO_DA_LEITURA_DO_QWEN),
  });
  if (!res.ok) throw await falha(res);
  return res.json();
}

export async function postQwen(acao: 'ligar' | 'desligar'): Promise<void> {
  const res = await fetch(`/api/energia/pc/qwen/${acao}`, {
    method: 'POST',
    ...(acao === 'desligar'
      ? { headers: { 'content-type': 'application/json' }, body: JSON.stringify({ confirmo: true }) }
      : {}),
  });
  if (!res.ok) throw await falha(res);
}

/** O Qwen carrega o modelo devagar: com ele subindo ou descendo, relê a cada 5 s. */
export function intervaloDoQwen(q: EstadoQwen | null): number {
  if (q?.conferido === false) return RELE_SEM_CONFERIR;
  return q && (q.em_andamento !== null || q.estado === 'ligando') ? 5_000 : 15_000;
}

/**
 * O erro da linha do Qwen em português: o que a API explicou passa como veio;
 * o resto (rede caída, `Failed to fetch`, teto da leitura) vira frase da casa.
 */
export function textoDaFalhaDoQwen(erro: unknown): string {
  if (erro instanceof FalhaDaEnergia) return erro.message;
  const nome = (erro as { name?: unknown } | null)?.name;
  if (nome === 'TimeoutError' || nome === 'AbortError') return 'a leitura passou de 8 s';
  return 'sem conexão com o servidor do cockpit';
}

/** A linha do Qwen: mesmo vocabulário da faixa (`Faixa`), sem motivo — o PC já está de pé. */
export function faixaDoQwen(q: EstadoQwen): Pick<Faixa, 'estado' | 'acao'> {
  if (q.em_andamento === 'desligando') return { estado: 'Desligando…', acao: null };
  if (q.em_andamento === 'ligando') return { estado: 'Ligando…', acao: null };
  if (q.conferido === false) return { estado: 'Conferindo…', acao: null };
  if (q.estado === 'ligando') return { estado: 'Ligando…', acao: null };
  if (q.estado === 'ligado') return { estado: 'Ligado', acao: 'desligar' };
  // A API não alcança o PC, embora a faixa ainda o leia ligado: diz isso, sem botão.
  if (q.estado === 'pc_desligado') return { estado: 'PC sem resposta', acao: null };
  return { estado: 'Desligado', acao: 'ligar' };
}
