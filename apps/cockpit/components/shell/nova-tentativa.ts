// Uma falha na pré-carga fica guardada 5 min e apareceria no toque: a tela de
// erro tenta de novo sozinha — uma vez por intervalo, para API fora do ar não
// virar laço.

export const INTERVALO_DA_TENTATIVA_MS = 10_000;

let ultima = -INTERVALO_DA_TENTATIVA_MS;

export function podeTentarSozinho(agoraMs: number): boolean {
  if (agoraMs - ultima < INTERVALO_DA_TENTATIVA_MS) return false;
  ultima = agoraMs;
  return true;
}
