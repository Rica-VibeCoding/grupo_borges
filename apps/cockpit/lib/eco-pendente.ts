'use client';

/**
 * O QUE O RICA ACABOU DE MANDAR, antes de o eco voltar do servidor.
 *
 * A bolha nasce no GESTO: medido no `:3008` em 15/08, com o agente ocioso,
 * passam **18,9 s** entre o Enter e a bolha real chegando pelo stream, contra
 * 0,1 s do campo esvaziando. Dezoito segundos de tela muda são o *"eu mando
 * texto, ela não mostra que recebeu"* que o Rica reporta desde sempre. O feed
 * pinta o texto na hora e o eco depois o substitui pelo real.
 *
 * POR QUE UM STORE DE MÓDULO e não uma prop: o `Composer` e o `FeedDaConversa`
 * são irmãos em `app/agente/[slug]/page.tsx`, que é território do Daniel. Um
 * canal externo liga os dois sem tocar na página.
 *
 * IDENTIDADE DE OBJETO É REQUISITO, não estilo: quem lê é `useSyncExternalStore`,
 * e a doc do React diz nos Caveats para devolver *"a cached last snapshot"*
 * quando nada mudou — devolver array novo a cada leitura dá laço infinito.
 */

import { semEnvelopeDeColagem } from '../components/feed/anexo-imagem.ts';

export type EcoPendente = {
  /** Chave estável da bolha otimista; não colide com as do rollout. */
  id: string;
  texto: string;
  /** Conteúdo que a bolha desenha quando difere do texto usado para casar o
   *  rollout. A imagem usa o envelope visual; a reconciliação usa a legenda. */
  conteudo?: string;
  emMs: number;
  /** Quanto esta pendência pode viver — ver `PRAZO_CC_MS`. */
  prazoMs: number;
  incerta?: true;
  aguardandoRede?: boolean;
};

export type MensagemReal = {
  texto: string;
  criadoEmMs: number;
};

/**
 * Teto de vida da bolha otimista.
 *
 * Sem eco, a entrega fica incerta e a prévia deixa de segurar a fila.
 *
 * 45 s são 2,4× o eco real medido em 15/08 (18,9 s), com a mesma folga
 * proporcional que os 12 s originais tinham sobre a amostra em que foram
 * calibrados. Passou disso, alguma coisa aconteceu, e é hora de falar.
 */
export const PRAZO_CC_MS = 45_000;

const porAgente = new Map<string, readonly EcoPendente[]>();
const prazos = new Map<string, { timer: ReturnType<typeof setTimeout>; aoVencer?: () => void }>();
const ouvintes = new Map<string, Set<() => void>>();

/** Uma instância só para todo agente sem pendência: `[]` novo a cada leitura
 *  quebraria a identidade que o `useSyncExternalStore` exige. */
const VAZIO: readonly EcoPendente[] = Object.freeze([]);

let contador = 0;

function conferePrazos(): void {
  if (document.visibilityState !== 'visible') return;
  for (const slug of porAgente.keys()) reconciliaPendentes(slug, []);
}

function cancelaPrazo(id: string): void {
  const prazo = prazos.get(id);
  if (!prazo) return;
  clearTimeout(prazo.timer);
  prazos.delete(id);
  if (!prazos.size && typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', conferePrazos);
    globalThis.removeEventListener?.('pageshow', conferePrazos);
  }
}

/** O controle acompanha só a prévia desta tentativa. */
export function aoVencerEco(id: string, fn: () => void): () => void {
  const prazo = prazos.get(id);
  if (!prazo) return () => {};
  prazo.aoVencer = fn;
  return () => { delete prazo.aoVencer; };
}

function avisa(slug: string): void {
  for (const fn of ouvintes.get(slug) ?? []) fn();
}

function grava(slug: string, lista: readonly EcoPendente[]): void {
  if (lista.length === 0) porAgente.delete(slug);
  else porAgente.set(slug, lista);
  avisa(slug);
}

/** Chamado no instante do despacho, não na resposta do POST. Devolve o id da
 *  pendência criada — quem despacha guarda para descartá-la se o POST provar
 *  que não saiu (ver `descartaEcoPendente`). `null` quando o texto era só
 *  espaço: não há pendência para descartar depois. */
export function registraEcoPendente(
  slug: string,
  texto: string,
  prazoMs: number = PRAZO_CC_MS,
  conteudo?: string,
): string | null {
  const corpo = texto.trim();
  if (!corpo) return null;
  contador += 1;
  const id = `eco-${contador}`;
  const atual = porAgente.get(slug) ?? [];
  const emMs = Date.now();
  agendaPrazo(slug, id, emMs + prazoMs);
  grava(slug, [...atual, { id, texto: corpo, emMs, prazoMs, ...(conteudo ? { conteudo } : {}) }]);
  return id;
}

function agendaPrazo(slug: string, id: string, limite: number): void {
  if (!prazos.size && typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', conferePrazos);
    globalThis.addEventListener?.('pageshow', conferePrazos);
  }
  function conferir() {
    const prazo = prazos.get(id);
    if (!prazo) return;
    const restante = limite - Date.now();
    if (restante <= 0) return reconciliaPendentes(slug, []);
    prazo.timer = setTimeout(conferir, restante);
    prazo.timer.unref?.();
  }
  const timer = setTimeout(conferir, limite - Date.now());
  timer.unref?.();
  prazos.set(id, { timer });
}

/**
 * Desfaz uma pendência ANTES da entrega — o POST provou que não saiu daqui
 * (erro HTTP real, fase `falhou` em `envio.ts`). Sem isto a bolha otimista
 * fica pintando "enviado" no feed até o prazo estourar enquanto a faixa do
 * composer já diz que falhou — duas vozes contraditórias na mesma tela
 * (achado [2] da auditoria, 09/08).
 *
 * Por id, não por texto: um reenvio do mesmo texto cria uma segunda
 * pendência, e só a que falhou pode sair — a outra continua esperando o eco
 * normalmente.
 */
export function descartaEcoPendente(slug: string, id: string): void {
  const atual = porAgente.get(slug);
  if (!atual) return;
  const sobrando = atual.filter((p) => p.id !== id);
  if (sobrando.length === atual.length) return;
  cancelaPrazo(id);
  grava(slug, sobrando);
}

/** Pausa o prazo do eco até haver rede. A data do gesto continua sendo a
 *  fronteira para um eco tardio, mesmo depois de recarregar. */
export function esperaRedeNoEco(slug: string, previa: EcoPendente, espera: boolean): EcoPendente {
  cancelaPrazo(previa.id);
  const prazoMs = Date.now() - previa.emMs + PRAZO_CC_MS;
  const nova = { ...previa, aguardandoRede: espera, incerta: undefined, prazoMs };
  if (!espera) agendaPrazo(slug, previa.id, previa.emMs + prazoMs);
  const lista = lePrevias(slug);
  grava(slug, lista.some(p => p.id === previa.id)
    ? lista.map(p => p.id === previa.id ? nova : p) : [...lista, nova]);
  return nova;
}

export function marcaEcoIncerto(slug: string, id: string): void {
  const lista = porAgente.get(slug);
  if (!lista?.some(p => p.id === id && !p.incerta)) return;
  grava(slug, lista.map(p => p.id === id ? { ...p, incerta: true } : p));
}

/** Inclui os avisos de entrega incerta até o recibo, eco tardio ou expiração. */
export function lePrevias(slug: string): readonly EcoPendente[] {
  return porAgente.get(slug) ?? VAZIO;
}

export function lePendentes(slug: string): readonly EcoPendente[] {
  const lista = lePrevias(slug);
  return lista.some(p => p.incerta) ? lista.filter(p => !p.incerta) : lista;
}

export function temPendencia(slug: string): boolean {
  return lePrevias(slug).some(p => !p.incerta);
}

export function assinaPendentes(slug: string, fn: () => void): () => void {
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

/**
 * A bolha otimista não tem o id que o servidor criará, então a reconciliação
 * usa texto + ordem temporal. Só mensagens reais posteriores ao gesto
 * participam: sem essa fronteira, uma legenda repetida encontra a ocorrência
 * antiga no histórico e a prévia nova some até o próximo eco.
 */
export function ecosRecebidos(atual: readonly EcoPendente[], mensagensReais: readonly MensagemReal[]) {
  const entregues = new Set<string>();
  if (!atual.length) return entregues;
  const disponiveis = new Map<string, number[]>();
  for (const mensagem of mensagensReais) {
    // Texto longo chega ao CC como colagem e o eco volta embrulhado em
    // `<pasted_content>`: sem desembrulhar, a bolha otimista nunca casa e a
    // fala aparece duas vezes (print do Rica, 02/10).
    const chave = semEnvelopeDeColagem(mensagem.texto).trim();
    const tempos = disponiveis.get(chave) ?? [];
    tempos.push(mensagem.criadoEmMs);
    disponiveis.set(chave, tempos);
  }
  for (const tempos of disponiveis.values()) tempos.sort((a, b) => a - b);

  const cursores = new Map<string, number>();
  for (const p of atual) {
    const tempos = disponiveis.get(p.texto) ?? [];
    let cursor = cursores.get(p.texto) ?? 0;
    while (cursor < tempos.length && tempos[cursor]! < p.emMs) cursor += 1;
    if (cursor < tempos.length) {
      cursores.set(p.texto, cursor + 1);
      entregues.add(p.id);
    }
  }
  return entregues;
}

export function reconciliaPendentes(slug: string, mensagensReais: readonly MensagemReal[]): void {
  aplicaEcos(slug, ecosRecebidos(lePrevias(slug), mensagensReais));
}

export function aplicaEcos(slug: string, entregues: ReadonlySet<string>): void {
  const atual = lePrevias(slug);
  if (!atual.length) return;
  const agora = Date.now();
  const expirados: Array<() => void> = [];
  const sobrando: EcoPendente[] = [];
  for (const p of atual) {
    if (entregues.has(p.id)) {
      cancelaPrazo(p.id);
    } else if (p.aguardandoRede || agora - p.emMs < p.prazoMs) {
      sobrando.push(p);
    } else {
      const venceu = prazos.get(p.id)?.aoVencer;
      cancelaPrazo(p.id);
      if (venceu && !p.incerta) {
        // Mais uma janela para o recibo tardio, sem mudar a data do gesto.
        const prazoMs = p.prazoMs + PRAZO_CC_MS;
        if (agora < p.emMs + prazoMs) {
          sobrando.push({ ...p, prazoMs, incerta: true });
          agendaPrazo(slug, p.id, p.emMs + prazoMs);
        }
        expirados.push(venceu);
      }
    }
  }

  // Mesmo array quando nada saiu: sem isto, toda reconciliação notificaria os
  // assinantes e o feed remontaria à toa.
  if (!expirados.length && sobrando.length === atual.length) return;
  grava(slug, sobrando);
  for (const venceu of expirados) venceu();
  for (const { texto, id } of atual) {
    if (!entregues.has(id)) continue;
    for (const fn of entregas.get(slug) ?? []) fn(texto, id);
  }
}

/** Recibo do feed para confirmar a prévia mesmo sem resposta do POST. */
type Recibo = (texto: string, id: string) => void;
const entregas = new Map<string, Set<Recibo>>();

export function assinaEntrega(slug: string, fn: Recibo): () => void {
  let conjunto = entregas.get(slug);
  if (!conjunto) {
    conjunto = new Set();
    entregas.set(slug, conjunto);
  }
  conjunto.add(fn);
  return () => {
    conjunto.delete(fn);
    if (conjunto.size === 0) entregas.delete(slug);
  };
}

/** Só para teste. */
export function limpaEcoPendente(): void {
  for (const id of prazos.keys()) cancelaPrazo(id);
  porAgente.clear();
  ouvintes.clear();
  entregas.clear();
}
