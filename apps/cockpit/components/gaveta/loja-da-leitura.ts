/**
 * A LOJA DA LEITURA — cache de cliente das mensagens de cada conversa, sem React.
 *
 * Abrir lê o lote das 20 mais novas; subir pede as 20 anteriores ao cursor e
 * as põe antes, sem repetir (`juntaAnteriores`). Reabrir a mesma conversa
 * mostra o que já foi lido; só relê se ela mudou (`atualizada_em` da lista)
 * ou passou do frescor, e relê por baixo, sem voltar ao esqueleto. Uma ida por
 * conversa, resposta velha descartada, cursor repetido ou recusado para em vez
 * de girar — e o "Recarregar" recomeça das mais novas de forma explícita.
 *
 * Página vazia com cursor novo (a API andou 4 MiB de ferramentas sem achar
 * texto) não é o começo: a loja segue sozinha para a anterior, até
 * `SALTOS_SEM_TEXTO` páginas vazias seguidas; aí para e pede "Continuar
 * procurando". Cada pulo é dito na tela; o começo só vem com cursor `null`.
 */
import { ErroDeCursor, fetchConversaLeitura, PAGINA_DO_HISTORICO, type LeituraDaConversa, type MensagemDaLeitura, type PedidoDePagina } from '@grupo_borges/cockpit-core/api';

import { juntaAnteriores, juntaNovas } from './paginas-do-historico.ts';
import { FRESCOR_MS, TETO_DA_IDA_MS } from './loja-do-historico.ts';

export type RedeDaLeitura = (slug: string, id: string, signal: AbortSignal, pagina: PedidoDePagina) => Promise<LeituraDaConversa>;
export type IdaDaLeitura = 'primeira' | 'anteriores' | 'revalida';
export type FalhaDaLeitura = { onde: IdaDaLeitura; motivo: string; cursor: boolean };

export type EntradaDaLeitura = {
  readonly chave: string;
  readonly slug: string;
  readonly id: string;
  readonly mensagens: readonly MensagemDaLeitura[];
  readonly lida: boolean;
  /** Cursor das anteriores; `null` chegou ao começo (ou a API é antiga). */
  readonly proximo: string | null;
  /** API antiga: diz que há anteriores mas não dá como pedir. */
  readonly antigasForaDoAlcance: boolean;
  /** Páginas lidas — também as vazias: cada uma re-prende a âncora do texto. */
  readonly lotes: number;
  /** Páginas vazias seguidas (só ferramentas) desde a última mensagem achada. */
  readonly pulados: number;
  /** Bateu `SALTOS_SEM_TEXTO` sem achar texto: espera "Continuar procurando". */
  readonly procuraParada: boolean;
  readonly ida: IdaDaLeitura | null;
  readonly falha: FalhaDaLeitura | null;
  /** O `atualizada_em` da conversa quando foi lida: mudou, relê. */
  readonly versao: number;
  readonly lidaEm: number;
};

const MAXIMO_DE_CONVERSAS = 20;
/** Páginas vazias seguidas que a loja pula sozinha antes de pedir a mão. */
export const SALTOS_SEM_TEXTO = 5;
export const CONVERSA_PAROU = 'A conversa parou de avançar no servidor.';
const motivoDe = (e: unknown) => (e instanceof Error ? e.message : String(e));
export const chaveDaLeitura = (slug: string, id: string) => `${slug}\n${id}`;

type Interno = { geracao: number; controlador: AbortController | null; cursores: Set<string>; ouvintes: Set<() => void>; usadaEm: number; saltos: number };

export class LojaDaLeitura {
  private entradas = new Map<string, EntradaDaLeitura>();
  private internos = new Map<string, Interno>();

  // Sem "parameter properties": o node --test roda TypeScript só tirando os tipos.
  private rede: RedeDaLeitura;
  private relogio: () => number;

  constructor(rede: RedeDaLeitura = (slug, id, signal, pagina) => fetchConversaLeitura(slug, id, signal, pagina), relogio: () => number = Date.now) {
    this.rede = rede;
    this.relogio = relogio;
  }

  entrada(chave: string): EntradaDaLeitura | undefined {
    return this.entradas.get(chave);
  }

  assina(chave: string, ouvinte: () => void): () => void {
    const i = this.interno(chave);
    i.ouvintes.add(ouvinte);
    return () => {
      i.ouvintes.delete(ouvinte);
    };
  }

  garante(slug: string, id: string, versao: number): string {
    const chave = chaveDaLeitura(slug, id);
    const e = this.entradas.get(chave);
    this.interno(chave).usadaEm = this.relogio();
    if (!e) {
      this.poe({ chave, slug, id, mensagens: [], lida: false, proximo: null, antigasForaDoAlcance: false, lotes: 0, pulados: 0, procuraParada: false, ida: null, falha: null, versao, lidaEm: 0 });
      this.limpa();
      void this.vai(chave, 'primeira', versao);
    } else if (e.ida === null && !e.lida) {
      this.poe({ ...e, falha: null });
      void this.vai(chave, 'primeira', versao);
    } else if (e.ida === null && (e.versao !== versao || this.relogio() - e.lidaEm > FRESCOR_MS)) {
      void this.vai(chave, 'revalida', versao);
    }
    return chave;
  }

  /** O lote anterior, se há cursor e nada em curso (nem procura parada). */
  carregaAnteriores(chave: string): void {
    const e = this.entradas.get(chave);
    if (!e || e.ida !== null || !e.proximo || e.falha || e.procuraParada) return;
    void this.vai(chave, 'anteriores', e.versao);
  }

  /** Depois de `SALTOS_SEM_TEXTO` páginas vazias: mais uma rodada, pela mão. */
  continuaProcura(chave: string): void {
    const e = this.entradas.get(chave);
    if (!e || e.ida !== null || !e.proximo || e.falha || !e.procuraParada) return;
    this.interno(chave).saltos = 0;
    this.poe({ ...e, procuraParada: false });
    void this.vai(chave, 'anteriores', e.versao);
  }

  /** Refaz a ida que falhou; cursor recusado recomeça das mais novas. */
  tentaDeNovo(chave: string): void {
    const e = this.entradas.get(chave);
    if (!e || e.ida !== null) return;
    const ida: IdaDaLeitura = !e.lida ? 'primeira' : e.falha?.onde === 'anteriores' && !e.falha.cursor ? 'anteriores' : 'primeira';
    this.interno(chave).saltos = 0;
    this.poe({ ...e, falha: null, procuraParada: false });
    void this.vai(chave, ida, e.versao);
  }

  private interno(chave: string): Interno {
    let i = this.internos.get(chave);
    if (!i) {
      i = { geracao: 0, controlador: null, cursores: new Set(), ouvintes: new Set(), usadaEm: this.relogio(), saltos: 0 };
      this.internos.set(chave, i);
    }
    return i;
  }

  private poe(e: EntradaDaLeitura): void {
    this.entradas.set(e.chave, e);
    for (const o of [...this.interno(e.chave).ouvintes]) o();
  }

  private limpa(): void {
    if (this.entradas.size <= MAXIMO_DE_CONVERSAS) return;
    const livres = [...this.entradas.keys()].filter((k) => this.interno(k).ouvintes.size === 0).sort((a, b) => this.interno(a).usadaEm - this.interno(b).usadaEm);
    for (const k of livres.slice(0, this.entradas.size - MAXIMO_DE_CONVERSAS)) {
      this.interno(k).controlador?.abort();
      this.entradas.delete(k);
      this.internos.delete(k);
    }
  }

  private async vai(chave: string, ida: IdaDaLeitura, versao: number): Promise<void> {
    const antes = this.entradas.get(chave);
    if (!antes) return;
    const i = this.interno(chave);
    i.geracao++;
    i.controlador?.abort();
    const geracao = i.geracao;
    const controlador = new AbortController();
    i.controlador = controlador;
    const cursor = ida === 'anteriores' ? antes.proximo : null;
    this.poe({ ...antes, ida });
    const teto = setTimeout(() => controlador.abort(new Error(`O servidor não respondeu em ${TETO_DA_IDA_MS / 1000} s.`)), TETO_DA_IDA_MS);
    let r: LeituraDaConversa;
    try {
      r = await this.rede(antes.slug, antes.id, controlador.signal, { limite: PAGINA_DO_HISTORICO, cursor });
    } catch (erro) {
      if (i.geracao !== geracao) return;
      const atual = this.entradas.get(chave);
      if (!atual) return;
      const porTeto = controlador.signal.aborted ? controlador.signal.reason : null;
      i.controlador = null;
      this.poe({ ...atual, ida: null, falha: { onde: ida, motivo: motivoDe(porTeto ?? erro), cursor: erro instanceof ErroDeCursor } });
      return;
    } finally {
      clearTimeout(teto);
    }
    const atual = this.entradas.get(chave);
    if (i.geracao !== geracao || !atual) return;
    i.controlador = null;
    this.aplica(atual, ida, cursor, versao, r);
  }

  private aplica(e: EntradaDaLeitura, ida: IdaDaLeitura, cursor: string | null, versao: number, r: LeituraDaConversa): void {
    const i = this.interno(e.chave);
    const semCursor = r.proximo_cursor === undefined;
    const proximoDado = r.proximo_cursor ?? null;
    const foraDoAlcance = semCursor && r.mais_antigas;

    if (ida === 'anteriores') {
      const repetido = proximoDado !== null && (proximoDado === cursor || i.cursores.has(proximoDado));
      if (cursor) i.cursores.add(cursor);
      const mensagens = juntaAnteriores(e.mensagens, r.mensagens);
      if (repetido) {
        // Parou de avançar: é falha dita, nunca "começo da conversa".
        i.saltos = 0;
        this.poe({ ...e, mensagens, ida: null, proximo: null, lotes: e.lotes + 1, pulados: 0, procuraParada: false, falha: { onde: 'anteriores', motivo: CONVERSA_PAROU, cursor: true } });
        return;
      }
      const vazia = mensagens.length === e.mensagens.length;
      this.segue({ ...e, mensagens, ida: null, proximo: proximoDado, antigasForaDoAlcance: foraDoAlcance, lotes: e.lotes + 1 }, vazia);
      return;
    }

    // Revalidar com lotes antigos na tela: emenda as novas no fim se der (id
    // em comum), e as anteriores seguem do cursor que já estava.
    if (ida === 'revalida' && e.lotes > 1) {
      const emenda = juntaNovas(e.mensagens, r.mensagens);
      if (emenda) {
        this.poe({ ...e, mensagens: emenda, ida: null, falha: null, versao, lidaEm: this.relogio() });
        return;
      }
    }
    i.cursores.clear();
    i.saltos = 0;
    const comeco = { ...e, mensagens: r.mensagens, lida: true, ida: null, falha: null, proximo: proximoDado, antigasForaDoAlcance: foraDoAlcance, lotes: 1, pulados: 0, procuraParada: false, versao, lidaEm: this.relogio() };
    this.segue(comeco, r.mensagens.length === 0);
  }

  /** Página sem texto novo e com cursor: pula para a anterior, até o limite. */
  private segue(e: EntradaDaLeitura, vazia: boolean): void {
    const i = this.interno(e.chave);
    if (!vazia || e.proximo === null) {
      if (!vazia) i.saltos = 0;
      this.poe(vazia ? e : { ...e, pulados: 0, procuraParada: false });
      return;
    }
    i.saltos++;
    const parada = i.saltos >= SALTOS_SEM_TEXTO;
    this.poe({ ...e, pulados: e.pulados + 1, procuraParada: parada });
    if (!parada) void this.vai(e.chave, 'anteriores', e.versao);
  }
}

export const lojaDaLeitura = new LojaDaLeitura();
