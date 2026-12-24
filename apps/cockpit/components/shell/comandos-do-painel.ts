/**
 * OS COMANDOS DO PAINEL — a régua, sem React, sem DOM, sem rede.
 *
 * Em 09/08 o Rica mandou TIRAR o slot "Comandos do painel" com o placeholder e
 * tudo: *"quando ele passar a lista, a gente cria de novo"* — reservar espaço
 * para uma lista que não existe é ocupar tela com promessa. Em 10/08 ele passou
 * a lista, com essas palavras: *"podemos colocar 3 botões, compactar, clear,
 * encerrar (comando) depois vou ver os outros"*. Este arquivo é a lista, e o
 * *"depois vou ver os outros"* é o motivo de ela ser um array e não três
 * constantes soltas.
 *
 * TRÊS COISAS QUE ESTE MÓDULO DECIDE:
 *
 * 1. **O rótulo é o nome do comando, sem a barra.** `compact`, não "Compactar"
 *    nem `/compact` (Rica, 06/12: "tirar a barra"). O botão manda o comando
 *    literal (`comando`) para o terminal; o rótulo é a palavra, em minúsculo,
 *    como os outros itens da faixa. Nome de comando é nome próprio: não traduz.
 *
 * 2. **A ORDEM É A DE PRIORIDADE** (Rica, 23/12): checkpoint, encerrar e
 *    compact, com a Nova fixa na ponta direita. Substitui a escada de custo de
 *    06/12. O checkpoint entrou no lugar da lateral, para ele disparar na mão.
 *
 * 3. **Só o que destrói pede confirmação.** Pedir segundo toque no `/compact`
 *    seria copiar a proteção sem o perigo — o mesmo erro que a pressão longa de
 *    2s do cockpit antigo cometia com o destrava.
 *
 * **01/10 — o `/clear` saiu da lista** (decisão do Rica na F8 das conversas). A
 * Nova conversa do Histórico faz o mesmo `/clear`, mas estaciona antes, com
 * título e nota; ter os dois lado a lado era convidar a limpar sem nota. A
 * máquina da confirmação (`confirma`/`aviso`) fica para o próximo comando que
 * destruir alguma coisa.
 */
import type { CheckpointEmCurso } from '@grupo_borges/cockpit-core/cockpit-types';

import type { Impedimento } from './acoes-rapidas';

export type ComandoId = 'checkpoint' | 'encerrar' | 'compact';

export type Comando = {
  id: ComandoId;
  /** O texto que sai no terminal do agente. */
  comando: string;
  /** O que o botão mostra: o comando sem a barra. Ver a decisão 1. */
  rotulo: string;
  /** O que ele faz, por extenso. Vira `title` e entra no `aria-label` somado ao
   *  rótulo (2.5.3: o nome acessível tem que CONTER o texto visível). */
  descricao: string;
  /** Segundo toque obrigatório antes de sair. */
  confirma: boolean;
  /** A frase de largura cheia enquanto a confirmação está armada. `null` em quem
   *  não confirma. O rótulo dentro do botão é sempre o curto "Confirmar?" — a
   *  frase que diz o que se perde não cabe em ~110px (auditoria 03/08). */
  aviso: string | null;
};

export const COMANDOS: readonly Comando[] = [
  {
    id: 'checkpoint',
    // `/checkpoint` é apelido do `/rewind` no Claude Code; o mod da casa atende por `/guardar`.
    comando: '/guardar',
    rotulo: 'checkpoint',
    descricao: 'guarda uma nota conferida, limpa a conversa e o agente retoma sozinho de onde parou',
    confirma: false,
    aviso: null,
  },
  {
    id: 'encerrar',
    comando: '/encerrar',
    rotulo: 'encerrar',
    descricao:
      'fecha a sessão pela régua da casa: salva memória, registra pendência e sobe o que ficou por commitar',
    confirma: false,
    aviso: null,
  },
  {
    id: 'compact',
    comando: '/compact',
    rotulo: 'compact',
    descricao:
      'resume a conversa para liberar contexto — o agente continua de onde parou, e a barra acima do campo mostra a espera',
    confirma: false,
    aviso: null,
  },
];

/**
 * `aguardando` não é fase do POST: é o `/compact` já entregue, com a espera do
 * resumo correndo na máquina compartilhada (`lib/compact.ts`). Ela dura minutos
 * e o botão não pode voltar a "clicável" nesse meio — um segundo `/compact`
 * rearma a espera e joga fora o resumo em produção.
 */
export type FaseComando =
  | 'ocioso'
  | 'confirmando'
  | 'enviando'
  | 'entregue'
  | 'aguardando'
  | CheckpointEmCurso['fase'];

export function rotulaComando(comando: Comando, fase: FaseComando): string {
  if (fase === 'confirmando') return 'confirmar?';
  if (fase === 'enviando') return 'enviando…';
  if (fase === 'entregue') return 'enviado';
  if (fase === 'aguardando') return 'compactando…';
  if (fase === 'guardando') return 'guardando…';
  if (fase === 'esperando') return 'esperando…';
  if (fase === 'feito' || fase === 'falhou') return fase;
  return comando.rotulo;
}

/**
 * A FAIXA, da esquerda para a direita (Rica, 23/12): os comandos por
 * prioridade e a Nova sempre na ponta direita.
 */
export const ITENS_DA_FAIXA = ['checkpoint', 'encerrar', 'compact', 'nova'] as const;
export type ItemDaFaixa = (typeof ITENS_DA_FAIXA)[number];

/** A Nova conversa na faixa. Ocupado, só o nome muda ("interromper", ~72 px,
 *  cabe nos ~73 px de texto da coluna a 390 px; a frase inteira vai no nome acessível, que contém o
 *  rótulo visível — WCAG 2.5.3). */
export function rotulaNova(enviando: boolean, interrompe: boolean): string {
  if (enviando) return 'abrindo…';
  return interrompe ? 'interromper' : 'nova';
}

export function descreveNova(enviando: boolean, interrompe: boolean): string {
  if (enviando) return 'abrindo a conversa nova…';
  return interrompe ? 'interromper e abrir uma conversa nova' : 'nova conversa';
}

/** O rótulo em repouso de cada item, na ordem da faixa. */
export function rotulosDaFaixa(): string[] {
  return ITENS_DA_FAIXA.map((item) => {
    if (item === 'nova') return rotulaNova(false, false);
    const comando = COMANDOS.find((c) => c.id === item);
    return comando ? rotulaComando(comando, 'ocioso') : item;
  });
}

/** O que o leitor de tela anuncia. Fora do ocioso o rótulo já é a frase inteira
 *  — repetir a descrição ali diria "Enviando… apaga o contexto desta conversa",
 *  que é a promessa errada no instante errado. */
export function descreveComando(comando: Comando, fase: FaseComando): string {
  const rotulo = rotulaComando(comando, fase);
  if (fase === 'confirmando') return comando.aviso ?? rotulo;
  if (fase !== 'ocioso') return rotulo;
  return `${rotulo}: ${comando.descricao}`;
}

/** Toque em botão inerte não é recusa silenciosa — ele simplesmente não existe
 *  como alvo. O `/compact` é o único que sai de circulação sozinho, e sai porque
 *  a espera dele ainda corre. */
// O `esperando` do checkpoint segue tocável: tocar de novo tenta na hora.
export function comandoInerte(fase: FaseComando): boolean {
  return fase === 'enviando' || fase === 'aguardando' || fase === 'guardando';
}

/** Quanto esperar o mod dar sinal depois do envio. Ele grava o estado em ~1 s e a
 *  frota relê a cada 5 s; passou disto, com a tela visível, algo segurou o comando. */
export const SINAL_DO_CHECKPOINT_MS = 20_000;

/**
 * O CHECKPOINT DIZ EM QUE PÉ ESTÁ (Rica, 24/12: apertou, não viu nada e achou
 * quebrado; o motivo só existia no terminal). A verdade é o estado que o mod
 * grava, lido na frota. `visto` é a virada que já estava na tela no toque: sem
 * ela, o "falhou" de antes responderia pelo pedido novo.
 */
export function faseDoCheckpoint(
  local: FaseComando,
  emCurso: CheckpointEmCurso | null | undefined,
  visto: number | null,
): FaseComando {
  if (local === 'enviando' || !emCurso || emCurso.mudou === visto) return local;
  return emCurso.fase;
}

export type AvisoDoCheckpoint = {
  titulo: string;
  detalhe?: string;
  marca: 'gira' | 'feito' | 'falhou';
  dispensavel: boolean;
};

/** Uma linha por etapa (Rica, 24/12: saber o que acontece "já vai tirar minha ansiedade"). */
const LINHA_DA_ETAPA: Record<string, string> = {
  preparando: 'Escrevendo a nota da conversa',
  recusada: 'Corrigindo a nota',
  nota_ok: 'Nota pronta, limpando a conversa',
  limpando: 'Nota pronta, limpando a conversa',
  limpo: 'Entregando a nota ao agente',
};

const emUmaLinha = (titulo: string, marca: AvisoDoCheckpoint['marca'] = 'gira'): AvisoDoCheckpoint => ({
  titulo,
  marca,
  dispensavel: false,
});

/** O balão acima da faixa: o botão tem ~73 px e não cabe o porquê. O motivo vem do
 *  mod como "o subagente terminar: Revisa o diff"; depois dos dois-pontos é detalhe. */
export function avisoDoCheckpoint(
  fase: FaseComando,
  emCurso: CheckpointEmCurso | null | undefined,
  semSinal = false,
): AvisoDoCheckpoint | null {
  if (fase === 'enviando' || fase === 'entregue') return emUmaLinha('Pedindo ao agente');
  if (fase === 'guardando') return emUmaLinha(LINHA_DA_ETAPA[emCurso?.etapa ?? ''] ?? 'Guardando a conversa');
  if (fase === 'feito') return emUmaLinha('Pronto, ele já retomou', 'feito');
  if (fase === 'esperando') {
    const [, espera, nome] = /^([^:]*)(?::\s*(.*))?$/s.exec(emCurso?.motivo ?? 'a vez') ?? [];
    return {
      titulo: `Esperando ${espera}`,
      detalhe: nome ? `${nome}. Depois ele roda sozinho.` : 'Ele roda sozinho em seguida.',
      marca: 'gira',
      dispensavel: false,
    };
  }
  if (fase === 'falhou') {
    return {
      titulo: 'O checkpoint não rodou',
      detalhe: `A conversa segue como estava. Motivo: ${emCurso?.motivo ?? 'não registrado'}.`,
      marca: 'falhou',
      dispensavel: true,
    };
  }
  if (semSinal) {
    return {
      titulo: 'O agente ainda não respondeu',
      detalhe: 'Se ele está trabalhando, o checkpoint roda no fim. Se está parado, desligue e ligue o agente.',
      marca: 'gira',
      dispensavel: true,
    };
  }
  return null;
}

/**
 * Traduz a recusa do `POST /{slug}/input`. Casa por substring do detail que o
 * `postAgentInput` preserva — frágil de propósito: detail novo cai no caso
 * geral, que continua acionável.
 */
export function diagnosticaComando(erro: unknown, comando: Comando): Impedimento {
  const texto =
    typeof erro === 'string' ? erro : erro instanceof Error ? erro.message : String(erro ?? '');

  if (texto.includes('agent_pane_unavailable')) {
    return {
      resumo: `o terminal do agente não aceitou o ${comando.comando}`,
      saida: 'o pane pode estar fora do CLI — desligue e ligue o agente e tente de novo',
    };
  }
  if (texto.includes('404')) {
    return {
      resumo: 'o agente sumiu da frota',
      saida: 'volte para a lista e abra de novo',
    };
  }
  if (texto.includes('500') || texto.includes('503')) {
    return {
      resumo: `o servidor falhou ao mandar o ${comando.comando}`,
      saida: 'tente de novo; se repetir, é infra — avise o Pavan',
    };
  }
  return {
    resumo: `não consegui mandar o ${comando.comando}`,
    saida: 'nada foi entregue ao agente — tente de novo',
  };
}
