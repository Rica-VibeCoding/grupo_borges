import Link from 'next/link';

import { ColunaDeEspera, Vaga } from '@/components/shell/esqueleto-de-tela';

export default function Carregando() {
  return (
    <ColunaDeEspera largura="var(--ck-read-mid)" gap="var(--ck-space-4)">
      <header className="flex flex-col" style={{ gap: 'var(--ck-space-2)', padding: '0 var(--ck-space-3)' }}>
        <Link
          href="/"
          className="ck-foco-fio inline-flex items-center self-start"
          style={{ minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-1)', margin: '0 calc(-1 * var(--ck-space-1))', borderRadius: 'var(--ck-radius-frame)', fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}
        >
          ← Cockpit
        </Link>
        <h1
          className="text-balance"
          style={{ fontSize: 'var(--ck-text-lg)', letterSpacing: 'var(--ck-track-title)', color: 'var(--ck-text-primary)' }}
        >
          O que a frota aprendeu
        </h1>
        <p style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>Lendo o aprendizado…</p>
      </header>
      {/* As duas fileiras de filtros (tipo e agente). */}
      <div className="flex flex-col" style={{ gap: 'var(--ck-space-2)', padding: '0 var(--ck-space-3)' }}>
        <Vaga altura="var(--ck-touch-min)" largura="80%" />
        <Vaga altura="var(--ck-touch-min)" />
      </div>
      <Vaga altura="96px" />
      <Vaga altura="96px" />
      <Vaga altura="96px" />
    </ColunaDeEspera>
  );
}
