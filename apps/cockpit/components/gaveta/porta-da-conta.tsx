/**
 * A conta Claude na gaveta virou porta (Rica, 29/11): ela é da MÁQUINA, não do
 * agente, então a escolha e as janelas moram na tela Abertos. Aqui fica só o
 * resumo de relance — de quem é e quanto da semana já foi — e o toque leva
 * para a aba da máquina onde este cockpit roda (`?m=aqui`).
 *
 * Só no motor Anthropic: os outros motores leem a cota do próprio provedor e
 * seguem no `BlocoDeCota`.
 *
 * Dono: Daniel (pele).
 */
import Link from 'next/link';
import type { PainelQuotas } from '@grupo_borges/cockpit-core/cockpit-types';

import { corDaCota, leiaConta, leiaCota } from '../shell/cota';
import { RetornoDoToque } from '../shell/retorno-do-toque';

export function PortaDaConta({ quotas }: { quotas: PainelQuotas | null | undefined }) {
  const conta = leiaConta(quotas);
  const leitura = leiaCota(quotas);
  const semana = leitura.estado === 'sem-dado' ? null : (leitura.janelas.find((j) => j.rotulo === '7d')?.pct ?? null);
  const resumo = [conta, semana === null ? null : `${semana}% da semana`].filter(Boolean).join(', ');

  return (
    <Link
      href="/abertos?m=aqui"
      aria-label={`Conta Claude${resumo ? `: ${resumo}` : ''}. Abrir a conta da máquina`}
      className="ck-veil relative flex items-center"
      style={{
        gap: 'var(--ck-space-2)',
        minHeight: 'var(--ck-touch-min)',
        padding: '0 var(--ck-space-4)',
        borderRadius: 'var(--ck-gv-raio-bloco)',
      }}
    >
      {/* O mesmo rótulo do Motor logo acima: as duas linhas leem como um bloco só. */}
      <span
        style={{
          fontSize: 'var(--ck-text-xs)',
          textTransform: 'uppercase',
          letterSpacing: 'var(--ck-track-overline)',
          color: 'var(--ck-text-secondary)',
        }}
      >
        Conta
      </span>
      <span className="ml-auto min-w-0 truncate" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
        {conta ?? 'ver na máquina'}
      </span>
      {semana === null ? null : (
        <span
          className="ck-tabular shrink-0"
          style={{ fontSize: 'var(--ck-text-sm)', fontWeight: 500, color: semana >= 80 ? corDaCota(semana) : 'var(--ck-text-primary)' }}
        >
          {semana}%
        </span>
      )}
      <span aria-hidden className="shrink-0" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
        ›
      </span>
      <RetornoDoToque />
    </Link>
  );
}
