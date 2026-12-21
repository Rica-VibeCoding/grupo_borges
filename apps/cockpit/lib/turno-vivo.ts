'use client';

import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { efeitoNaCorrida } from './spike/corrida-em-voo.ts';

/**
 * O AGENTE ESTÁ NO MEIO DE UM TURNO? — a resposta que o feed já tem e o
 * composer não tinha.
 *
 * O `■` nasceu lendo `lifecycle_status` da frota, e essa escolha está medida
 * como errada: em 15/08, no `:3008`, mandei uma mensagem para um agente Claude
 * Code OCIOSO e **o botão não apareceu na tela em 100 segundos** — o freio
 * simplesmente não existia durante todo o turno.
 *
 * Ressalva honesta sobre a CAUSA, porque errei a primeira apuração: eu tinha
 * concluído que o `lifecycle_status` não acendia, e a função que "provou" isso
 * lia `/api/fleet` como lista quando a rota devolve `{agents: [...]}` — o
 * `except` engolia o erro e devolvia `null` em toda amostra. Com o parser certo
 * ele acende. O campo não é morto; é alimentado por hook (`routers/hooks.py`) e
 * por vigia de JSONL, e chega no tempo do PAINEL, não no tempo do gesto. Para
 * uma leitura de card isso basta; para um botão que precisa existir no instante
 * em que a pessoa quer usá-lo, não.
 *
 * A fonte certa estava na mesma tela o tempo inteiro: o `isRunning` do stream,
 * que é o que acende o "Pensando há 7 s" da linha viva. Se a tela afirma que o
 * agente está pensando, o botão de parar TEM de estar lá — a alternativa é a
 * tela dizer duas coisas diferentes sobre o mesmo instante.
 *
 * POR QUE UM STORE DE MÓDULO e não uma prop: `Composer` e `FeedDaConversa` são
 * irmãos em `app/agente/[slug]/page.tsx`. Quem sabe do `isRunning` é o feed
 * (é ele que abre o SSE); quem precisa saber é o composer. Abrir uma segunda
 * conexão SSE só para ler um booleano seria pagar o stream duas vezes — o
 * mesmo raciocínio, e o mesmo padrão, de `lib/eco-pendente.ts`.
 *
 * IDENTIDADE DE SNAPSHOT é requisito: quem lê é `useSyncExternalStore`, e a doc
 * do React exige devolver o mesmo valor enquanto nada muda.
 */

/** A régua do turno em voo, uma só para todos os consumidores do feed: o
 *  `isRunning` do stream com o prazo da linha viva (`vencida`, turno que morre
 *  sem despedida não escreve o fim) e o desligamento visto pela frota. Quem lê
 *  o `isRunning` cru fica girando para sempre depois de um limite de uso. */
export function turnoVivoDe({
  isRunning,
  vencida,
  statusDaFrota,
  turno,
}: {
  turno?: Turno;
  isRunning: boolean;
  vencida: boolean;
  statusDaFrota: string | null | undefined;
}): boolean {
  return isRunning && turno?.vivo !== false && !vencida && statusDaFrota !== 'offline';
}

type Turno = Readonly<{ vivo: boolean | undefined; chave: symbol; expirou: boolean }>;
type Registro = { id: number; idFeed?: number; sessao?: string; turno: Turno };
const porAgente = new Map<string, Registro>();
const ouvintes = new Map<string, Set<() => void>>();

export function leTurno(slug: string) {
  return porAgente.get(slug)?.turno;
}

// Reserva a identidade antes do import. A primeira leitura do feed a conserva,
// mas um novo início, troca de sessão ou desmontagem a invalida.
export function reservaTurno(slug: string) {
  if (!leTurno(slug)) publicaTurnoVivo(slug, undefined);
  return leTurno(slug)!.chave;
}

// Os dois SSE usam task_events.id. O cursor avança inclusive quando a
// identidade e o snapshot público continuam iguais (ferramentas, tokens).
export function publicaTurnoVivo(
  slug: string, vivo: boolean | undefined, id = 0, sessao?: string, inicio = false, expirou = false,
): void {
  const antes = porAgente.get(slug);
  // O realce da frota continua independente fora do chat aberto.
  if (sessao === undefined && id && (!antes || id <= antes.id)) return;
  const troca = sessao && antes?.sessao && sessao !== antes.sessao;
  // O vencimento vale para a mensagem ainda em curso, mesmo após um
  // PreToolUse. Só eventos avançam o cursor. Um início novo limpa idFeed.
  const venceAtual = expirou && antes?.turno.vivo && antes.idFeed === id;
  if (antes && !troca && id < antes.id && !venceAtual) {
    if (sessao && !antes.sessao) porAgente.set(slug, { ...antes, sessao });
    return;
  }
  const novo = !antes || troca || inicio || (vivo && antes.turno.vivo === false);
  const chave = novo ? Symbol(slug) : antes.turno.chave;
  const turno = !novo && antes.turno.vivo === vivo && antes.turno.expirou === expirou
    ? antes.turno : { vivo, chave, expirou };
  const idFeed = sessao !== undefined ? id : novo ? undefined : antes.idFeed;
  const cursor = antes && !troca ? Math.max(antes.id, id) : id;
  porAgente.set(slug, { id: cursor, idFeed, sessao: sessao ?? antes?.sessao, turno });
  if (turno !== antes?.turno) for (const fn of ouvintes.get(slug) ?? []) fn();
}

export function publicaFeed(slug: string, sessao: string, mensagens: MessagePayload[], vivo: boolean) {
  const ultima = mensagens.findLast((m) => efeitoNaCorrida(m) !== null);
  const antes = porAgente.get(slug);
  const expirou = !vivo && !!ultima && efeitoNaCorrida(ultima) === true;
  let inicio = false;
  // A projeção pode chegar antes do feed. Só o feed distingue um novo
  // pedido de um tool_result. Um fim no mesmo lote também separa turnos.
  const anterior = antes?.idFeed;
  if (vivo && antes?.turno.vivo && anterior && ultima && ultima.id > anterior) {
    for (let i = mensagens.length - 1; i >= 0 && mensagens[i].id > anterior; i--) {
      const m = mensagens[i];
      const efeito = efeitoNaCorrida(m);
      const conteudo = m.message?.content;
      const pedido = m.message?.role === 'user' &&
        (typeof conteudo === 'string' || !conteudo?.some((p) => p.type === 'tool_result'));
      if (efeito === false || (efeito && pedido)) { inicio = true; break; }
    }
  }
  publicaTurnoVivo(slug, ultima && vivo, ultima?.id, sessao, inicio, expirou);
}

export function esqueceTurno(slug: string) {
  if (porAgente.delete(slug)) for (const fn of ouvintes.get(slug) ?? []) fn();
}

export function leTurnoVivo(slug: string): boolean {
  return leTurno(slug)?.vivo ?? false;
}

export function assinaTurnoVivo(slug: string, fn: () => void): () => void {
  let conjunto = ouvintes.get(slug);
  if (!conjunto) {
    conjunto = new Set();
    ouvintes.set(slug, conjunto);
  }
  conjunto.add(fn);
  return () => {
    conjunto.delete(fn);
    if (conjunto.size === 0) ouvintes.delete(slug);
  };
}

/** Só para teste. */
export function limpaTurnoVivo(): void {
  porAgente.clear();
  ouvintes.clear();
}
