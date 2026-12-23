'use client';

/**
 * O servidor entregou o inventário anterior enquanto varre o novo: a tela espera
 * a varredura e relê uma vez, sem mover o que está sendo lido.
 */
import { useRouter } from 'next/navigation';
import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';

import { esperaVarredura, type Filtros, type ListaAprendizado, type NoAprendizado } from '@/lib/aprendizado';

/** Devolve o que chamar antes de trocar a lista: marca a linha que está à vista. */
export function usaReleitura(inicial: ListaAprendizado, filtros: Filtros, itens: NoAprendizado[]): () => void {
  const router = useRouter();
  const relida = useRef(false);
  const marca = useRef<{ linha: Element; topo: number } | null>(null);
  const { agente, tipo } = filtros;

  useEffect(() => {
    if (!inicial.revalidando || relida.current) return;
    let vivo = true;
    esperaVarredura({ agente, tipo })
      .then(() => {
        if (!vivo) return;
        relida.current = true;
        router.refresh();
      })
      .catch(() => {}); // fica o que está na tela
    return () => {
      vivo = false;
    };
  }, [inicial.revalidando, agente, tipo, router]);

  useLayoutEffect(() => {
    const antes = marca.current;
    marca.current = null;
    if (!antes?.linha.isConnected) return;
    // Onde o navegador já ancora a rolagem sozinho, a diferença é zero.
    const andou = antes.linha.getBoundingClientRect().top - antes.topo;
    const rolagem = antes.linha.closest('.overflow-y-auto');
    if (andou && rolagem) rolagem.scrollTop += andou;
  }, [itens]);

  return useCallback(() => {
    const linha = [...document.querySelectorAll('[data-no]')].find((li) => li.getBoundingClientRect().top >= 0);
    const rolagem = linha?.closest('.overflow-y-auto');
    // No topo, o que chega novo deve aparecer.
    marca.current = linha && rolagem && rolagem.scrollTop > 0 ? { linha, topo: linha.getBoundingClientRect().top } : null;
  }, []);
}
