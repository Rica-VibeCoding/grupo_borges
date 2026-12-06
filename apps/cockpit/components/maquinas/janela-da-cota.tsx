/**
 * Uma linha de cota (rótulo, barra, número, volta), dentro da grade do bloco
 * pelo subgrid — as barras começam e terminam juntas. Serve à conta Claude e aos
 * provedores (DeepSeek, Codex) do mesmo cartão.
 *
 * Dono: Daniel (pele).
 */
import { corDaCota } from '@/components/shell/cota';
import type { JanelaDaConta } from '@/lib/maquinas';

/**
 * A grade das linhas de cota. Altura fixa de duas linhas (Rica, 06/12): conta
 * Claude, DeepSeek e Codex têm a mesma altura, e trocar de aba não pula o cartão.
 */
export const GRADE_DAS_JANELAS = {
  gridTemplateColumns: '5ch minmax(0, 1fr) 4ch auto',
  gridAutoRows: '1rem',
  alignContent: 'start',
  columnGap: 'var(--ck-space-2)',
  rowGap: 'var(--ck-space-2)',
  minHeight: 'calc(2rem + var(--ck-space-2))',
} as const;

export function Janela({ janela, grossa = false }: { janela: JanelaDaConta; grossa?: boolean }) {
  const apagada = janela.pct === null;
  return (
    <div
      role="meter"
      aria-label={janela.nome}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={janela.pct ?? undefined}
      aria-valuetext={janela.falado}
      className="grid items-center"
      style={{
        gridColumn: '1 / -1',
        gridTemplateColumns: 'subgrid',
        opacity: janela.semJanela ? 0.5 : undefined,
      }}
    >
      <span aria-hidden className="ck-tabular" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
        {janela.rotulo}
      </span>
      <span
        aria-hidden
        className="block overflow-hidden"
        style={{ height: grossa ? '6px' : '3px', borderRadius: 'var(--ck-radius-pill)', background: 'var(--ck-surface-composer)' }}
      >
        <span
          className="block"
          style={{
            height: '100%',
            borderRadius: 'var(--ck-radius-pill)',
            transform: `scaleX(${apagada ? 0 : (janela.pct ?? 0) / 100})`,
            transformOrigin: 'left',
            transition: 'transform var(--ck-dur-calm) var(--ck-ease)',
            background: apagada ? 'transparent' : corDaCota(janela.pct ?? 0),
          }}
        />
      </span>
      {/* Na semana o número grande já está no topo do bloco; nas finas ele vem ao lado da barra. */}
      <span aria-hidden className="ck-tabular text-right" style={{ fontSize: 'var(--ck-text-xs)', fontWeight: 500, color: 'var(--ck-text-primary)' }}>
        {grossa || janela.semJanela ? '' : apagada ? '—' : `${janela.pct}%`}
      </span>
      <span aria-hidden className="ck-tabular truncate text-right" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
        {janela.detalhe}
      </span>
    </div>
  );
}
