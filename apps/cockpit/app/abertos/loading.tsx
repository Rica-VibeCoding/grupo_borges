import Link from 'next/link';

import { ColunaDeEspera, Vaga } from '@/components/shell/esqueleto-de-tela';

export default function Carregando() {
  return (
    <ColunaDeEspera largura="var(--ck-read-narrow)" gap="var(--ck-space-3)">
      <header className="flex flex-col" style={{ gap: 'var(--ck-space-2)', padding: '0 var(--ck-space-3)' }}>
        <Link
          href="/"
          className="inline-flex items-center self-start"
          style={{
            minHeight: 'var(--ck-touch-min)',
            marginBlock: 'calc((var(--ck-touch-min) - 1lh) / -2)',
            fontSize: 'var(--ck-text-xs)',
            color: 'var(--ck-text-secondary)',
          }}
        >
          ← Cockpit
        </Link>
        <h1 style={{ fontSize: 'var(--ck-text-lg)', fontWeight: 400, letterSpacing: 'var(--ck-track-title)', color: 'var(--ck-text-primary)' }}>
          Abertos
        </h1>
        {/* As abas das máquinas: 30px de miolo + 3px de trilho de cada lado. */}
        <Vaga altura="36px" largura="60%" />
      </header>
      <Vaga altura="200px" />
      <Vaga altura="240px" />
    </ColunaDeEspera>
  );
}
