'use client';

/**
 * A rolagem do Histórico: o gatilho do próximo lote, a posição da lista entre
 * aberturas e a âncora da leitura quando as mensagens anteriores entram por cima.
 */
import { useEffect, useLayoutEffect, useRef, type RefObject } from 'react';

import { GatilhoDoLote } from './gatilho-do-lote';
import type { LojaDoHistorico } from './loja-do-historico';

/**
 * Pede o próximo lote quando o marcador ENTRA na área (com folga): uma entrada,
 * um lote (`gatilho-do-lote.ts`). Continuar à vista depois do lote não pede
 * outro — a observação de antes do lote está velha. Com `exigeSaida` (a
 * leitura, que abre com o topo à vista), a primeira observação não conta.
 * O observador nasce uma vez por raiz/margem; `pode` e `aoVer` são lidos na
 * hora da entrada, e o marcador que remonta é observado de novo.
 */
export function usaGatilho({
  alvo,
  raiz,
  pode,
  aoVer,
  margem,
  exigeSaida = false,
}: {
  alvo: RefObject<HTMLElement | null>;
  raiz: RefObject<HTMLElement | null>;
  pode: boolean;
  aoVer: () => void;
  margem: string;
  exigeSaida?: boolean;
}) {
  const atual = useRef({ pode, aoVer });
  useLayoutEffect(() => {
    atual.current = { pode, aoVer };
  });
  const gatilho = useRef<GatilhoDoLote | null>(null);
  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return;
    const g = new GatilhoDoLote((aoMudar) => new IntersectionObserver(aoMudar, { root: raiz.current, rootMargin: margem }), () => atual.current, exigeSaida);
    gatilho.current = g;
    g.observa(alvo.current);
    return () => {
      g.solta();
      gatilho.current = null;
    };
  }, [alvo, raiz, margem, exigeSaida]);
  // A marca some (estado 'nada') e volta como outro elemento: observa o novo.
  useEffect(() => {
    gatilho.current?.observa(alvo.current);
  });
}

/**
 * Guarda onde a lista estava (a primeira linha à vista e quanto dela já subiu)
 * por chave, e volta lá quando a chave reaparece com linhas na mão. A âncora é
 * a linha, não o pixel: se o começo foi relido e cresceu, a mesma conversa
 * continua no mesmo lugar da tela. Sem a linha, vale o pixel.
 */
export function usaPosicaoDaLista(raiz: RefObject<HTMLElement | null>, loja: LojaDoHistorico, chave: string, pronta: boolean) {
  const restaurada = useRef<string | null>(null);

  useLayoutEffect(() => {
    const el = raiz.current;
    if (!el || !pronta || restaurada.current === chave) return;
    restaurada.current = chave;
    const p = loja.posicao(chave);
    if (!p) {
      el.scrollTop = 0;
      return;
    }
    const linha = p.ancora ? el.querySelector<HTMLElement>(`[data-conversa="${CSS.escape(p.ancora)}"]`) : null;
    el.scrollTop = linha ? el.scrollTop + (linha.getBoundingClientRect().top - el.getBoundingClientRect().top) - p.deslocamento : p.topo;
  }, [raiz, loja, chave, pronta]);

  useEffect(() => {
    const el = raiz.current;
    if (!el) return;
    let quadro = 0;
    const guarda = () => {
      quadro = 0;
      if (restaurada.current !== chave) return;
      const topo = el.getBoundingClientRect().top;
      const linhas = el.querySelectorAll<HTMLElement>('[data-conversa]');
      let ancora: string | null = null;
      let deslocamento = 0;
      for (const l of linhas) {
        const r = l.getBoundingClientRect();
        if (r.bottom > topo) {
          ancora = l.dataset.conversa ?? null;
          deslocamento = r.top - topo;
          break;
        }
      }
      loja.guardaPosicao(chave, { topo: el.scrollTop, ancora, deslocamento });
    };
    const aoRolar = () => {
      if (!quadro) quadro = requestAnimationFrame(guarda);
    };
    el.addEventListener('scroll', aoRolar, { passive: true });
    // Guarda a cada quadro de rolagem, não na saída: ao desmontar ou trocar de
    // chave o DOM já é outro, e ler ali gravaria a posição errada.
    return () => {
      el.removeEventListener('scroll', aoRolar);
      if (quadro) cancelAnimationFrame(quadro);
    };
  }, [raiz, loja, chave]);
}

/**
 * Mensagens anteriores entram ACIMA do que está sendo lido: a distância até o
 * fim é medida a cada rolagem e, quando chega um lote novo de anteriores
 * (`lotes` cresce), é devolvida — o texto à vista não se mexe, mesmo que a mão
 * tenha rolado enquanto o lote vinha. Releitura (lotes volta a 1) não mexe.
 * A âncora nativa fica desligada no contêiner (`overflow-anchor: none`) para
 * não corrigir duas vezes.
 */
export function usaAncoraAoAntepor(raiz: RefObject<HTMLElement | null>, lotes: number) {
  const distancia = useRef<number | null>(null);
  const antes = useRef(lotes);
  useEffect(() => {
    const el = raiz.current;
    if (!el) return;
    const mede = () => {
      distancia.current = el.scrollHeight - el.scrollTop;
    };
    mede();
    el.addEventListener('scroll', mede, { passive: true });
    return () => el.removeEventListener('scroll', mede);
  }, [raiz]);
  useLayoutEffect(() => {
    const el = raiz.current;
    if (el && antes.current > 0 && lotes > antes.current && distancia.current !== null) el.scrollTop = el.scrollHeight - distancia.current;
    antes.current = lotes;
    if (el) distancia.current = el.scrollHeight - el.scrollTop;
  }, [raiz, lotes]);
}
