/**
 * A cota do DeepSeek e do Codex, em abas ao lado das contas Claude no cartão
 * da máquina (Rica, 06/12). O número vem pronto da operadora (`GET /api/cotas`):
 * o endpoint do OpenCode Go e a leitura oficial de cota do Codex. São da casa,
 * não da máquina, e não se troca: o bloco só mostra.
 *
 * Mesmo desenho do bloco da conta: a semana é o número grande e a barra larga;
 * as outras janelas vêm finas embaixo, na ordem do back.
 *
 * Dono: Daniel (pele).
 */
'use client';

import { useEffect, useState } from 'react';

import { corDaCota } from '@/components/shell/cota';
import { fetchCotasDosProvedores, type ProvedorDeCota } from '@/lib/cotas-dos-provedores';
import { leituraDaJanela } from '@/lib/maquinas';

import { Janela } from './janela-da-cota';

const INTERVALO_MS = 60_000;

/** Os provedores lidos; vazio enquanto não leu ou se a leitura falhou — a aba só aparece com número. */
export function usaCotasDosProvedores(): ProvedorDeCota[] {
  const [provedores, setProvedores] = useState<ProvedorDeCota[]>([]);
  useEffect(() => {
    const controle = new AbortController();
    const le = () => {
      if (document.hidden) return;
      fetchCotasDosProvedores(controle.signal).then(
        (r) => setProvedores(r.provedores),
        () => {}, // falha depois da primeira mantém a última leitura na tela
      );
    };
    le();
    const ronda = window.setInterval(le, INTERVALO_MS);
    document.addEventListener('visibilitychange', le);
    return () => {
      controle.abort();
      window.clearInterval(ronda);
      document.removeEventListener('visibilitychange', le);
    };
  }, []);
  return provedores;
}

export function BlocoDoProvedor({ provedor, agora }: { provedor: ProvedorDeCota; agora: number }) {
  const janelas = provedor.janelas.map((j) => leituraDaJanela(j.rotulo, j.cota, j.reset, agora));
  const semana = janelas.find((j) => j.rotulo === '7d') ?? null;

  return (
    <div
      className="flex flex-col"
      style={{
        gap: 'var(--ck-space-2)',
        padding: 'var(--ck-space-3)',
        borderRadius: 'var(--ck-radius-frame)',
        background: 'var(--ck-surface-canvas)',
      }}
    >
      <div className="flex items-start" style={{ gap: 'var(--ck-space-3)' }}>
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="truncate" style={{ fontSize: 'var(--ck-text-base)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>
            {provedor.nome}
          </span>
          <span className="truncate" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
            {provedor.plano}
          </span>
        </div>
        {semana?.pct != null ? (
          <span className="flex shrink-0 flex-col items-end">
            <span
              className="ck-tabular"
              style={{
                fontSize: 'var(--ck-text-lg)',
                fontWeight: 500,
                color: semana.pct >= 80 ? corDaCota(semana.pct) : 'var(--ck-text-primary)',
              }}
            >
              {semana.pct}%
            </span>
            <span style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>da semana</span>
          </span>
        ) : null}
      </div>

      <div className="grid items-center" style={{ gridTemplateColumns: '5ch minmax(0, 1fr) 4ch auto', columnGap: 'var(--ck-space-2)', rowGap: 'var(--ck-space-2)' }}>
        {janelas.map((janela) => (
          <Janela key={janela.rotulo} janela={janela} grossa={janela.rotulo === '7d'} />
        ))}
      </div>
    </div>
  );
}
