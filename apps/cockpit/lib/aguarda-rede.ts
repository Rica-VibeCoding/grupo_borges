import type { OrigemEnvio } from './leitura-do-envio.ts';

// Mesmo teto de _INPUT_TTL_S na API. Outra queda ou reload não renova a chave.
export const PRAZO_REDE_MS = 60 * 60_000;
export type EsperaRede = { chave: string; desde: number };
export type EnvioGuardado = { texto: string; origem: OrigemEnvio; rede: EsperaRede };

export function dentroDoPrazo(rede: EsperaRede, agora: number): boolean {
  return agora >= rede.desde && agora - rede.desde < PRAZO_REDE_MS;
}

export function semRede(): boolean {
  return globalThis.navigator?.onLine === false;
}

/** Só escuta enquanto falta a resposta. O primeiro disparo desarma os demais
 *  antes do POST, inclusive quando o iPhone volta com os três eventos juntos. */
export function aguardaRede(
  rede: EsperaRede, agora: () => number, retomar: () => void, expirar: () => void,
): () => void {
  function conferir(): void {
    if (!dentroDoPrazo(rede, agora())) expirar();
    else if (!semRede()) retomar();
  }
  function aoAparecer(): void {
    if (document.visibilityState === 'visible') conferir();
  }
  const timer = setTimeout(expirar, rede.desde + PRAZO_REDE_MS - agora());
  timer.unref?.();
  globalThis.window?.addEventListener('online', conferir);
  globalThis.window?.addEventListener('pageshow', conferir);
  globalThis.document?.addEventListener('visibilitychange', aoAparecer);
  return () => {
    clearTimeout(timer);
    globalThis.window?.removeEventListener('online', conferir);
    globalThis.window?.removeEventListener('pageshow', conferir);
    globalThis.document?.removeEventListener('visibilitychange', aoAparecer);
  };
}
