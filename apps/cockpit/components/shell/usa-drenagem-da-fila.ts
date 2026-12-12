'use client';

/**
 * A fila andando: o efeito que despacha o próximo item quando a espera muda de
 * estado. O envio troca o item por uma cópia antes de abrir o POST.
 */
import { useEffect, useEffectEvent } from 'react';
import type { EstadoCompact } from '../../lib/compact';
import type { FaseEnvio } from '../../lib/envio';
import {
  proximoDaFila,
  reagiuAsFases,
  type ItemDaFila,
  type EstadoDaFila,
} from './fila-de-envio';

export function usaDrenagemDaFila({
  fila,
  setFila,
  estadoCompact,
  faseLocal,
  enviar,
}: {
  fila: EstadoDaFila;
  setFila: (fila: EstadoDaFila) => void;
  estadoCompact: EstadoCompact;
  faseLocal: FaseEnvio;
  enviar: (item: ItemDaFila) => Promise<boolean>;
}): void {
  /**
   * A FILA ANDANDO. Effect Event porque o despacho precisa LER a fila sem
   * DEPENDER dela como reação: o que dispara é a espera mudando de estado.
   *
   * A guarda de `ref` que se costuma escrever aqui não serviria — a doc do
   * React nomeia esse recurso como "a common pitfall" e diz com todas as letras
   * que ele "doesn't fix the bug", só esconde o duplo disparo do StrictMode em
   * desenvolvimento.
   *
   * `reagiuAsFases` devolve o MESMO objeto quando nada muda, então o `setFila`
   * de um tick sem novidade não re-renderiza e o efeito não gira em falso.
   */
  const drenarFila = useEffectEvent(() => {
    const fases = { compact: estadoCompact.fase, envio: faseLocal };
    const atualizado = reagiuAsFases(fila, fases);
    const proximo = proximoDaFila(atualizado, fases);
    if (atualizado !== fila) setFila(atualizado);
    if (!proximo) return;
    // O próprio despacho troca o item por uma cópia incerta numa só gravação.
    // Se a porta não liberar, ele ainda está na fila.
    void enviar(proximo).then((saiu) => {
      if (!saiu) setFila({ ...atualizado, pausa: 'envio-falhou' });
    });
  });

  // A fila entra nas dependências de propósito, e não é ela que dispara o
  // despacho: é ela que faz a DRENAGEM CONTINUAR. Cada item que sai encolhe a
  // fila, o efeito roda de novo e o seguinte espera o eco do anterior — a
  // serialização sai da porta (`envio-em-voo`), não de um laço aqui. É também o
  // que faz o botão "enviar mesmo assim" despachar sem um caminho próprio: ele
  // só apaga a pausa.
  useEffect(() => {
    drenarFila();
  }, [estadoCompact.fase, faseLocal, fila]);
}
