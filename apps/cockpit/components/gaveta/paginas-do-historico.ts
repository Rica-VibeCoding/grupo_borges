/**
 * A RÉGUA DAS PÁGINAS do Histórico — sem React, sem rede. Junta lotes de 20
 * (conversas e mensagens da leitura) sem repetir, recompõe o começo da lista
 * quando ela é relida e decide se uma conversa mudada aqui cabe numa lista já
 * lida. Quem chama é a loja (`loja-do-historico.ts`, `loja-da-leitura.ts`).
 *
 * A ordem da lista é a do servidor: `atualizada_em` decrescente. Só a
 * recomposição do começo usa essa ordem, e só depois de conferir que ela vale.
 */
import type { Conversa, MensagemDaLeitura } from '@grupo_borges/cockpit-core/api';

import { casaBusca, normaliza, type FiltroDeConversa } from './conversas.ts';

/** A busca como o servidor recebe: sem espaço sobrando. */
export function buscaLimpa(busca: string): string {
  return busca.trim().replace(/\s+/g, ' ');
}

/** Uma entrada do cache por agente + filtro + busca. Caixa e acento não
 *  separam buscas: "Migração" e "migracao" são a mesma ida. */
export function chaveDoHistorico(slug: string, filtro: FiltroDeConversa, busca: string): string {
  return `${slug}\n${filtro}\n${normaliza(buscaLimpa(busca))}`;
}

/** A régua do filtro, para o que mudou aqui antes de o servidor ser relido —
 *  a mesma do `conversas.filtrar` do servidor: a conversa de agora fica em
 *  Todas mesmo concluída (e em Especiais se tem a estrela). */
export function cabeNoFiltro(c: Pick<Conversa, 'concluida' | 'estrela'> & { atual?: boolean }, filtro: FiltroDeConversa): boolean {
  if (filtro === 'concluidas') return c.concluida;
  if (c.concluida && !c.atual) return false;
  return filtro !== 'estrela' || c.estrela;
}

/** A conversa de agora: a `conversa_atual` que o servidor manda à parte da
 *  página; sem ela (API antiga), a marcada `atual` entre as lidas. */
export function atualDaBase(base: { itens: readonly Conversa[]; conversaAtual?: Conversa | null } | undefined): Conversa | null {
  if (!base) return null;
  if (base.conversaAtual !== undefined) return base.conversaAtual;
  return base.itens.find((c) => c.atual) ?? null;
}

/** As linhas da lista: a régua do filtro de novo (⭐ e Concluída mudam aqui
 *  antes da releitura) e nunca a de agora, que mora no cartão "Em uso agora" —
 *  nem pela marca `atual` da página, nem pelo id que a base informou. */
export function linhasDaVista(itens: readonly Conversa[], filtro: FiltroDeConversa, atualId: string | null): Conversa[] {
  return itens.filter((c) => !c.atual && c.id !== atualId && cabeNoFiltro(c, filtro));
}

/** Acrescenta a página no fim, sem repetir id (nem dentro da própria página). */
export function juntaPagina(atuais: readonly Conversa[], pagina: readonly Conversa[]): { itens: Conversa[]; novos: number } {
  const vistos = new Set(atuais.map((c) => c.id));
  const itens = [...atuais];
  for (const c of pagina) {
    if (vistos.has(c.id)) continue;
    vistos.add(c.id);
    itens.push(c);
  }
  return { itens, novos: itens.length - atuais.length };
}

function decrescente(lista: readonly Conversa[]): boolean {
  for (let i = 1; i < lista.length; i++) if (lista[i].atualizada_em > lista[i - 1].atualizada_em) return false;
  return true;
}

/**
 * A primeira página relida por cima das que já estavam na tela. Com uma página
 * só, a nova vale inteira. Com mais, a nova assume o começo e o resto segue
 * (o cursor de continuação é o antigo); do resto sai o que é repetido e, se a
 * ordem do servidor é a esperada, o que deveria estar no começo e não veio —
 * foi excluída ou saiu do filtro em outro lugar.
 */
export function recompoeComeco(atuais: readonly Conversa[], primeira: readonly Conversa[], paginas: number, fimDaPrimeira: boolean): Conversa[] {
  const unica = juntaPagina([], primeira).itens;
  if (paginas <= 1 || fimDaPrimeira) return unica;
  const ids = new Set(unica.map((c) => c.id));
  const borda = unica.at(-1)?.atualizada_em;
  const confiavel = borda !== undefined && decrescente(unica) && decrescente(atuais);
  const resto = atuais.filter((c) => !ids.has(c.id) && (!confiavel || c.atualizada_em < borda));
  return [...unica, ...resto];
}

/**
 * Uma conversa mudada aqui (⭐, Concluída, Reabrir, Renomear) numa lista já
 * lida: troca os campos se ela está lá, sai se não cabe mais no filtro e entra
 * na ordem se passou a caber — mas só dentro do trecho lido; mais abaixo, a
 * próxima página a traz no lugar certo.
 */
export function aplicaMudanca(lista: readonly Conversa[], nova: Conversa, filtro: FiltroDeConversa, busca: string, fim: boolean): readonly Conversa[] {
  const cabe = cabeNoFiltro(nova, filtro) && casaBusca(nova, busca);
  const onde = lista.findIndex((c) => c.id === nova.id);
  if (onde >= 0) {
    if (!cabe) return lista.filter((c) => c.id !== nova.id);
    const copia = [...lista];
    copia[onde] = nova;
    return copia;
  }
  if (!cabe) return lista;
  const ultima = lista.at(-1);
  if (!fim && ultima && nova.atualizada_em < ultima.atualizada_em) return lista;
  const depois = lista.findIndex((c) => c.atualizada_em < nova.atualizada_em);
  return depois < 0 ? [...lista, nova] : [...lista.slice(0, depois), nova, ...lista.slice(depois)];
}

const chaveDaMensagem = (m: MensagemDaLeitura) => m.id ?? `${m.em ?? ''}\u0000${m.papel}\u0000${m.texto}`;

/**
 * Um lote de mensagens ANTERIORES posto antes das que estão na tela. Com id, o
 * repetido sai por id; sem id, sai a sobreposição na emenda (o fim do lote
 * igual ao começo das atuais), que é onde uma conversa que cresceu entre uma
 * ida e outra repete mensagem.
 */
export function juntaAnteriores(atuais: readonly MensagemDaLeitura[], anteriores: readonly MensagemDaLeitura[]): MensagemDaLeitura[] {
  const comId = new Set(atuais.flatMap((m) => (m.id ? [m.id] : [])));
  const lote = anteriores.filter((m) => !m.id || !comId.has(m.id));
  let sobra = 0;
  for (let k = Math.min(lote.length, atuais.length); k > 0; k--) {
    let igual = true;
    for (let i = 0; i < k && igual; i++) igual = chaveDaMensagem(lote[lote.length - k + i]) === chaveDaMensagem(atuais[i]);
    if (igual) {
      sobra = k;
      break;
    }
  }
  return [...lote.slice(0, lote.length - sobra), ...atuais];
}

/** As mais novas relidas depois das que já estavam. Só emenda com id e com ao
 *  menos uma em comum; sem isso há buraco entre os lotes, e o certo é trocar. */
export function juntaNovas(atuais: readonly MensagemDaLeitura[], novas: readonly MensagemDaLeitura[]): MensagemDaLeitura[] | null {
  if (!novas.every((m) => m.id) || !atuais.every((m) => m.id)) return null;
  const ids = new Set(atuais.map((m) => m.id));
  if (novas.length > 0 && !novas.some((m) => ids.has(m.id))) return null;
  return [...atuais, ...novas.filter((m) => !ids.has(m.id))];
}

export type EstadoDoLote = 'mais' | 'carregando' | 'falhou' | 'cursor' | 'fim' | 'nada';

/** O que a ponta da lista diz (`marca-do-lote.tsx`). `ida` é o nome da ida do
 *  lote ('mais' na lista, 'anteriores' na leitura); falhas de `ignora` são
 *  ditas em outro lugar. O fim só aparece quando houve mais de um lote — numa
 *  lista que coube inteira, dizer "acabou" é ruído. */
export function estadoDoLote(
  e: { lida: boolean; falha: { onde: string; cursor: boolean } | null; ida: string | null; fim: boolean; proximo: string | null; paginas: number },
  ida: string,
  ignora?: string,
): EstadoDoLote {
  if (!e.lida) return 'nada';
  if (e.falha && e.falha.onde !== ignora) return e.falha.cursor ? 'cursor' : 'falhou';
  if (e.ida === ida) return 'carregando';
  if (e.proximo) return 'mais';
  return e.fim && e.paginas > 1 ? 'fim' : 'nada';
}
