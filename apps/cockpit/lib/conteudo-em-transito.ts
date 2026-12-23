/** O que o conteúdo veste enquanto a troca de aba não voltou do servidor: o que
 *  está na tela ainda é da máquina anterior. */
export function conteudoEmTransito(pendente: boolean) {
  return { inert: pendente, 'aria-busy': pendente, style: { opacity: pendente ? 0.45 : 1 } };
}
