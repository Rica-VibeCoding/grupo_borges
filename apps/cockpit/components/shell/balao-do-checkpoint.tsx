'use client';

// Em que etapa o checkpoint está, o que espera ou por que não rodou, num balão que sai do
// próprio botão (Rica, 24/12: a frase amarela solta "parece que tá dando erro").

import { AnimatePresence, motion } from 'motion/react';

import type { AvisoDoCheckpoint } from './comandos-do-painel';
import { IconeDescartar } from './icones';
import styles from './balao-do-checkpoint.module.css';

export function BalaoDoCheckpoint({
  aviso,
  aoDispensar,
}: {
  aviso: AvisoDoCheckpoint | null;
  aoDispensar: () => void;
}) {
  return (
    // Sempre montado: leitor de tela só anuncia o que muda dentro de região que já existia.
    <div role="status">
      <AnimatePresence initial={false}>
        {aviso ? (
          <motion.div
            key="balao"
            className={styles.balao}
            initial={{ opacity: 0, y: 6, scale: 0.96 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 4, scale: 0.98, transition: { duration: 0.12 } }}
            transition={{ type: 'spring', duration: 0.32, bounce: 0.18 }}
          >
            <Marca tipo={aviso.marca} />
            <span className={styles.texto}>
              <span className={styles.titulo}>{aviso.titulo}</span>
              {aviso.detalhe ? <span className={styles.detalhe}>{aviso.detalhe}</span> : null}
            </span>
            {aviso.dispensavel ? (
              <button type="button" onClick={aoDispensar} aria-label="Dispensar aviso" className={`ck-veil ${styles.fecha}`}>
                <IconeDescartar tamanho={13} />
              </button>
            ) : null}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  );
}

function Marca({ tipo }: { tipo: AvisoDoCheckpoint['marca'] }) {
  const falhou = tipo === 'falhou';
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" strokeWidth="1.75" strokeLinecap="round" aria-hidden className={`${styles.marca} ${tipo === 'gira' ? styles.gira : ''}`}>
      <circle cx="8" cy="8" r="6.5" className={falhou ? styles.xis : styles.trilho} />
      {falhou ? (
        <path d="M5.9 5.9l4.2 4.2M10.1 5.9l-4.2 4.2" className={styles.xis} />
      ) : tipo === 'feito' ? (
        <path d="M5.2 8.2l2 2 3.7-4.2" strokeLinejoin="round" className={styles.traco} />
      ) : (
        <path d="M8 1.5A6.5 6.5 0 0 1 14.5 8" className={styles.traco} />
      )}
    </svg>
  );
}
