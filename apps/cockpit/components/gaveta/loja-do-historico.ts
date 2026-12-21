/**
 * A LOJA DO HISTÓRICO — cache de cliente da lista de conversas, sem React.
 *
 * Uma entrada por agente + filtro + busca (`chaveDoHistorico`), viva enquanto
 * o app está aberto: fechar e reabrir o painel mostra o que já foi lido, na
 * posição em que estava, e relê o começo por baixo (sem esqueleto). Cada
 * entrada tem UMA ida por vez; resposta de ida velha (outra geração, outro
 * cursor) é descartada; cursor que volta repetido para a leitura em vez de
 * girar. A API é a de `fetchConversasPagina` (lotes de 20, cursor opaco).
 *
 * As entradas são imutáveis: toda mudança troca o objeto — é o que o
 * `useSyncExternalStore` compara.
 */
import { ErroDeCursor, fetchConversasPagina, type Conversa, type ConversasResponse, type PedidoDeConversas } from '@grupo_borges/cockpit-core/api';

import type { FiltroDeConversa } from './conversas.ts';
import { aplicaMudanca, buscaLimpa, chaveDoHistorico, juntaPagina, recompoeComeco } from './paginas-do-historico.ts';

export type RedeDoHistorico = (slug: string, pedido: PedidoDeConversas, signal: AbortSignal) => Promise<ConversasResponse>;
export type Ida = 'primeira' | 'mais' | 'revalida';
export type FalhaDaLista = { onde: Ida; motivo: string; /** O cursor não vale mais: tentar é recomeçar do início. */ cursor: boolean };

export type EntradaDoHistorico = {
  readonly chave: string;
  readonly slug: string;
  readonly filtro: FiltroDeConversa;
  readonly busca: string;
  readonly itens: readonly Conversa[];
  /** A primeira página já chegou alguma vez. */
  readonly lida: boolean;
  readonly proximo: string | null;
  readonly fim: boolean;
  readonly paginas: number;
  readonly ida: Ida | null;
  readonly falha: FalhaDaLista | null;
  readonly indexando: boolean;
  /** Indexando há tempo demais: parou de reler sozinho, espera o toque. */
  readonly indexacaoParada: boolean;
  readonly suportado: boolean;
  readonly escondidasCurtas: number;
  readonly anterior: string | null;
  /** A de agora, que o servidor manda à parte da página; `undefined` = API antiga (procurar `atual` nas linhas). */
  readonly conversaAtual?: Conversa | null;
  readonly lidaEm: number;
  /** Mudou algo (troca, ⭐, Concluída): relê o começo na próxima vez que aparecer. */
  readonly velha: boolean;
};

export type PosicaoDaLista = { topo: number; ancora: string | null; deslocamento: number };

export const FRESCOR_MS = 30_000;
export const TETO_DA_IDA_MS = 15_000;
export const ESPERA_DA_INDEXACAO_MS = 2_500;
export const VOLTAS_DA_INDEXACAO = 8;
const MAXIMO_DE_ENTRADAS = 24;

type Interno = { recomecos: number; geracao: number; controlador: AbortController | null; cursores: Set<string>; voltas: number; relogio: ReturnType<typeof setTimeout> | null; ouvintes: Set<() => void>; usadaEm: number };

/** O servidor devolveu um cursor já usado: parar é melhor que girar. */
export const LISTA_PAROU = 'A lista parou de avançar no servidor.';
const motivoDe = (e: unknown) => (e instanceof Error ? e.message : String(e));

function vazia(slug: string, filtro: FiltroDeConversa, busca: string): EntradaDoHistorico {
  return { chave: chaveDoHistorico(slug, filtro, busca), slug, filtro, busca: buscaLimpa(busca), itens: [], lida: false, proximo: null, fim: false, paginas: 0, ida: null, falha: null, indexando: false, indexacaoParada: false, suportado: true, escondidasCurtas: 0, anterior: null, lidaEm: 0, velha: false };
}

export class LojaDoHistorico {
  private entradas = new Map<string, EntradaDoHistorico>();
  private internos = new Map<string, Interno>();
  private posicoes = new Map<string, PosicaoDaLista>();

  // Sem "parameter properties": o node --test roda TypeScript só tirando os tipos.
  private rede: RedeDoHistorico;
  private relogio: () => number;

  constructor(rede: RedeDoHistorico = fetchConversasPagina, relogio: () => number = Date.now) {
    this.rede = rede;
    this.relogio = relogio;
  }

  entrada(chave: string): EntradaDoHistorico | undefined {
    return this.entradas.get(chave);
  }

  assina(chave: string, ouvinte: () => void): () => void {
    const i = this.interno(chave);
    i.ouvintes.add(ouvinte);
    return () => {
      i.ouvintes.delete(ouvinte);
    };
  }

  /** Garante a entrada na tela: lê a primeira vez, relê o começo se velha ou
   *  passada do frescor. Falha sem nada na mão espera o "Tentar de novo". */
  garante(slug: string, filtro: FiltroDeConversa, busca: string): string {
    const chave = chaveDoHistorico(slug, filtro, busca);
    const e = this.entradas.get(chave);
    this.interno(chave).usadaEm = this.relogio();
    if (!e) {
      this.poe(vazia(slug, filtro, busca));
      this.limpa();
      void this.vai(chave, 'primeira');
    } else if (e.ida === null && !e.lida && e.falha) {
      // Reabriu depois de uma primeira ida que falhou: uma tentativa por abertura.
      this.poe({ ...e, falha: null });
      void this.vai(chave, 'primeira');
    } else if (e.ida === null && e.lida && (e.velha || this.relogio() - e.lidaEm > FRESCOR_MS)) {
      void this.vai(chave, 'revalida');
    }
    return chave;
  }

  /** Próximo lote, se há próximo e nada em curso. Nunca duas idas juntas. */
  carregaMais(chave: string): void {
    const e = this.entradas.get(chave);
    // Falha do lote espera o toque; a da releitura do começo (dita no alto) não trava o fim.
    if (!e || e.ida !== null || e.fim || !e.proximo || (e.falha && e.falha.onde !== 'revalida')) return;
    void this.vai(chave, 'mais');
  }

  /** O "Tentar de novo": refaz a ida que falhou; cursor inválido recomeça do início. */
  tentaDeNovo(chave: string): void {
    const e = this.entradas.get(chave);
    if (!e || e.ida !== null) return;
    const onde: Ida = !e.lida ? 'primeira' : e.falha?.onde === 'mais' && !e.falha.cursor ? 'mais' : 'revalida';
    const recomeca = e.falha?.cursor === true || e.indexacaoParada;
    if (recomeca) this.interno(chave).voltas = 0;
    this.poe({ ...e, falha: null, indexacaoParada: false });
    void this.vai(chave, onde, recomeca);
  }

  /** Algo mudou no servidor (troca de conversa): tudo do agente fica velho, idas
   *  em curso morrem, e quem está na tela relê o começo já. */
  invalida(slug: string): void {
    for (const e of [...this.entradas.values()]) {
      if (e.slug !== slug) continue;
      this.corta(e.chave);
      this.poe({ ...e, ida: null, velha: true });
      if (this.interno(e.chave).ouvintes.size > 0 && e.lida) void this.vai(e.chave, 'revalida');
    }
  }

  /** ⭐, Concluída, Reabrir, Renomear: entram em toda lista do agente no ato. */
  muda(slug: string, nova: Conversa): void {
    for (const e of [...this.entradas.values()]) {
      if (e.slug !== slug || !e.lida) continue;
      const itens = aplicaMudanca(e.itens, nova, e.filtro, e.busca, e.fim);
      const conversaAtual = e.conversaAtual?.id === nova.id ? nova : e.conversaAtual;
      this.poe({ ...e, itens, conversaAtual, velha: true });
    }
  }

  tira(slug: string, id: string): void {
    for (const e of [...this.entradas.values()]) {
      const eraAtual = e.conversaAtual?.id === id;
      if (e.slug !== slug || (!eraAtual && !e.itens.some((c) => c.id === id))) continue;
      this.poe({ ...e, itens: e.itens.filter((c) => c.id !== id), conversaAtual: eraAtual ? null : e.conversaAtual });
    }
  }

  guardaPosicao(chave: string, posicao: PosicaoDaLista): void {
    this.posicoes.set(chave, posicao);
  }

  posicao(chave: string): PosicaoDaLista | undefined {
    return this.posicoes.get(chave);
  }

  private interno(chave: string): Interno {
    let i = this.internos.get(chave);
    if (!i) {
      i = { recomecos: 0, geracao: 0, controlador: null, cursores: new Set(), voltas: 0, relogio: null, ouvintes: new Set(), usadaEm: this.relogio() };
      this.internos.set(chave, i);
    }
    return i;
  }

  private poe(e: EntradaDoHistorico): void {
    this.entradas.set(e.chave, e);
    for (const o of [...this.interno(e.chave).ouvintes]) o();
  }

  private corta(chave: string): void {
    const i = this.interno(chave);
    i.geracao++;
    i.controlador?.abort();
    i.controlador = null;
    if (i.relogio) clearTimeout(i.relogio);
    i.relogio = null;
  }

  /** Cache não cresce sem fim (cada busca é uma entrada): sai a menos usada sem ninguém olhando. */
  private limpa(): void {
    if (this.entradas.size <= MAXIMO_DE_ENTRADAS) return;
    const livres = [...this.entradas.keys()].filter((k) => this.interno(k).ouvintes.size === 0).sort((a, b) => this.interno(a).usadaEm - this.interno(b).usadaEm);
    for (const k of livres.slice(0, this.entradas.size - MAXIMO_DE_ENTRADAS)) {
      this.corta(k);
      this.entradas.delete(k);
      this.internos.delete(k);
      this.posicoes.delete(k);
    }
  }

  private async vai(chave: string, ida: Ida, recomeca = false): Promise<void> {
    const antes = this.entradas.get(chave);
    if (!antes) return;
    this.corta(chave);
    const i = this.interno(chave);
    const geracao = i.geracao;
    const controlador = new AbortController();
    i.controlador = controlador;
    const cursor = ida === 'mais' ? antes.proximo : null;
    this.poe({ ...antes, ida });
    const teto = setTimeout(() => controlador.abort(new Error(`O servidor não respondeu em ${TETO_DA_IDA_MS / 1000} s.`)), TETO_DA_IDA_MS);
    let resposta: ConversasResponse;
    try {
      resposta = await this.rede(antes.slug, { filtro: antes.filtro, q: antes.busca || undefined, cursor }, controlador.signal);
    } catch (erro) {
      if (i.geracao !== geracao) return;
      const atual = this.entradas.get(chave);
      if (!atual) return;
      const porTeto = controlador.signal.aborted ? controlador.signal.reason : null;
      i.controlador = null;
      // Cursor recusado no meio da lista (409 "a lista mudou"): recomeça do
      // início UMA vez sozinho, mantendo as linhas; recusado de novo antes de um
      // lote dar certo, para e espera o toque — nunca retenta em laço.
      if (erro instanceof ErroDeCursor && ida === 'mais' && i.recomecos < 1) {
        i.recomecos++;
        this.poe({ ...atual, ida: null });
        void this.vai(chave, 'revalida', true);
        return;
      }
      this.poe({ ...atual, ida: null, falha: { onde: ida, motivo: motivoDe(porTeto ?? erro), cursor: erro instanceof ErroDeCursor } });
      return;
    } finally {
      clearTimeout(teto);
    }
    const atual = this.entradas.get(chave);
    if (i.geracao !== geracao || !atual) return;
    i.controlador = null;
    this.aplica(atual, ida, cursor, resposta, recomeca);
  }

  private aplica(e: EntradaDoHistorico, ida: Ida, cursor: string | null, r: ConversasResponse, recomeca: boolean): void {
    const i = this.interno(e.chave);
    const semCursor = r.proximo_cursor === undefined;
    const proximoDado = r.proximo_cursor ?? null;
    const indexando = r.indexando === true;
    const cabeca = { suportado: r.suportado, escondidasCurtas: r.escondidas_curtas, anterior: r.anterior ?? null, conversaAtual: r.conversa_atual };

    if (ida === 'mais') {
      const repetido = proximoDado !== null && (proximoDado === cursor || i.cursores.has(proximoDado));
      if (cursor) i.cursores.add(cursor);
      const { itens } = juntaPagina(e.itens, r.conversas);
      if (repetido) {
        this.poe({ ...e, itens, paginas: e.paginas + 1, ida: null, proximo: null, falha: { onde: 'mais', motivo: LISTA_PAROU, cursor: true } });
        return;
      }
      i.recomecos = 0;
      this.poe({ ...e, itens, ida: null, proximo: proximoDado, fim: semCursor || proximoDado === null, paginas: e.paginas + 1, indexando });
      return;
    }

    // Primeira, revalidação ou recomeço: o começo é o que o servidor diz agora.
    // Com várias páginas na tela, o resto fica (sem repetir). Revalidar segue
    // do cursor antigo; recomeçar (cursor recusado) segue do cursor novo.
    const guarda = ida !== 'primeira' && !semCursor && (recomeca || e.paginas > 1);
    // Recomeçar guarda sempre o que está na tela, mesmo que a contagem diga uma página só.
    const itens = guarda ? recompoeComeco(e.itens, r.conversas, recomeca ? Math.max(e.paginas, 2) : e.paginas, proximoDado === null) : juntaPagina([], r.conversas).itens;
    const continua = guarda && !recomeca && proximoDado !== null;
    if (!continua) i.cursores.clear();
    const proximo = continua ? e.proximo : proximoDado;
    const fim = continua ? e.fim : semCursor || proximoDado === null;
    const voltas = indexando ? i.voltas + 1 : 0;
    i.voltas = voltas;
    const parada = indexando && voltas >= VOLTAS_DA_INDEXACAO;
    this.poe({ ...e, ...cabeca, itens, ida: null, falha: null, lida: true, proximo, fim, paginas: guarda ? Math.max(e.paginas, 1) : 1, indexando, indexacaoParada: parada, lidaEm: this.relogio(), velha: false });
    if (indexando && !parada) {
      i.relogio = setTimeout(() => {
        i.relogio = null;
        const agora = this.entradas.get(e.chave);
        if (agora && agora.ida === null && i.ouvintes.size > 0) void this.vai(e.chave, 'revalida');
      }, ESPERA_DA_INDEXACAO_MS);
    }
  }
}

/** A loja do app: viva entre aberturas do painel, por isso fora do componente. */
export const lojaDoHistorico = new LojaDoHistorico();
