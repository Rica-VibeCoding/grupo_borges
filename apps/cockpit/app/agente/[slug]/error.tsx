'use client';

/**
 * A tela do agente não montou no servidor. Com a pré-carga, a falha pode ser de
 * minutos atrás: tenta de novo sozinha e pelo botão (refaz o pedido e joga fora
 * o guardado), sempre conferindo antes se a API responde (`nova-tentativa.ts`).
 */
import { useParams } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';

import { apiResponde, criaTentativas } from '@/components/shell/nova-tentativa';

export default function ErroDoAgente({ unstable_retry }: { unstable_retry: () => void }) {
  const { slug } = useParams<{ slug: string }>();
  const [tentando, setTentando] = useState(false);
  const tentativas = useRef<ReturnType<typeof criaTentativas> | null>(null);

  useEffect(() => {
    const atual = criaTentativas({
      slug,
      responde: () => apiResponde(slug),
      refaz: unstable_retry,
      escondida: () => document.hidden,
      aoTentar: setTentando,
    });
    tentativas.current = atual;
    document.addEventListener('visibilitychange', atual.visibilidade);
    atual.liga();
    return () => {
      document.removeEventListener('visibilitychange', atual.visibilidade);
      atual.desliga();
    };
  }, [slug, unstable_retry]);

  return (
    <div role="alert" className="flex flex-1 flex-col items-center justify-center" style={{ gap: 'var(--ck-space-3)', padding: 'var(--ck-space-4)' }}>
      <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>não consegui abrir este agente</p>
      <button
        type="button"
        onClick={() => tentativas.current?.tentaAgora()}
        disabled={tentando}
        aria-busy={tentando}
        className="ck-veil"
        style={{ minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-4)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}
      >
        {tentando ? 'Tentando…' : 'Tentar de novo'}
      </button>
    </div>
  );
}
