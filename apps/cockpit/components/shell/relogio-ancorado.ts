// O relógio que anda sem acreditar no relógio do celular.
//
// A statusline conta duração de sessão contra `pane_session_started_at`, que é
// um instante do SERVIDOR. Comparar isso com `Date.now()` do browser já custou
// caro: o iPhone do Rica adiantado quebrou a detecção de fim do `/compact`
// (09/08) porque a guarda comparava timestamp do servidor com relógio do
// cliente, e ficava falsa para sempre.
//
// Aqui o relógio do cliente anda, e a diferença para o do servidor é acertada a
// cada leitura da frota (`health.server_now`). A hora NÃO vem da página: a tela
// do agente chega pré-carregada e pode ter até 5 minutos. O primeiro quadro usa
// o `agora` do servidor (igual ao HTML, sem divergência de hidratação) e um
// efeito de layout troca por esta antes da pintura.

let desvioSeg = 0;

/** `server_now` de uma leitura que acabou de chegar. */
export function acertaRelogio(serverNowSeg: number | undefined, agoraMs = Date.now()): void {
  if (typeof serverNowSeg !== 'number' || !Number.isFinite(serverNowSeg)) return;
  desvioSeg = serverNowSeg - agoraMs / 1000;
}

/** A hora do servidor agora, em segundos. */
export function horaDoServidor(agoraMs = Date.now()): number {
  return Math.floor(agoraMs / 1000 + desvioSeg);
}
