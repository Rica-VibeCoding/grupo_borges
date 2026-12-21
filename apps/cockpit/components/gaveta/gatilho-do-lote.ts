/**
 * O GATILHO DO PRÓXIMO LOTE, sem React: uma ENTRADA do marcador na vista pede
 * UM lote. Ficar visível não pede de novo; para outro lote o marcador tem de
 * sair e voltar (a mão rolou de novo). O botão da marca é o caminho alternativo
 * e também pede um lote só, porque apertá-lo não é uma entrada.
 *
 * Por que não "visível + pode": a visibilidade é a da ÚLTIMA observação, e ela
 * envelhece quando o lote chega. As 20 linhas novas empurram o marcador para
 * longe, mas o IntersectionObserver só conta isso no quadro seguinte; quem
 * reagisse à volta de `pode` com a visibilidade velha pedia outro lote, e
 * outro, até o fim da lista (Canário, 21/12: 7 páginas numa rolagem).
 *
 * Entrada que chega enquanto não pode (lote em voo, falha, procura parada) é
 * gasta sem pedir nada: o lote em curso já atende aquela intenção.
 */

/** Só o que o gatilho usa de um IntersectionObserverEntry. */
export type EntradaDaVista = { readonly isIntersecting: boolean };
export type ObservadorDaVista = { observe(alvo: Element): void; disconnect(): void };
export type CriaObservador = (aoMudar: (entradas: readonly EntradaDaVista[]) => void) => ObservadorDaVista;
/** Lido na hora da entrada, nunca guardado: `pode` e `aoVer` da última renderização. */
export type LeGatilho = () => { pode: boolean; aoVer: () => void };

export class GatilhoDoLote {
  private cria: CriaObservador;
  private le: LeGatilho;
  /** A leitura abre com o marcador à vista: a primeira observação não conta. */
  private exigeSaida: boolean;
  private observador: ObservadorDaVista | null = null;
  private alvo: Element | null = null;
  private dentro = false;
  private saiu = false;

  // Sem "parameter properties": o node --test roda TypeScript só tirando os tipos.
  constructor(cria: CriaObservador, le: LeGatilho, exigeSaida = false) {
    this.cria = cria;
    this.le = le;
    this.exigeSaida = exigeSaida;
  }

  /** Observa o marcador; o mesmo elemento de antes não recomeça nada. */
  observa(alvo: Element | null): void {
    if (alvo === this.alvo) return;
    this.solta();
    this.alvo = alvo;
    if (!alvo) return;
    this.dentro = false;
    this.saiu = !this.exigeSaida;
    this.observador = this.cria((entradas) => this.mudou(entradas));
    this.observador.observe(alvo);
  }

  solta(): void {
    this.observador?.disconnect();
    this.observador = null;
    this.alvo = null;
  }

  /** Em ordem: um "saiu, entrou" que chegue junto numa chamada é uma entrada. */
  private mudou(entradas: readonly EntradaDaVista[]): void {
    for (const e of entradas) this.uma(e);
  }

  private uma(e: EntradaDaVista): void {
    const entrou = e.isIntersecting && !this.dentro;
    this.dentro = e.isIntersecting;
    if (!e.isIntersecting) {
      this.saiu = true;
      return;
    }
    if (!entrou || !this.saiu) return;
    const { pode, aoVer } = this.le();
    if (pode) aoVer();
  }
}
