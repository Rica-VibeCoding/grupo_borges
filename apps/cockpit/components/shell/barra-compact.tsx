'use client';

// A FAIXA DO `/compact` — nasce logo acima do composer quando um compact sai
// e morre quando o resumo chega.
//
// Sem barra de progresso, por ordem do Rica (06/12): o compact não emite evento
// intermediário nenhum — existe o envio e existe o resumo, e nada entre os dois.
// Qualquer barra seria chute desenhado como medida. O que a faixa afirma é só o
// que se sabe: ele está compactando, há quanto tempo, e quando acabou.
//
// Movimento: só `transform` e `opacity`. Com reduced-motion o desenho para e o
// cronômetro anda em saltos de ~5s.

import { useEffect, useState } from 'react';
import { AnimatePresence, MotionConfig, motion, useReducedMotion } from 'motion/react';

import { rotuloCronometroCompact } from '@grupo_borges/cockpit-core/compact-eta';

import type { EstadoCompact } from '../../lib/compact';
import styles from './barra-compact.module.css';
import { IconeDescartar } from './icones';

const TICK_SUAVE_MS = 1_000;
const TICK_REDUZIDO_MS = 5_000;

/** A mola da palavra que gira — a mesma da pílula do agente (RotatingText do React Bits). */
const MOLA_DA_PALAVRA = { type: 'spring', damping: 25, stiffness: 300 } as const;

/** As três linhas da conversa: a de cima e a de baixo dobram sobre a do meio, e voltam. */
const DOBRAS = [
  { largura: 14, y: 5 },
  { largura: 18, y: 0 },
  { largura: 11, y: -5 },
] as const;

/**
 * O desenho da compactação: três linhas — a conversa — que se dobram sobre a do meio no
 * ritmo de quem espera. Quando o resumo chega, as de fora somem dentro dela e sobra uma só,
 * acesa em `state-ok`: a conversa virou uma linha.
 */
function Dobra({ feita, quieta }: { feita: boolean; quieta: boolean }) {
  // O `reducedMotion="user"` para o `y`, mas a opacidade em laço seguiria piscando (§5).
  // Na fila ela também fica quieta: o compact ainda não começou a dobrar nada.
  const parada = useReducedMotion() || quieta;
  return (
    <span className={styles.dobra} aria-hidden="true">
      {DOBRAS.map(({ largura, y }, i) => (
        <motion.i
          key={largura}
          style={{ width: largura }}
          animate={
            feita
              ? { y: y, opacity: y === 0 ? 1 : 0, scaleX: y === 0 ? 1 : 0.4 }
              : parada
                ? { y: 0, opacity: 1 }
                : { y: [0, y, y, 0], opacity: y === 0 ? 1 : [1, 0.35, 0.35, 1] }
          }
          transition={
            feita || parada
              ? MOLA_DA_PALAVRA
              : { duration: 1.8, times: [0, 0.4, 0.6, 1], ease: 'easeInOut', repeat: Infinity, delay: i * 0.04 }
          }
        />
      ))}
    </span>
  );
}

/** O rótulo gira na troca de fase: o velho sobe e sai, o novo sobe de baixo no lugar. */
function Gira({ chave, className, children }: { chave: string; className?: string; children: string }) {
  return (
    <span className={styles.gira}>
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={chave}
          className={className}
          initial={{ y: '100%', opacity: 0 }}
          animate={{ y: 0, opacity: 1 }}
          exit={{ y: '-120%', opacity: 0 }}
          transition={MOLA_DA_PALAVRA}
        >
          {children}
        </motion.span>
      </AnimatePresence>
    </span>
  );
}

/** O cronômetro rola dígito por dígito (o Counter do React Bits): só o que mudou anda. */
function Cronometro({ rotulo }: { rotulo: string }) {
  return (
    <span className={styles.cronometro}>
      {[...rotulo].map((c, i) => (
        <Gira key={rotulo.length - i} chave={c}>
          {c}
        </Gira>
      ))}
    </span>
  );
}

function usaMovimentoReduzido(): boolean {
  const [reduzido, setReduzido] = useState(
    () =>
      typeof window !== 'undefined' &&
      typeof window.matchMedia === 'function' &&
      window.matchMedia('(prefers-reduced-motion: reduce)').matches,
  );

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const consulta = window.matchMedia('(prefers-reduced-motion: reduce)');
    const aoMudar = () => setReduzido(consulta.matches);
    consulta.addEventListener('change', aoMudar);
    return () => consulta.removeEventListener('change', aoMudar);
  }, []);

  return reduzido;
}

export function BarraCompact({
  estado,
  onDispensar,
}: {
  estado: EstadoCompact;
  /** Fecha o aviso de "sem retorno" — a máquina volta ao ocioso. */
  onDispensar: () => void;
}) {
  const reduzido = usaMovimentoReduzido();
  const [agoraMs, setAgoraMs] = useState(() => Date.now());

  const esperando = estado.fase === 'compactando';
  useEffect(() => {
    if (!esperando) return;
    const tick = reduzido ? TICK_REDUZIDO_MS : TICK_SUAVE_MS;
    const timer = setInterval(() => setAgoraMs(Date.now()), tick);
    return () => clearInterval(timer);
  }, [esperando, reduzido]);

  if (estado.fase === 'ocioso') return null;

  if (estado.fase === 'sem-retorno') {
    // 6min sem resumo: o composer JÁ destravou (a fase é da máquina), e o
    // aviso diz a verdade — o compact não deu retorno, manda mensagem. A
    // receita é a dos avisos da voz: o que aconteceu + o que fazer + dismiss.
    return (
      <div
        className="ck-barra-entra mx-auto flex w-full items-start justify-between"
        style={{
          maxWidth: 'var(--ck-w-composer)',
          padding: '0 var(--ck-space-2)',
          gap: 'var(--ck-space-3)',
        }}
      >
        <span
          role="status"
          aria-live="assertive"
          style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-attention)' }}
        >
          o compact não deu retorno — pode mandar mensagem
        </span>
        <button
          type="button"
          onClick={onDispensar}
          aria-label="Dispensar aviso do compact"
          className="ck-veil flex shrink-0 items-center"
          style={{
            padding: '4px',
            borderRadius: 'var(--ck-radius-chip)',
            color: 'var(--ck-text-secondary)',
          }}
        >
          <IconeDescartar tamanho={13} />
        </button>
      </div>
    );
  }

  const decorridoMs = estado.desdeMs === null ? 0 : Math.max(0, agoraMs - estado.desdeMs);
  const concluindo = estado.fase === 'concluindo';
  // O `/compact` ainda na fila do CC: o desenho não dobra por um compact que
  // não começou — o cronômetro mostra a espera e zera quando ele largar.
  const naFila = !concluindo && !estado.noPane;

  const frase = concluindo ? 'Conversa compactada' : naFila ? 'Na fila para compactar' : 'Compactando a conversa';

  return (
    // `.ck-barra-entra`: a entrada, com o gesto do menu do composer. Só roda na
    // montagem — as fases seguintes reaproveitam o nó e não repetem.
    <MotionConfig reducedMotion="user">
      <div
        role="status"
        aria-live="polite"
        className={`ck-barra-entra mx-auto w-full ${styles.barra}`}
        data-fase={concluindo ? 'feita' : naFila ? 'fila' : 'dobrando'}
        style={{ maxWidth: 'var(--ck-w-composer)' }}
      >
        <span className={styles.lampada}>
          <Dobra feita={concluindo} quieta={naFila} />
        </span>
        {/* Gira só na troca de fase; o brilho atravessa a frase enquanto ele trabalha. */}
        <Gira chave={frase} className={styles.frase}>
          {frase}
        </Gira>
        {/* O cronômetro é mono e tabular: dígito que muda de largura a cada segundo faria
            o rótulo inteiro dançar por um número que não pede atenção nenhuma. Fica fora da
            região viva: anunciar cada segundo seria ruído. */}
        <span aria-hidden="true" className={styles.relogio}>
          <Cronometro rotulo={rotuloCronometroCompact(decorridoMs)} />
        </span>
      </div>
    </MotionConfig>
  );
}
