'use client';

/**
 * Filtro e busca do Histórico (F9; rodada 2). Os filtros são *Todas*, ⭐ e
 * *Concluídas*; a ⭐ é só o ícone, para *Concluídas* caber sem apertar. O fundo
 * do escolhido é UM elemento que desliza entre eles (`layoutId`), não três
 * fundos que acendem e apagam.
 *
 * Alvo de 44px: cada opção ocupa a altura inteira do trilho; o fundo do
 * escolhido fica 3px para dentro, então o desenho continua o mesmo. Foco de
 * teclado com `ck-foco-fio`; na escolhida, o fio acende no fundo que desliza
 * (que cobre o da opção).
 */
import { motion } from 'motion/react';

import { IconeBusca, IconeEstrela } from '../shell/icones';
import type { FiltroDeConversa } from './conversas';
import { PontoPendente } from './esqueleto';
import { CALMA } from './ritmo-do-historico';

const ITENS: { id: FiltroDeConversa; rotulo: string }[] = [
  { id: 'todas', rotulo: 'Todas' },
  { id: 'estrela', rotulo: 'Especiais' },
  { id: 'concluidas', rotulo: 'Concluídas' },
];

export function Filtros({ filtro, escolhe }: { filtro: FiltroDeConversa; escolhe: (f: FiltroDeConversa) => void }) {
  return (
    <div role="radiogroup" aria-label="Filtro" data-desliza className="ck-gv-segmento flex shrink-0" style={{ padding: '0 3px', borderRadius: 'var(--ck-radius-pill)' }}>
      {ITENS.map((f) => (
        <button
          key={f.id}
          type="button"
          role="radio"
          aria-checked={filtro === f.id}
          aria-label={f.rotulo}
          onClick={() => escolhe(f.id)}
          className="ck-gv-segmento-opcao ck-foco-fio relative flex items-center justify-center"
          style={{ flex: f.id === 'estrela' ? '0 0 64px' : '1 1 0', minHeight: 'var(--ck-touch-min)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', fontWeight: 500 }}
        >
          {filtro === f.id ? (
            <motion.span
              aria-hidden
              data-fundo
              layoutId="historico-filtro"
              layoutDependency={filtro}
              transition={CALMA}
              style={{ position: 'absolute', inset: '3px 0', borderRadius: 'inherit', background: 'var(--ck-gv-pilula)' }}
            />
          ) : null}
          <span className="relative flex items-center">{f.id === 'estrela' ? <IconeEstrela tamanho={16} /> : f.rotulo}</span>
        </button>
      ))}
    </div>
  );
}

export function Busca({
  valor,
  muda,
  dica = 'Buscar',
  descricao = 'Buscar no título ou na nota',
  ocupado = false,
}: {
  valor: string;
  muda: (v: string) => void;
  dica?: string;
  descricao?: string;
  /** A busca foi ao servidor e ainda não voltou. */
  ocupado?: boolean;
}) {
  return (
    <label className="flex shrink-0 items-center" style={{ gap: 'var(--ck-space-2)', minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-4)', borderRadius: 'var(--ck-radius-pill)', background: 'var(--ck-gv-bloco)', color: 'var(--ck-text-secondary)' }}>
      <IconeBusca tamanho={15} />
      <input
        type="search"
        value={valor}
        onChange={(e) => muda(e.target.value)}
        placeholder={dica}
        aria-label={descricao}
        aria-busy={ocupado || undefined}
        className="min-w-0 flex-1 bg-transparent outline-none"
        style={{ fontSize: 'var(--ck-text-md)', color: 'var(--ck-text-primary)' }}
      />
      {ocupado ? <PontoPendente /> : null}
    </label>
  );
}
