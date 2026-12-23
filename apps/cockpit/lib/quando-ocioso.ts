/** Ocioso no Chrome; o Safari não tem `requestIdleCallback`, então vai por relógio.
 *  É o gatilho das pré-cargas de chunk: depois de a página ficar pronta. */
export function quandoOcioso(tarefa: () => void): () => void {
  if (typeof window.requestIdleCallback === 'function') {
    const id = window.requestIdleCallback(tarefa, { timeout: 3000 });
    return () => window.cancelIdleCallback(id);
  }
  const relogio = setTimeout(tarefa, 1500);
  return () => clearTimeout(relogio);
}
