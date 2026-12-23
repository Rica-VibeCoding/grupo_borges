'use client';

/**
 * As abas da tela Abertos. Trocar de aba só muda o `?m=` — o `loading.tsx` não
 * reaparece —, então a aba tocada acende no toque (`useOptimistic`), como a
 * linha da tropa, e a URL alcança a tela atrás.
 */
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useOptimistic, useTransition } from 'react';

import { cliqueSimples } from '@/components/shell/contexto-da-superficie';
import { MIOLO_ACESO, MIOLO_DA_PASTILHA, TRILHO_DA_PASTILHA } from '@/components/shell/pastilha-do-chrome';

export function AbasDasMaquinas({ abas, atual }: { abas: { id: string; nome: string }[]; atual: string | undefined }) {
  const router = useRouter();
  const [acesa, acende] = useOptimistic(atual);
  const [, transicao] = useTransition();

  return (
    <nav aria-label="Escolher máquina" className="flex self-start" style={{ ...TRILHO_DA_PASTILHA, gap: '2px' }}>
      {abas.map((m) => {
        const href = `/abertos?m=${encodeURIComponent(m.id)}`;
        return (
          <Link
            key={m.id}
            href={href}
            onClick={(e) => {
              if (!cliqueSimples(e)) return;
              e.preventDefault();
              transicao(() => {
                acende(m.id);
                router.push(href);
              });
            }}
            aria-current={m.id === acesa ? 'page' : undefined}
            className="flex items-center"
            style={{
              ...MIOLO_DA_PASTILHA,
              background: m.id === acesa ? MIOLO_ACESO : 'transparent',
              color: m.id === acesa ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)',
            }}
          >
            {m.nome}
          </Link>
        );
      })}
    </nav>
  );
}
