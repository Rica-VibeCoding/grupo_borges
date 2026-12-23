import Link from 'next/link';
import type { ReactNode } from 'react';

import { RetornoDoToque } from '@/components/shell/retorno-do-toque';
import { Badge } from '@/components/ui/badge';

// A fileira de telas da raiz. Nasceu com a Faxina (23/09) e é lista de
// propósito: tela nova entra como mais um item, lado a lado, sem redesenho.
// Uma linha só, em colunas iguais (pedido do Rica, 06/12): a 390 px os três
// cabem; mais estreito, o rótulo corta com reticências em vez de quebrar.
// Verde claro a pedido do Rica; a cor mora nos tokens `--ck-atalho-*`.

export type AtalhoDeTela = {
  href: string;
  rotulo: string;
  icone: ReactNode;
  /** Quanto espera por ele. Zero ou ausente não mostra selo. */
  contagem?: number | null;
  /** Selo vivo, de componente cliente — no lugar da contagem do servidor. */
  selo?: ReactNode;
  /** `false` para tela pouco usada: sem pré-carga quando o atalho aparece. */
  prefetch?: boolean;
};

export function AtalhosDeTelas({ atalhos }: { atalhos: AtalhoDeTela[] }) {
  if (atalhos.length === 0) return null;
  return (
    <nav
      aria-label="Telas"
      className="grid"
      style={{ gap: 'var(--ck-space-2)', gridTemplateColumns: `repeat(${atalhos.length}, minmax(0, 1fr))` }}
    >
      {atalhos.map((atalho) => (
        <Link
          key={atalho.href}
          href={atalho.href}
          prefetch={atalho.prefetch === false ? false : undefined}
          className="ck-atalho relative flex min-w-0 items-center justify-center"
          style={{
            gap: 'calc(var(--ck-space-1) * 1.5)',
            minHeight: 'var(--ck-touch-min)',
            padding: '0 var(--ck-space-2)',
            borderRadius: 'var(--ck-radius-pill)',
            border: '1px solid var(--ck-atalho-borda)',
            color: 'var(--ck-atalho-fg)',
            fontSize: 'var(--ck-text-sm)',
          }}
        >
          <span className="flex shrink-0">{atalho.icone}</span>
          <span className="min-w-0 truncate">{atalho.rotulo}</span>
          {atalho.selo ?? null}
          {atalho.contagem ? (
            <Badge
              className="ck-tabular px-1.5"
              style={{ background: 'var(--ck-atalho-fg)', color: 'var(--ck-surface-nav)' }}
            >
              {atalho.contagem}
            </Badge>
          ) : null}
          <RetornoDoToque />
        </Link>
      ))}
    </nav>
  );
}
