'use client';

/**
 * O PAINEL DA CONVERSA LATERAL — as trocas, acima da caixa, no lugar da faixa.
 *
 * A pergunta se escreve na própria caixa do composer (que muda de modo); aqui só
 * aparecem as respostas e o "Mandar pro principal", que entrega pergunta e
 * resposta pelo envio normal — fila, compact e tudo que já protege o campo.
 */
import { alternar, marcarEnviada, textoPraPrincipal, usaLateral, type Troca } from '../../lib/lateral';
import faixa from './faixa-do-composer.module.css';
import { IconeDescartar } from './icones';
import styles from './painel-lateral.module.css';

export function PainelLateral({
  agentSlug,
  mandarPraPrincipal,
}: {
  agentSlug: string;
  /** O `enviar` do composer. `false` = não saiu (a troca segue com o botão). */
  mandarPraPrincipal: (texto: string) => Promise<boolean>;
}) {
  const { trocas } = usaLateral(agentSlug);

  async function mandar(troca: Troca) {
    if (await mandarPraPrincipal(textoPraPrincipal(troca))) marcarEnviada(agentSlug, troca.id);
  }

  return (
    <section aria-label="Conversa lateral" className={styles.painel}>
      <div className={styles.cabeca}>
        <span>Conversa lateral · o agente não para</span>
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

      {trocas.length === 0 ? (
        <p className={styles.vazio}>
          Pergunte na caixa abaixo. A resposta vê a conversa até o último envio e não entra no histórico.
        </p>
      ) : (
        <div role="log" aria-live="polite" style={{ display: 'grid', gap: 'var(--ck-space-2)' }}>
          {trocas.map((troca) => {
            const fase = troca.resposta === null ? 'pensando' : troca.falhou ? 'falhou' : 'respondida';
            return (
              <div key={troca.id} className={styles.troca}>
                <span className={styles.pergunta}>{troca.pergunta}</span>
                <span className={styles.resposta} data-fase={fase}>
                  {troca.resposta ?? 'pensando…'}
                </span>
                {fase === 'respondida' ? (
                  <button
                    type="button"
                    className={faixa.alvo}
                    aria-disabled={troca.enviada}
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
