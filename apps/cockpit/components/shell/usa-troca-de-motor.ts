'use client';

import { useEffect, useState } from 'react';

import { assinarTroca, leiaTroca, type EstadoDaTroca } from './troca-de-motor-cliente.ts';

/** A troca de motor do agente, lida do servidor e compartilhada por slug. */
export function usaTrocaDeMotor(slug: string): EstadoDaTroca {
  const [estado, setEstado] = useState<EstadoDaTroca>(() => leiaTroca(slug));
  useEffect(() => {
    setEstado(leiaTroca(slug));
    return assinarTroca(slug, setEstado);
  }, [slug]);
  return estado;
}
