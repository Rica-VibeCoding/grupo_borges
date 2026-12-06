/**
 * A régua da troca de motor — pura, testada. Quem conduz a troca é o servidor
 * (`POST /troca-de-motor`); a tela só escolhe e lê os passos que ele marca.
 * Aqui mora o que a gaveta decide sem rede: qual dos quatro momentos mostrar
 * (Escolher, Acompanhar, Pronto, Falhou), o rótulo de cada passo, quanto cada
 * um levou e a frase da falha.
 */
import type {
  EscolhaDeMotor,
  ModeloDoCatalogo,
  MotorFamilia,
  NomeDoPassoDaTroca,
  PassoDaTroca,
  TrocaDeMotor,
} from '@grupo_borges/cockpit-core/cockpit-types';

export const FAMILIAS: readonly { id: MotorFamilia; nome: string }[] = [
  { id: 'anthropic', nome: 'Anthropic' },
  { id: 'codex-proxy', nome: 'Codex' },
  { id: 'opencode', nome: 'OpenCode' },
];

export function nomeDaFamilia(familia: string | null | undefined): string {
  return FAMILIAS.find((f) => f.id === familia)?.nome ?? familia ?? '—';
}

/** Curto, para o segmentado de 390 px. A escala é a do resto do cockpit. */
const ESFORCO_CURTO: Record<string, string> = {
  low: 'Baixo',
  medium: 'Médio',
  high: 'Alto',
  xhigh: 'Extra',
  max: 'Máx',
  ultra: 'Ultra',
};

const ESFORCO_POR_EXTENSO: Record<string, string> = {
  low: 'baixo',
  medium: 'médio',
  high: 'alto',
  xhigh: 'extra alto',
  max: 'máximo',
  ultra: 'ultra',
};

export function esforcoCurto(esforco: string): string {
  return ESFORCO_CURTO[esforco] ?? esforco;
}

export function esforcoPorExtenso(esforco: string | null | undefined): string | null {
  if (!esforco) return null;
  return ESFORCO_POR_EXTENSO[esforco] ?? esforco;
}

const sem1m = (m: string) => m.trim().toLowerCase().replace(/\[1m\]$/, '');

/** O modelo do catálogo que corresponde a um id cru (alias, `[1m]` ou resolvido). */
export function achaNoCatalogo(
  catalogo: readonly ModeloDoCatalogo[] | undefined,
  modelo: string | null | undefined,
): ModeloDoCatalogo | null {
  if (!catalogo || !modelo) return null;
  const alvo = sem1m(modelo);
  return catalogo.find((m) => sem1m(m.modelo) === alvo || m.modelo_resolvido === alvo) ?? null;
}

/** Esforço que sobrevive à troca de modelo: o mesmo se o novo aceita, senão
 *  médio (o padrão da casa, também para agente desligado, sem esforço lido),
 *  senão alto, senão o primeiro que ele aceita. */
export function esforcoQueCabe(modelo: ModeloDoCatalogo, desejado: string | null | undefined): string {
  const ok = modelo.esforcos_aplicaveis;
  if (desejado && ok.includes(desejado)) return desejado;
  if (ok.includes('medium')) return 'medium';
  if (ok.includes('high')) return 'high';
  return ok[0] ?? 'high';
}

/** Sem um modelo conhecido: o recomendado, senão o primeiro. */
export function modeloDeEntrada(catalogo: readonly ModeloDoCatalogo[]): ModeloDoCatalogo | null {
  return catalogo.find((m) => m.recomendado) ?? catalogo[0] ?? null;
}

export function modeloAoVoltar(
  catalogo: readonly ModeloDoCatalogo[],
  atual: string | null | undefined,
  ultimo?: string,
): ModeloDoCatalogo | null {
  return achaNoCatalogo(catalogo, atual) ?? achaNoCatalogo(catalogo, ultimo) ?? modeloDeEntrada(catalogo);
}

/** A escolha com que a gaveta abre: o motor de agora, quando o catálogo o conhece. */
export function escolhaInicial(
  catalogos: Partial<Record<MotorFamilia, ModeloDoCatalogo[]>> | undefined,
  agora: { familia: MotorFamilia; modelo: string | null; esforco: string | null },
  ultimoPorFamilia?: Partial<Record<MotorFamilia, string>>,
): EscolhaDeMotor | null {
  const catalogo = catalogos?.[agora.familia] ?? [];
  const modelo = modeloAoVoltar(catalogo, agora.modelo, ultimoPorFamilia?.[agora.familia]);
  if (!modelo) return null;
  return { familia: agora.familia, modelo: modelo.modelo, esforco: esforcoQueCabe(modelo, agora.esforco) };
}

export function mesmaEscolha(
  a: EscolhaDeMotor,
  b: { familia: MotorFamilia; modelo: string | null; esforco: string | null },
  catalogo: readonly ModeloDoCatalogo[] | undefined,
): boolean {
  if (a.familia !== b.familia || a.esforco !== b.esforco) return false;
  const atual = achaNoCatalogo(catalogo, b.modelo);
  return atual !== null && atual.modelo === a.modelo;
}

// ----- Os quatro momentos ----------------------------------------------------

export type Momento = 'escolher' | 'acompanhar' | 'pronto' | 'falhou';

/** Troca encerrada continua na tela por este tempo; depois a gaveta volta a
 *  abrir em Escolher. */
export const RESULTADO_VALE_MS = 10 * 60_000;

export function momentoDaTela(
  troca: TrocaDeMotor | null,
  agora: number,
  dispensada: string | null,
): Momento {
  if (!troca) return 'escolher';
  if (troca.estado === 'andando') return 'acompanhar';
  if (troca.id === dispensada) return 'escolher';
  if (troca.encerrada_em !== null && agora - troca.encerrada_em > RESULTADO_VALE_MS) return 'escolher';
  return troca.estado === 'ok' ? 'pronto' : 'falhou';
}

// ----- Os passos ------------------------------------------------------------

/** Usa o tipo do servidor assim que disponível. Até lá, lê os detalhes dos
 *  passos e a previsão da tela. */
export function ehAQuente(troca: TrocaDeMotor, previsao = false): boolean {
  if (troca.tipo != null) return troca.tipo === 'quente';
  const desligado = troca.passos.find((p) => p.nome === 'desligado');
  const subindo = troca.passos.find((p) => p.nome === 'subindo');
  if (desligado?.estado === 'ok') return desligado.detalhe.includes('mantida');
  if (subindo && subindo.estado !== 'pendente') return subindo.detalhe.includes('sessão aberta') || previsao;
  return previsao;
}

type Rotulos = Record<PassoDaTroca['estado'], string>;

function rotulosDe(nome: NomeDoPassoDaTroca, agente: string, quente: boolean): Rotulos {
  switch (nome) {
    case 'conferida':
      return { pendente: 'Conferir a escolha', andando: 'Conferindo a escolha', ok: 'Escolha conferida', falhou: 'Escolha recusada' };
    case 'turno_livre':
      return { pendente: 'Turno livre', andando: 'Olhando o turno', ok: 'Turno livre', falhou: 'Turno em andamento' };
    case 'gravada':
      return { pendente: 'Gravar o motor', andando: 'Gravando o motor', ok: 'Motor gravado', falhou: 'Motor não gravado' };
    case 'desligado':
      return quente
        ? { pendente: 'Manter a sessão', andando: 'Mantendo a sessão', ok: 'Sessão mantida', falhou: 'Sessão não mantida' }
        : { pendente: `Desligar ${agente}`, andando: `Desligando ${agente}`, ok: `${agente} desligado`, falhou: `${agente} não desligou` };
    case 'subindo':
      return quente
        ? { pendente: 'Aplicar na sessão', andando: 'Aplicando na sessão', ok: 'Aplicado na sessão', falhou: 'Não aplicou' }
        : { pendente: 'Subir', andando: 'Subindo', ok: 'Subiu', falhou: 'Não subiu' };
    case 'confirmada':
      return { pendente: 'Confirmar o modelo', andando: 'Confirmando o modelo', ok: 'Modelo confirmado', falhou: 'Modelo não confirmado' };
  }
}

export type LinhaDoPasso = {
  nome: NomeDoPassoDaTroca;
  estado: PassoDaTroca['estado'];
  rotulo: string;
  /** O detalhe do servidor, quando ele ajuda a ler o passo. */
  detalhe: string | null;
  /** "0,2 s", "14 s", "1 min 5 s"; `null` em passo pendente. */
  tempo: string | null;
};

export function formataDuracao(ms: number): string {
  const s = Math.max(0, ms) / 1000;
  if (s < 10) return `${s.toFixed(1).replace('.', ',')} s`;
  if (s < 60) return `${Math.round(s)} s`;
  const min = Math.floor(s / 60);
  const resto = Math.round(s - min * 60);
  return resto ? `${min} min ${resto} s` : `${min} min`;
}

/** O detalhe aparece no passo em voo, no que falhou, no modelo confirmado e
 *  quando o boot caiu no plano B — o resto é ruído. */
function mostraDetalhe(p: PassoDaTroca): boolean {
  if (!p.detalhe) return false;
  if (p.estado === 'andando' || p.estado === 'falhou') return true;
  return p.estado === 'ok' && (p.nome === 'confirmada' || p.detalhe.startsWith('Fallback'));
}

export function linhasDosPassos(
  troca: TrocaDeMotor,
  agente: string,
  agora: number,
  previsaoQuente = false,
): LinhaDoPasso[] {
  const quente = ehAQuente(troca, previsaoQuente);
  let anterior = troca.criada_em;
  return troca.passos.map((p) => {
    const desde = anterior;
    if (p.estado !== 'pendente') anterior = Math.max(anterior, p.timestamp);
    const tempo =
      p.estado === 'pendente' ? null
      : p.estado === 'andando' ? formataDuracao(agora - desde)
      : p.nome === 'conferida' ? formataDuracao(p.timestamp - troca.criada_em)
      : formataDuracao(p.timestamp - desde);
    return {
      nome: p.nome,
      estado: p.estado,
      rotulo: rotulosDe(p.nome, agente, quente)[p.estado],
      detalhe: mostraDetalhe(p) ? p.detalhe : null,
      tempo,
    };
  });
}

/** Quanto da barra de progresso já encheu (0–1). */
export function progresso(troca: TrocaDeMotor): number {
  if (!troca.passos.length) return 0;
  return troca.passos.filter((p) => p.estado === 'ok').length / troca.passos.length;
}

// ----- Fim: pronto e falhou ---------------------------------------------------

export function horaCurta(ms: number): string {
  return new Date(ms).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', timeZone: 'America/Sao_Paulo' });
}

export function resumoDoPronto(troca: TrocaDeMotor, nomeDoModelo: string, agente: string) {
  const fim = troca.encerrada_em ?? troca.criada_em;
  const esforco = esforcoPorExtenso(troca.escolha.esforco);
  return {
    titulo: `${agente} está no ${nomeDoModelo}`,
    texto: `Esforço ${esforco} · confirmado às ${horaCurta(fim)} em ${formataDuracao(fim - troca.criada_em)}`,
  };
}

export type AcaoDaFalha = 'tentar' | 'ligar';

/** O que a falha diz e o que oferece. `noAr` é o agente de pé AGORA (painel). */
export function resumoDaFalha(
  troca: TrocaDeMotor,
  agente: string,
  noAr: boolean,
  rotulaModelo: (id: string) => string,
): { titulo: string; texto: string; acao: AcaoDaFalha } {
  if (!noAr) {
    return {
      titulo: `${agente} está fora do ar`,
      texto: 'A conversa ficou guardada. Ligar retoma de onde parou.',
      acao: 'ligar',
    };
  }
  const falho = troca.passos.find((p) => p.estado === 'falhou');
  if (falho?.nome === 'confirmada' && troca.modelo_confirmado) {
    return {
      titulo: 'Subiu no modelo errado',
      texto: `${agente} está no ar, mas no ${rotulaModelo(troca.modelo_confirmado)}`,
      acao: 'tentar',
    };
  }
  if (falho?.nome === 'confirmada') {
    return {
      titulo: 'O modelo não foi confirmado',
      texto: `${agente} está no ar, mas o Claude Code não disse em qual modelo`,
      acao: 'tentar',
    };
  }
  if (falho?.nome === 'turno_livre') {
    return {
      titulo: `${agente} começou um turno`,
      texto: 'Nada mudou. Tentar de novo pergunta se pode interromper',
      acao: 'tentar',
    };
  }
  return {
    titulo: 'A troca parou no meio',
    texto: falho?.detalhe || 'O servidor encerrou a troca sem dizer o motivo',
    acao: 'tentar',
  };
}

/** A frase sob o Aplicar: o que vai acontecer, antes de acontecer. */
export function previsaoDoAplicar(
  agente: string,
  nomeDoModelo: string,
  esforco: string,
  aQuente: boolean,
  noAr: boolean,
): string {
  const alvo = `${nomeDoModelo}, esforço ${esforcoPorExtenso(esforco)}`;
  if (aQuente) return `Troca na sessão aberta, sem religar: ${alvo}.`;
  if (!noAr) return `${agente} sobe no ${alvo}. Uns 15 s.`;
  return `${agente} religa no ${alvo}. Uns 15 s.`;
}
