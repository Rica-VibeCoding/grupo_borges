'use client';

/**
 * A tela do agente não montou no servidor. Com a pré-carga, a falha pode ser de
 * minutos atrás: tenta de novo sozinha (refaz o pedido e joga fora o guardado).
 */
import { useEffect } from 'react';

import { podeTentarSozinho } from '@/components/shell/nova-tentativa';

export default function ErroDoAgente({ unstable_retry }: { unstable_retry: () => void }) {
  useEffect(() => {
    if (podeTentarSozinho(Date.now())) unstable_retry();
  }, [unstable_retry]);

  return (
    <div role="alert" className="flex flex-1 flex-col items-center justify-center" style={{ gap: 'var(--ck-space-3)', padding: 'var(--ck-space-4)' }}>
      <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>não consegui abrir este agente</p>
      <button
        type="button"
        onClick={() => unstable_retry()}
        className="ck-veil"
        style={{ minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-4)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}
      >
        Tentar de novo
      </button>
    </div>
  );
}
