'use client';

import { duracaoLegivel, type AparenciaVoz, type FaseVoz } from './voz';
import { IconeCadeado } from './icones';

function OndaCompacta({ niveis, tinta }: { niveis: number[]; tinta: string }) {
  return (
    <div
      aria-hidden
      className="flex min-w-0 flex-1 items-center justify-end overflow-hidden"
      style={{ gap: '3px', height: '24px' }}
    >
      {niveis.map((nivel, indice) => (
        <span
          key={indice}
          style={{
            width: '2px',
            flex: '0 0 2px',
            height: `${Math.max(2, Math.round((nivel / 100) * 20))}px`,
            borderRadius: '1px',
            background: tinta,
            opacity: 0.45 + (nivel / 100) * 0.55,
          }}
        />
      ))}
    </div>
  );
}

/** Preso ao botão, fora do fluxo. O anel acompanha o dedo sem interpolação. */
export function AlvoDeTrava({ progresso, armado }: { progresso: number; armado: boolean }) {
  return (
    <span
      aria-hidden
      data-trava={armado ? 'armada' : 'aberta'}
      className="pointer-events-none absolute left-1/2 flex -translate-x-1/2 rounded-full"
      style={{
        bottom: 'calc(100% + var(--ck-space-4))',
        width: '36px',
        height: '36px',
        padding: '2px',
        background: `conic-gradient(var(--ck-state-running) ${progresso * 100}%, var(--ck-edge-functional) 0)`,
        zIndex: 'var(--ck-z-sticky)',
      }}
    >
      <span
        className="flex flex-1 items-center justify-center rounded-full motion-safe:transition-colors motion-safe:duration-(--ck-dur-fast)"
        style={{
          backgroundColor: armado ? 'var(--ck-state-running)' : 'var(--ck-surface-raised)',
          color: armado ? 'var(--ck-surface-canvas)' : 'var(--ck-text-primary)',
        }}
      >
        <IconeCadeado tamanho={16} />
        {armado ? '✓' : '↑'}
      </span>
    </span>
  );
}

export function PainelDeCaptura({
  fase, aparencia, segundos, niveis, armado,
}: {
  fase: FaseVoz;
  aparencia: AparenciaVoz;
  segundos: number;
  niveis: number[];
  armado: boolean;
}) {
  const tinta = aparencia.tinta ?? 'var(--ck-state-running)';
  if (fase === 'pedindo') {
    // Só para leitor de tela: o Rica não quer frase narrando a fase ("passa num
    // quadro e ninguém lê" — ver linha-da-voz.tsx). A espera se vê pela onda parada.
    return <span className="sr-only">{aparencia.instrucao}</span>;
  }
  const cancelando = fase === 'cancelando';
  return (
    <div className="flex min-w-0 flex-1 items-center whitespace-nowrap" style={{ gap: 'var(--ck-space-1)' }}>
      <span className="ck-tabular shrink-0" style={{ fontSize: 'var(--ck-text-md)', color: tinta }}>
        {duracaoLegivel(segundos)}
      </span>
      <OndaCompacta niveis={niveis} tinta={tinta} />
      {fase !== 'travada' && (
        <span className="shrink-0 text-xs" style={{ color: cancelando ? tinta : 'var(--ck-text-secondary)' }}>
          {cancelando ? aparencia.instrucao : armado ? 'solte para travar' : '‹ deslize para cancelar'}
        </span>
      )}
    </div>
  );
}
