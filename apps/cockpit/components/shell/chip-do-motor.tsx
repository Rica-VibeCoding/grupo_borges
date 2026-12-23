'use client';

/**
 * O motor no composer: modelo e esforço a um toque de onde se escreve. Tocar
 * abre Trocar motor na gaveta (`?painel=motor`) — a escolha mora lá, numa
 * gaveta só (desenho aprovado pelo Rica em 06/12). Com a troca andando, o
 * chip diz "trocando…" até o servidor encerrar.
 */
import { useEffect, useState } from 'react';

import { fetchAgentPainel } from '@grupo_borges/cockpit-core/api';
import type { AgentPainelResponse } from '@grupo_borges/cockpit-core/cockpit-types';

import { ALVO_DE_TOQUE_VERTICAL, MARGEM_INFERIOR_DA_BASE } from '../../lib/alvo-de-toque';
import { usaFrota } from './frota-provider';
import { motorAntesDoPainel, rotulaEsforco, rotulaModelo, type Motor } from './motor';
import { houveTroca, painelGuardado, sincronizarPainel, tomarPreaquecimento } from './sincronizacao-painel';
import { LinkAbrePainel } from './superficie-otimista';
import { usaTrocaDeMotor } from './usa-troca-de-motor';

export function ChipDoMotor({ agentSlug, agentName, motor }: { agentSlug: string; agentName: string; motor: Motor }) {
  const [painel, setPainel] = useState<AgentPainelResponse | undefined>(() => painelGuardado(agentSlug));
  const { troca } = usaTrocaDeMotor(agentSlug);
  const trocando = troca?.estado === 'andando';

  useEffect(() => {
    setPainel(painelGuardado(agentSlug));
    return sincronizarPainel(
      agentSlug,
      (slug, signal) => tomarPreaquecimento(slug) ?? fetchAgentPainel(slug, signal),
      (novo) => setPainel(novo),
      () => undefined,
    );
  }, [agentSlug]);

  // O painel é a verdade do back; sem ele, a frota viva e a página.
  const { agents } = usaFrota();
  const semPainel = motorAntesDoPainel(motor, agents.find((a) => a.slug === agentSlug), houveTroca(agentSlug));
  const modelo = painel?.model?.value ? rotulaModelo(painel.model.value, painel.model.labels) : semPainel.modelo;
  const esforco = painel ? rotulaEsforco(painel.effort.value) : semPainel.esforco;

  return (
    <LinkAbrePainel
      href={`/agente/${encodeURIComponent(agentSlug)}?painel=motor`}
      rotulo={trocando ? `troca de motor de ${agentName}, em andamento` : `trocar motor de ${agentName} (agora ${modelo}${esforco ? `, esforço ${esforco}` : ''})`}
      className="ck-seletor-motor ck-veil flex min-w-0 items-center"
      style={{
        ...ALVO_DE_TOQUE_VERTICAL,
        height: '32px',
        minHeight: '32px',
        gap: 'var(--ck-space-1)',
        marginBottom: MARGEM_INFERIOR_DA_BASE,
        overflow: 'hidden',
        paddingInline: 'var(--ck-space-2)',
        marginRight: 'calc(var(--ck-space-2) * -1)',
        borderRadius: 'var(--ck-radius-pill)',
        fontSize: 'var(--ck-text-base)',
        fontWeight: 500,
        color: 'var(--ck-text-primary)',
      }}
    >
      {trocando ? (
        <span role="status" className="shrink-0 whitespace-nowrap" style={{ color: 'var(--ck-text-secondary)', fontSize: 'var(--ck-text-sm)', fontWeight: 400 }}>
          trocando motor…
        </span>
      ) : (
        <>
          <span className="truncate" style={{ flexShrink: 999 }}>{modelo}</span>
          {esforco ? <span className="truncate" style={{ color: 'var(--ck-text-secondary)' }}>{esforco}</span> : null}
        </>
      )}
      <span aria-hidden className="shrink-0" style={{ color: 'var(--ck-text-tertiary)' }}>⌄</span>
    </LinkAbrePainel>
  );
}
