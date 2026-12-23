import Link from 'next/link';

import { ColunaDeEspera, Vaga } from '@/components/shell/esqueleto-de-tela';

export default function Carregando() {
  return (
    <ColunaDeEspera largura="var(--ck-read-narrow)" gap="var(--ck-space-3)">
      <header className="flex flex-col" style={{ gap: 'var(--ck-space-2)', padding: '0 var(--ck-space-3)' }}>
        <Link href="/" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
          ← Cockpit
        </Link>
        <p style={{ fontSize: 'var(--ck-text-lg)', letterSpacing: 'var(--ck-track-title)', color: 'var(--ck-text-primary)' }}>
          Faxina
        </p>
        <p style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>Lendo a faxina…</p>
        <Vaga altura="36px" largura="200px" />
      </header>
      <div className="flex flex-col" style={{ gap: 'var(--ck-space-2)' }}>
        <Vaga altura="160px" />
        <Vaga altura="160px" />
        <Vaga altura="160px" />
      </div>
    </ColunaDeEspera>
  );
}
