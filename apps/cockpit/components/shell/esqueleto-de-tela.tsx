/**
 * O esqueleto das telas de `palco="mesa"` (Abertos, Faxina, Aprendizado): o que
 * o `loading.tsx` de cada uma desenha no toque, enquanto o servidor não
 * responde. A casca, a coluna e o respiro são os mesmos da página pronta.
 */
import { AppShell } from './app-shell';

export function ColunaDeEspera({ largura, gap, children }: { largura: string; gap: string; children: React.ReactNode }) {
  return (
    <AppShell palco="mesa">
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div
          aria-busy
          className="mx-auto flex w-full flex-col"
          style={{
            maxWidth: largura,
            gap,
            paddingTop: 'calc(var(--ck-space-4) + var(--ck-safe-top))',
            paddingRight: 'calc(var(--ck-space-2) + var(--ck-safe-right))',
            paddingBottom: 'calc(var(--ck-space-6) + var(--ck-safe-bottom))',
            paddingLeft: 'calc(var(--ck-space-2) + var(--ck-safe-left))',
          }}
        >
          {children}
          <span role="status" className="sr-only">Carregando…</span>
        </div>
      </div>
    </AppShell>
  );
}

/** Lugar reservado de um bloco que ainda não chegou. */
export function Vaga({ altura, largura = '100%' }: { altura: string; largura?: string }) {
  return (
    <div
      aria-hidden
      className="shrink-0"
      style={{ height: altura, width: largura, borderRadius: 'var(--ck-radius-frame)', background: 'var(--ck-surface-composer)' }}
    />
  );
}
