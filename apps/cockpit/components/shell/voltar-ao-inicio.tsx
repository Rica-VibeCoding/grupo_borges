'use client';

/**
 * O "← Início" do chat. A raiz é dinâmica e não tem `loading.tsx` (de
 * propósito), então a tela só muda quando o servidor responde: quem diz que o
 * toque pegou é o próprio link, pelo `useLinkStatus`.
 */
import Link, { useLinkStatus } from 'next/link';

function Rotulo() {
  const { pending } = useLinkStatus();
  return (
    <span
      className="inline-flex items-center self-stretch"
      style={{
        padding: '0 var(--ck-space-3)',
        borderRadius: 'var(--ck-radius-pill)',
        background: pending ? 'var(--ck-overlay-pressed)' : undefined,
        color: pending ? 'var(--ck-text-primary)' : undefined,
      }}
    >
      {pending ? 'Abrindo…' : '← Início'}
    </span>
  );
}

export function VoltarAoInicio() {
  return (
    <Link
      href="/"
      className="inline-flex items-center self-start"
      style={{
        minHeight: 'var(--ck-touch-min)',
        margin: 'var(--ck-space-2) var(--ck-space-3) 0',
        fontSize: 'var(--ck-text-sm)',
        color: 'var(--ck-text-secondary)',
      }}
    >
      <Rotulo />
    </Link>
  );
}
