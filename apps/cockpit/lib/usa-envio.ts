'use client';

import { useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore } from 'react';

import { createControleEnvio, type ControleEnvio } from './controle-envio.ts';
import { assinaEntrega } from './eco-pendente.ts';
import type { EsperaRede } from './aguarda-rede.ts';
import type { EstadoEnvio } from './envio.ts';
import type { OrigemEnvio } from './leitura-do-envio.ts';

/* O envio do composer em quatro peças: este hook, o controle
 * (`controle-envio.ts`), a leitura do que o servidor diz
 * (`leitura-do-envio.ts`) e a observação do stream (`observacao-do-eco.ts`).
 * Quem importa daqui continua importando daqui. */
export { createControleEnvio } from './controle-envio.ts';
export { MARCA_VOZ, type OrigemEnvio } from './leitura-do-envio.ts';
export type {
  ConstrutorFonteEventosEnvio,
  FonteEventosEnvio,
} from './observacao-do-eco.ts';

export function usaEnvio(agentSlug: string, aoMudar?: (fase: EstadoEnvio['fase'], rede?: EsperaRede) => void): {
  estado: EstadoEnvio;
  enviar: ControleEnvio['enviar'];
  restaurar: ControleEnvio['restaurar'];
  reenviar: (aoFalhar?: () => void) => Promise<void>;
} {
  const controle = useMemo(() => createControleEnvio(agentSlug), [agentSlug]);
  const callback = useRef(aoMudar);
  useLayoutEffect(() => { callback.current = aoMudar; }, [aoMudar]);
  const estado = useSyncExternalStore(
    controle.subscribe,
    controle.getEstado,
    controle.getEstado,
  );

  useEffect(() => {
    // A recusa precisa ficar salva mesmo se outro envio vier antes do próximo render.
    const parar = controle.subscribe(() => {
      const atual = controle.getEstado();
      callback.current?.(atual.fase, atual.fase === 'nao-confirmado' ? atual.rede : undefined);
    });
    return () => { parar(); controle.dispose(); };
  }, [controle]);

  // O recibo que não vem do SSE. O eco do stream leva 18,9 s medidos, e a
  // bolha otimista não podia esperar por isso. Quem não tiver pendência não
  // publica nada.
  useEffect(
    () => assinaEntrega(agentSlug, controle.confirmarPorEco),
    [agentSlug, controle],
  );

  return {
    estado,
    enviar: controle.enviar,
    restaurar: controle.restaurar,
    reenviar: controle.reenviar,
  };
}
