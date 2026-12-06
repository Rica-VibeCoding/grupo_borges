'use client';

/**
 * BlocoDeComandos — a linha de comandos do painel, pedida pelo Rica em 10/08:
 * *"colocar um botão de compactar no painel mesmo (…) podemos colocar 3 botões,
 * compactar, clear, encerrar (comando) depois vou ver os outros"*.
 *
 * É o slot que ele mandou TIRAR em 09/08 até ter a lista — agora com a lista.
 *
 * **Região própria, não uma quarta cadeira na linha de cima.** As ações rápidas
 * mexem no PROCESSO (destravar o pane, relançar o CLI, desligar o cgroup); estes
 * botões mandam TEXTO pro agente, pela mesma porta do composer. São duas
 * naturezas, e empurrá-las para a mesma fileira daria seis botões de ~55px num
 * iPhone — abaixo do alvo mínimo de toque, e sem dizer qual grupo é qual.
 *
 * **05/12 — saiu da gaveta para a faixa acima da caixa** (Rica): os comandos e a
 * Conversa lateral numa linha fixa, que o compact toma enquanto corre.
 *
 * **06/12 — prévia A** (Rica): quatro colunas iguais, tinta por função, rótulo
 * sem a barra, e a Nova conversa desceu da gaveta para cá (`nova-da-faixa.tsx`).
 * A ordem mora em `ITENS_DA_FAIXA`.
 *
 * O que não é óbvio e mora aqui:
 *
 * - **O `/compact` acende a máquina compartilhada ANTES do POST.** Quem manda
 *   `/compact` hoje é o composer, e é ele que trava o campo e desenha a barra
 *   (`lib/compact.ts`, uma máquina por slug, registry de módulo). Mandando daqui
 *   sem acender, o Rica veria o contexto encolher sem barra nenhuma — e poderia
 *   escrever no meio do resumo, que é o acidente de 05/08 que custou uma
 *   mensagem dele. Acende antes do POST pelo mesmo motivo que o composer:
 *   a barra nasce com o clique, não com o 200. Falhou o envio, apaga.
 * - **Fora do ar, a faixa some** — quem esconde é o composer, pelo status da
 *   frota; e esconde sem desmontar, para o aviso de falha sobreviver à barra.
 */
import { useEffect, useRef, useState } from 'react';
import { postAgentInput } from '../../lib/acoes-no-agente.ts';

import { CONFIRMA_ACAO_MS, RECIBO_MS, type Impedimento } from './acoes-rapidas';
import {
  COMANDOS,
  ITENS_DA_FAIXA,
  ROTULO_LATERAL,
  comandoInerte,
  descreveComando,
  diagnosticaComando,
  rotulaComando,
  type Comando,
  type ComandoId,
  type FaseComando,
} from './comandos-do-painel';
import { IconeDescartar } from './icones';
import { usaCompact } from '../../lib/compact';
import { alternar, usaLateral } from '../../lib/lateral';
import { PilulaDaNova, usaNovaDaFaixa } from './nova-da-faixa';
import styles from './faixa-do-composer.module.css';

export type BlocoDeComandosProps = {
  agentSlug: string;
  /** Chamado no mesmo toque que liga/desliga a lateral: o composer põe o
   *  cursor na caixa ali dentro, senão o iPhone não abre o teclado (Rica, 06/12). */
  aoAlternarLateral?: () => void;
};

export function BlocoDeComandos({ agentSlug, aoAlternarLateral }: BlocoDeComandosProps) {
  const [estado, setEstado] = useState<{ id: ComandoId; fase: FaseComando } | null>(null);
  const [falha, setFalha] = useState<Impedimento | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const { estado: estadoCompact, iniciar: iniciarCompact, cancelar: cancelarCompact } = usaCompact(agentSlug);

  // A espera do `/compact` vista de fora: enquanto ela corre, o botão dele não
  // volta a ser alvo. Vale para o compact mandado do composer também — as duas
  // peças leem a MESMA máquina.
  const compactEmVoo =
    estadoCompact.fase === 'compactando' || estadoCompact.fase === 'concluindo';

  const lateral = usaLateral(agentSlug);
  const nova = usaNovaDaFaixa(agentSlug);

  useEffect(() => () => {
    if (timer.current) clearTimeout(timer.current);
  }, []);

  function faseDe(comando: Comando): FaseComando {
    if (comando.id === 'compact' && compactEmVoo) return 'aguardando';
    return estado?.id === comando.id ? estado.fase : 'ocioso';
  }

  async function acionar(comando: Comando) {
    // Um envio em voo trava os TRÊS botões, não só o clicado: o back serializa
    // a colagem no tmux, e dois comandos disputando o mesmo pane chegariam
    // embaralhados no campo do agente.
    if (estado?.fase === 'enviando') return;
    if (comandoInerte(faseDe(comando))) return;

    // Primeiro toque ARMA quem precisa de confirmação. Tocar em outro comando
    // rearma para o novo — o dedo mudou de ideia, não precisa de um toque só
    // para cancelar.
    if (comando.confirma && (estado?.id !== comando.id || estado.fase !== 'confirmando')) {
      setFalha(null);
      setEstado({ id: comando.id, fase: 'confirmando' });
      if (timer.current) clearTimeout(timer.current);
      timer.current = setTimeout(() => {
        setEstado((atual) => (atual?.fase === 'confirmando' ? null : atual));
      }, CONFIRMA_ACAO_MS);
      return;
    }

    if (timer.current) clearTimeout(timer.current);
    setFalha(null);
    setEstado({ id: comando.id, fase: 'enviando' });
    // Antes do POST, e não depois: ver o cabeçalho.
    if (comando.id === 'compact') iniciarCompact();
    try {
      await postAgentInput(agentSlug, comando.comando, { limpar_campo: true });
      setEstado({ id: comando.id, fase: 'entregue' });
      timer.current = setTimeout(() => setEstado(null), RECIBO_MS);
    } catch (erro) {
      // O POST não foi aceito: o compact não existe e a espera morre junto —
      // deixá-la de pé travaria o composer por seis minutos por causa de um
      // comando que nunca saiu.
      if (comando.id === 'compact') cancelarCompact();
      setEstado(null);
      setFalha(diagnosticaComando(erro, comando));
    }
  }

  const armado = estado?.fase === 'confirmando' ? COMANDOS.find((c) => c.id === estado.id) : null;

  return (
    <>
      <div role="group" aria-label="comandos" className={styles.faixa}>
        {ITENS_DA_FAIXA.map((item) => {
          if (item === 'lateral') {
            return (
              <button
                key={item}
                type="button"
                onClick={() => {
                  alternar(agentSlug);
                  aoAlternarLateral?.();
                }}
                aria-pressed={lateral.aberta}
                aria-label="conversa lateral"
                title="pergunta ao agente sem parar o que ele está fazendo; não entra no histórico"
                data-funcao="lateral"
                className={styles.alvo}
              >
                <span className={styles.chip}>
                  <span className={styles.rotulo}>{ROTULO_LATERAL}</span>
                </span>
              </button>
            );
          }
          if (item === 'nova') return nova.mostra ? <PilulaDaNova key={item} nova={nova} /> : null;
          const comando = COMANDOS.find((c) => c.id === item);
          if (!comando) return null;
          const fase = faseDe(comando);
          const inerte = comandoInerte(fase);
          return (
            <button
              key={comando.id}
              type="button"
              onClick={() => void acionar(comando)}
              aria-busy={fase === 'enviando'}
              aria-disabled={inerte}
              // Fora do ocioso o rótulo já é a frase inteira — ver
              // `descreveComando`. Estático aqui esconderia "confirmar?" e
              // "compactando…" de quem não vê a tela (WCAG 2.5.3).
              aria-label={descreveComando(comando, fase)}
              title={comando.descricao}
              data-fase={fase}
              data-funcao={comando.id}
              className={styles.alvo}
            >
              <span className={styles.chip}>
                <span className={styles.rotulo}>{rotulaComando(comando, fase)}</span>
              </span>
            </button>
          );
        })}
      </div>

      {armado?.aviso ? (
        <p role="status" className={styles.aviso}>
          {armado.aviso}
        </p>
      ) : null}

      {nova.falha ? <AvisoDaFaixa texto={nova.falha} aoDispensar={nova.larga} /> : null}

      {falha ? (
        <AvisoDaFaixa texto={`${falha.resumo} — ${falha.saida}`} aoDispensar={() => setFalha(null)} />
      ) : null}
    </>
  );
}

/** O erro de um item da faixa, com o × de dispensar: o mesmo para os
 *  comandos e para a Nova. */
function AvisoDaFaixa({ texto, aoDispensar }: { texto: string; aoDispensar: () => void }) {
  return (
    <div className="flex items-start justify-between" style={{ gap: 'var(--ck-space-3)' }} role="alert">
      <span className={styles.aviso}>{texto}</span>
      <button
        type="button"
        onClick={aoDispensar}
        aria-label="Dispensar aviso"
        className="ck-veil flex shrink-0 items-center justify-center"
        style={{
          minHeight: 'var(--ck-touch-min)',
          minWidth: 'var(--ck-touch-min)',
          borderRadius: 'var(--ck-radius-chip)',
          color: 'var(--ck-text-secondary)',
        }}
      >
        <IconeDescartar tamanho={13} />
      </button>
    </div>
  );
}
