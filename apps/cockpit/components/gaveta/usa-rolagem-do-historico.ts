'use client';

/**
 * A rolagem do Histórico: o gatilho do próximo lote, a posição da lista entre
 * aberturas e a âncora da leitura quando as mensagens anteriores entram por cima.
 */
import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react';

import type { LojaDoHistorico } from './loja-do-historico';

/**
 * Chama `aoVer` quando o marcador entra na área (com folga) e pode carregar.
 * Continua visível depois do lote (lista curta, página só de repetidas)? Pede
 * outro, até o fim. Com `exigeSaida` (a leitura, que abre com o topo à vista),
 * cada lote exige que o marcador tenha saído e voltado: só a mão que sobe pede.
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
  const [visivel, setVisivel] = useState(false);
  const saiu = useRef(!exigeSaida);
  useEffect(() => {
    const el = alvo.current;
    if (!el || typeof IntersectionObserver === 'undefined') return;
    const observador = new IntersectionObserver(
      ([e]) => {
        if (!e.isIntersecting) saiu.current = true;
        setVisivel(e.isIntersecting && saiu.current);
      },
      { root: raiz.current, rootMargin: margem },
    );
    observador.observe(el);
    return () => observador.disconnect();
  }, [alvo, raiz, margem, pode]);
  useEffect(() => {
    if (!visivel || !pode) return;
    if (exigeSaida) {
      saiu.current = false;
      setVisivel(false);
    }
    aoVer();
  }, [visivel, pode, aoVer, exigeSaida]);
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
