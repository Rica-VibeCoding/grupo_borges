'use client';

/**
 * O PAINEL DA CONVERSA LATERAL — as trocas, acima da caixa, no lugar da faixa.
 *
 * A pergunta se escreve na própria caixa do composer (que muda de modo); aqui só
 * aparecem as respostas e o "Mandar pro principal", que entrega pergunta e
 * resposta pelo envio normal — fila, compact e tudo que já protege o campo.
 */
import { useEffect, useState } from 'react';
import { AssistantMarkdown } from '@/components/renderers/markdown';
import { alternar, atualizarHistorico, prepararConclusaoPraPrincipal, textoPraPrincipal, usaLateral, type Troca } from '../../lib/lateral';
import faixa from './faixa-do-composer.module.css';
import { IconeDescartar } from './icones';
import styles from './painel-lateral.module.css';

const ORIGENS = { cockpit: 'Cockpit', telegram: 'Telegram', terminal: 'Terminal' };

export function PainelLateral({
  agentSlug,
  enviando,
  mandarPraPrincipal,
}: {
  agentSlug: string;
  enviando: boolean;
  mandarPraPrincipal: (texto: string, aoConcluirPost: (aceito: boolean) => void) => Promise<boolean>;
}) {
  const { trocas } = usaLateral(agentSlug);
  // O envio pela retomada não tem a trava de toque duplo do campo: a trava é esta.
  const [mandando, setMandando] = useState<string | null>(null);

  useEffect(() => {
    const controle = new AbortController();
    let proxima: ReturnType<typeof setTimeout>;
    async function consultar() {
      await atualizarHistorico(agentSlug, controle.signal).catch(() => {});
      if (!controle.signal.aborted) proxima = setTimeout(consultar, 3000);
    }
    void consultar();
    return () => {
      controle.abort();
      clearTimeout(proxima);
    };
  }, [agentSlug]);

  async function mandar(troca: Troca) {
    if (mandando || enviando) return;
    setMandando(troca.id);
    try {
      await mandarPraPrincipal(textoPraPrincipal(troca), prepararConclusaoPraPrincipal(agentSlug, troca.id));
    } finally {
      setMandando(null);
    }
  }

  return (
    <section aria-label="Conversa lateral" className={styles.painel}>
      <div className={styles.cabeca}>
        <span>Conversa lateral</span>
        <button
          type="button"
          onClick={() => alternar(agentSlug, false)}
          aria-label="Fechar a conversa lateral"
          className="ck-veil flex items-center justify-center"
          style={{
            minHeight: 'var(--ck-touch-min)',
            minWidth: 'var(--ck-touch-min)',
            margin: 'calc(var(--ck-space-3) * -1) calc(var(--ck-space-3) * -1) calc(var(--ck-space-3) * -1) 0',
            borderRadius: 'var(--ck-radius-chip)',
            color: 'var(--ck-text-secondary)',
          }}
        >
          <IconeDescartar tamanho={13} />
        </button>
      </div>

      {/* Sem texto de ajuda (Rica, 05/12: "vou usar isso todo dia"). */}
      {trocas.length === 0 ? null : (
        <div role="log" aria-live="polite" style={{ display: 'grid', gap: 'var(--ck-space-2)' }}>
          {trocas.map((troca) => {
            const fase = troca.resposta === null ? 'pensando' : troca.falhou ? 'falhou' : 'respondida';
            return (
              <div key={troca.id} className={styles.troca}>
                <span className={styles.pergunta}>
                  {troca.pergunta}
                  {troca.origem && <small className="block">{ORIGENS[troca.origem]}</small>}
                  {troca.foto && <small className="block">Foto anexada{typeof troca.foto === 'string' && ` · ${troca.foto}`}</small>}
                </span>
                <div className={styles.resposta} data-fase={fase}>
                  {fase === 'respondida' && troca.resposta !== null
                    ? <AssistantMarkdown>{troca.resposta}</AssistantMarkdown>
                    : (troca.resposta ?? 'pensando…')}
                </div>
                {fase === 'respondida' ? (
                  <button
                    type="button"
                    className={`${faixa.alvo} ${styles.mandar}`}
                    aria-disabled={troca.enviada || mandando !== null || enviando}
                    onClick={() => (troca.enviada ? undefined : void mandar(troca))}
                    style={{ justifySelf: 'start', minHeight: 'var(--ck-touch-min)' }}
                  >
                    <span className={faixa.chip}>{troca.enviada ? 'Enviada pro principal' : 'Mandar pro principal'}</span>
                  </button>
                ) : null}
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}
