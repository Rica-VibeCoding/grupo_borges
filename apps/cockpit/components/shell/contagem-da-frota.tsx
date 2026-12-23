'use client';

/**
 * A linha de números da raiz, lida da frota VIVA: a página chega pré-carregada
 * pelo "← Início" e um número desenhado no servidor teria até 5 minutos.
 */
import { usaFrota } from './frota-provider';

export function ContagemDaFrota() {
  const { agents } = usaFrota();
  const chamando = agents.filter((a) => a.status === 'aguardando').length;
  const trabalhando = agents.filter((a) => a.status === 'trabalhando').length;
  return (
    <p className="ck-tabular" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
      {agents.length} na frota · {trabalhando} trabalhando
      {chamando > 0 ? (
        <>
          {' · '}
          <span style={{ color: 'var(--ck-state-attention)' }}>{chamando} chamando</span>
        </>
      ) : null}
    </p>
  );
}
