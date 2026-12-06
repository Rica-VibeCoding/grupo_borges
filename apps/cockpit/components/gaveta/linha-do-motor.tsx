'use client';

/**
 * A linha do motor no cartão "Motor e conta": o que roda agora e a porta para
 * Trocar motor (`?painel=motor`). Escolher mora lá, numa gaveta só.
 */
import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

import { rotulaModelo } from '../shell/motor';
import { achaNoCatalogo, esforcoPorExtenso, nomeDaFamilia } from '../shell/regua-da-troca';
import { LinkDaGaveta } from '../shell/vista-da-gaveta';

export function LinhaDoMotor({ painel, trocando, fecharHref }: { painel: AgentPainelResponse; trocando: boolean; fecharHref: string }) {
  const familia = painel.motor?.familia ?? null;
  const id = painel.model?.value ?? null;
  const modelo = achaNoCatalogo(familia ? painel.catalogo?.[familia] : undefined, id)?.nome ?? (id ? rotulaModelo(id, painel.model?.labels) : null);
  const esforco = esforcoPorExtenso(painel.effort.value);
  const resumo = [modelo, esforco].filter(Boolean).join(' · ');

  return (
    <LinkDaGaveta
      href={`${fecharHref}?painel=motor`}
      aria-label={trocando ? 'Motor: trocando. Ver os passos' : `Motor: ${resumo || 'não lido'} via ${nomeDaFamilia(familia)}. Trocar motor`}
      className="ck-veil flex items-center"
      style={{ gap: 'var(--ck-space-2)', minHeight: '48px', padding: '0 var(--ck-space-3) 0 var(--ck-space-4)', borderRadius: 'var(--ck-gv-raio-bloco)' }}
    >
      <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>Motor</span>
      <span className="ml-auto min-w-0 truncate text-right" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}>
        {trocando ? (
          <span className="inline-flex items-center" style={{ gap: 'var(--ck-space-2)' }}>
            <span className="ck-troca-girador" aria-hidden style={{ width: '0.75rem', height: '0.75rem' }} />
            Trocando…
          </span>
        ) : (
          <>
            {resumo || '—'} <span style={{ color: 'var(--ck-text-secondary)' }}>via {nomeDaFamilia(familia)}</span>
          </>
        )}
      </span>
      <span aria-hidden className="shrink-0" style={{ fontSize: 'var(--ck-text-lg)', color: 'var(--ck-text-secondary)' }}>›</span>
    </LinkDaGaveta>
  );
}
