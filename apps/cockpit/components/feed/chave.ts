import type { ItemDoFeed } from './grupo-ferramentas.ts';

/**
 * Identidade estável de um item, para o virtualizador não perder a medição
 * quando a lista cresce.
 *
 * `uuid || id` é a mesma régua do `refDe` da ponte antiga. Os kinds sem
 * `payload` têm chave natural própria — sem isso cairiam no índice, e o índice
 * muda quando qualquer coisa antes deles muda. O grupo de ferramentas ancora
 * no PRIMEIRO membro ao nascer. A janela preserva essa identidade se o
 * histórico trouxer passos anteriores.
 */
export function chaveDe(item: ItemDoFeed): string {
  switch (item.kind) {
    case 'sidechain-group':
      return `sg-${item.rootUuid}`;
    case 'sidechain-cluster':
      return `sc-${item.groups[0]?.rootUuid ?? 'sem-raiz'}`;
    case 'ask-user':
      return `ask-${item.entry.request_id}`;
    case 'grupo-ferramentas':
      return `gf-${item.itens[0]?.payload.uuid ?? 'sem-raiz'}`;
    case 'linha-viva':
      // Uma só por feed, sempre na ponta: a chave fixa é o que preserva o
      // componente (e o relógio que já está correndo) entre flushes.
      return 'linha-viva';
    case 'delegacao':
      // Pode haver duas pro MESMO alvo (duas Taras em paralelo), então o alvo
      // sozinho não basta — o início distingue e é estável durante a vida da
      // delegação, que é o que preserva o relógio entre polls.
      return `delegacao-${item.alvo}-${item.desdeMs}`;
    case 'pedido-do-cockpit':
      // Ancora no primeiro membro, como o grupo: a run cresce para a direita
      // enquanto o agente atende, e o aberto/fechado sobrevive.
      return `cockpit-${item.itens[0] ? chaveDe(item.itens[0]) : 'vazio'}`;
    case 'marco-da-troca':
      return `marco-${item.troca.sessionId}`;
    case 'troca-em-andamento':
      return 'troca-em-andamento';
    default:
      return item.payload.uuid || String(item.payload.id);
  }
}

/** Ao completar o histórico o primeiro grupo pode crescer para a esquerda.
 *  Ele conserva a chave que já tinha na tela, inclusive nos próximos appends. */
export function janelaDoFeed(itens: readonly ItemDoFeed[], anteriores: readonly string[]) {
  const vistas = new Set(anteriores);
  const chaves = itens.map(item => {
    const chave = chaveDe(item);
    if (item.kind === 'grupo-ferramentas' && !vistas.has(chave)) {
      for (const membro of item.itens) {
        const passo = chaveDe(membro);
        if (vistas.has('gf-' + passo)) return 'gf-' + passo;
        if (vistas.has(passo)) return passo;
      }
    }
    return chave;
  });
  const antepostas = Math.max(0, chaves.findIndex(chave => vistas.has(chave)));
  return {
    chaves, antepostas,
    opcoes: {
      count: chaves.length,
      anchorTo: antepostas > 0 ? 'end' as const : 'start' as const,
      // Cada medição precisa enxergar as chaves da sua própria janela.
      getItemKey: (indice: number) => chaves[indice] ?? indice,
    },
  };
}
