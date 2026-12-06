'use client';

/**
 * A NOVA CONVERSA NA FAIXA (Rica, 06/12): desceu da gaveta para cima do
 * composer, com o MESMO comportamento que tinha lá (`porta-e-nova.tsx`, F16):
 *
 * - um toque abre; no meio de um turno, ou com o 409 esperando o segundo
 *   toque, só o rótulo vira "interromper" — sem âmbar, sem frase em volta;
 * - tocada, a pílula enche por dentro com as etapas reais da troca
 *   (`Enchendo`), e a troca aparece no chat como marco;
 * - some com o motor sendo aplicado (a API recusaria). Agente fora do ar não
 *   chega aqui: o composer esconde a faixa inteira.
 *
 * Aceita, não há gaveta para fechar: o chat já é onde a troca aparece.
 */
import { motion } from 'motion/react';

import { Enchendo } from '../gaveta/acao-de-conversa';
import { TOQUE } from '../gaveta/ritmo-do-historico';
import { usaTrocaDireta } from '../gaveta/usa-troca-direta';
import { descreveNova, rotulaNova } from './comandos-do-painel';
import { usaFrota } from './frota-provider';
import { IconeMais } from './icones';
import { usaOperacaoDeMotor } from './usa-operacao-de-motor';
import styles from './faixa-do-composer.module.css';

export function usaNovaDaFaixa(agentSlug: string) {
  const { agents } = usaFrota();
  const agente = agents.find((a) => a.slug === agentSlug);
  const trabalhando = agente?.status === 'trabalhando';
  const troca = usaTrocaDireta(agentSlug, agente?.name ?? agentSlug);
  const mostra = usaOperacaoDeMotor(agentSlug).fase !== 'aplicando';
  return {
    mostra,
    interrompe: trabalhando || troca.recusou,
    enviando: troca.estado.fase === 'enviando',
    etapa: troca.etapa,
    falha: troca.estado.fase === 'falhou' ? troca.estado.texto : null,
    larga: troca.larga,
    tocar: () => troca.pede({ tipo: 'nova', alvo: null, interrompe: trabalhando }),
  };
}

export function PilulaDaNova({ nova }: { nova: ReturnType<typeof usaNovaDaFaixa> }) {
  const { enviando, interrompe, etapa } = nova;
  return (
    <motion.button
      type="button"
      onClick={nova.tocar}
      aria-busy={enviando}
      aria-label={descreveNova(enviando, interrompe)}
      title="abre uma conversa nova; a de agora fica guardada em Conversas"
      data-funcao="nova"
      className={styles.alvo}
      whileTap={{ scale: 0.97 }}
      transition={TOQUE}
    >
      <span className={styles.chip}>
        <Enchendo etapa={enviando ? etapa : null} tinta="var(--ck-text-primary)" />
        {/* "interromper" já ocupa a coluna inteira: o + sai para caber. */}
        {interrompe || enviando ? null : (
          <span className="relative flex" aria-hidden>
            <IconeMais tamanho={14} />
          </span>
        )}
        <span className={styles.rotulo}>{rotulaNova(enviando, interrompe)}</span>
      </span>
    </motion.button>
  );
}
