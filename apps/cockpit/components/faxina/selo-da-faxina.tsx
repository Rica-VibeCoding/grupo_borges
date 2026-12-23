'use client';

/**
 * Quantos itens da faxina esperam. Relê ao montar: a raiz chega pré-carregada
 * pelo "← Início", e o número do servidor pode ser de antes da última decisão.
 */
import { useEffect, useState } from 'react';

import { Badge } from '@/components/ui/badge';
import { fetchFaxina } from '@/lib/faxina';

export function SeloDaFaxina({ doServidor }: { doServidor: number | null }) {
  const [pendentes, setPendentes] = useState(doServidor);

  useEffect(() => {
    let vivo = true;
    fetchFaxina('pendente')
      .then((lista) => vivo && setPendentes(lista.resumo.pendentes))
      .catch(() => undefined);
    return () => {
      vivo = false;
    };
  }, []);

  return pendentes ? (
    <Badge className="ck-tabular px-1.5" style={{ background: 'var(--ck-atalho-fg)', color: 'var(--ck-surface-nav)' }}>
      {pendentes}
    </Badge>
  ) : null;
}
