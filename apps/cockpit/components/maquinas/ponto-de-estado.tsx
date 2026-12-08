/**
 * O ponto de estado da energia, comum à faixa da máquina e à linha do Qwen.
 * Em curso é o que termina em reticências ("Ligando…", "Desligando…"); fora de
 * Ligado e de em curso (Desligado, sem leitura, PC sem resposta), oco.
 *
 * Dono: Daniel (pele).
 */

/** O ponto do estado: cheio e verde ligado, oco parado ou sem leitura, no tom de quem age em curso. */
export function Ponto({ estado }: { estado: string }) {
  const emCurso = estado.endsWith('…');
  const cor = estado === 'Ligado' ? 'var(--ck-state-ok)' : emCurso ? 'var(--ck-state-running)' : 'var(--ck-text-secondary)';
  const cheio = estado === 'Ligado' || emCurso;
  return (
    <span
      aria-hidden
      className="shrink-0 rounded-full"
      style={{
        width: '8px',
        height: '8px',
        background: cheio ? cor : 'transparent',
        border: cheio ? undefined : `1.5px solid ${cor}`,
      }}
    />
  );
}
