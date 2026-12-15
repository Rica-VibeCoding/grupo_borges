'use client';

import { createContext, useContext, useMemo, type ReactNode } from 'react';

import type { FleetResponse } from '@grupo_borges/cockpit-core/cockpit-types';
import { useFrotaAoVivo } from '@/lib/usa-frota-ao-vivo';

const FrotaContext = createContext<FleetResponse | null>(null);

export function FrotaProvider({
  initialFleet,
  so = [],
  children,
}: {
  initialFleet: FleetResponse;
  /** Vista restrita (`lib/so-agentes.ts`): só estes agentes aparecem. */
  so?: string[];
  children: ReactNode;
}) {
  const aoVivo = useFrotaAoVivo(initialFleet);
  const chave = so.join(',');
  const fleet = useMemo(
    () => (chave ? { ...aoVivo, agents: aoVivo.agents.filter((a) => chave.split(',').includes(a.slug)) } : aoVivo),
    [aoVivo, chave],
  );
  return <FrotaContext.Provider value={fleet}>{children}</FrotaContext.Provider>;
}

export function usaFrota(): FleetResponse {
  const fleet = useContext(FrotaContext);
  if (!fleet) throw new Error('usaFrota deve ser usado dentro de <FrotaProvider>');
  return fleet;
}
