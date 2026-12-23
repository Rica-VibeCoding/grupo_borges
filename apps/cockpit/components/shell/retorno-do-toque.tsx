'use client';

/**
 * O retorno no próprio link tocado: enquanto a tela nova não chega, ele fica no
 * estado pressionado. Vai DENTRO de um `<Link>` com `relative` — o
 * `useLinkStatus` só enxerga o link de que é filho —, fora do fluxo, sem mudar
 * o tamanho dele nem empurrar vizinho.
 */
import { useLinkStatus } from 'next/link';

export function RetornoDoToque({ folga = false }: {
  /** Link de texto puro: o véu passa um pouco das letras, em pílula. */
  folga?: boolean;
}) {
  const { pending } = useLinkStatus();
  if (!pending) return null;
  return (
    <span
      aria-hidden
      className="pointer-events-none absolute"
      style={{
        inset: folga ? '0 calc(-1 * var(--ck-space-2))' : 0,
        borderRadius: folga ? 'var(--ck-radius-pill)' : 'inherit',
        background: 'var(--ck-overlay-navegando)',
      }}
    />
  );
}
