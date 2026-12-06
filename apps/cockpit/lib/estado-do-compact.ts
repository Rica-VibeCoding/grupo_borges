// O ESTADO do `/compact` que a tela lê — o contrato entre a máquina
// (`maquina-do-compact.ts`) e quem a desenha.

export type ConcluidoCompact = { uuid: string; duracaoMs: number };

/** Snapshot plano de propósito: `useSyncExternalStore` compara por identidade,
 *  e um objeto novo por transição (nunca por render) é o contrato. */
export type EstadoCompact = {
  fase: 'ocioso' | 'compactando' | 'concluindo' | 'sem-retorno';
  /** Início do compact corrente (relógio do cliente). Nasce no clique e é
   *  rearmado quando o pane acusa o compact — com o agente em turno o CC
   *  segura o `/compact` na fila, e a barra enchia sem nada acontecer (06/12).
   *  Serve ao CRONÔMETRO da barra e a nada mais. */
  desdeMs: number | null;
  /** O pane já mostrou ESTE compact rodando. Antes disso ele está na fila. */
  noPane: boolean;
  /**
   * A mesma largada, mas no relógio DO SERVIDOR — o timestamp da mensagem mais
   * recente que o feed tinha visto quando o `/compact` saiu.
   *
   * Existe porque a conclusão comparava `Date.parse(m.timestamp)` (servidor,
   * escrito no JSONL pela máquina do agente) com `desdeMs` (browser, o iPhone
   * do Rica). Dois relógios. Com o celular adiantado mais do que a duração do
   * compact, a guarda ficava falsa para sempre, `concluir` nunca disparava e o
   * composer ficava travado até o escape de 6 min — e voltava travado a cada
   * refresh, porque a retomada abaixo relê o início do storage. Foi assim que
   * uma mensagem do Rica sumiu em 05/08.
   *
   * `null` quando o feed ainda não viu mensagem nenhuma: aí não há linha de
   * base e qualquer resumo é novo por definição.
   */
  marcoServidorMs: number | null;
  /** ETA usado nesta rodada — calculado no `iniciar`, fixo durante a espera. */
  etaMs: number;
  /** Duração medida, preenchida na fase `concluindo`. */
  duracaoMs: number | null;
  /** O último resumo concluído NESTA aba — é dele que o cartão lê a duração
   *  medida. Sobrevive à volta pro `ocioso` de propósito. */
  ultimoConcluido: ConcluidoCompact | null;
};
