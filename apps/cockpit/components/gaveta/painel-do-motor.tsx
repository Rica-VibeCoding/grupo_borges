'use client';

/**
 * TROCAR MOTOR — quarta visão da gaveta (`?painel=motor`), desenho aprovado
 * pelo Rica em 06/12. Uma gaveta só: motor → modelo → esforço, e nada
 * acontece até o Aplicar. Depois dele quem conduz é o servidor, e a tela só
 * lê os passos que ele marca (`troca-de-motor-cliente.ts`). Os quatro
 * momentos — Escolher, Acompanhar, Pronto, Falhou — e os textos moram na
 * régua pura (`shell/regua-da-troca.ts`).
 */
import { useEffect, useState } from 'react';

import { usaFrota } from '../shell/frota-provider';
import { rotulaModelo } from '../shell/motor';
import { FAMILIAS, achaNoCatalogo, momentoDaTela, progresso } from '../shell/regua-da-troca';
import { LinkFechaPainel } from '../shell/superficie-otimista';
import { LinkDaGaveta } from '../shell/vista-da-gaveta';
import { Andamento } from './andamento-da-troca';
import { Escolher } from './escolha-do-motor';
import { noArNaTela } from './escolha-na-tela';
import { Bloco, Pilula } from './pecas';
import { usaVidaDoAgente } from './usa-vida-do-agente';

const ALVO_DO_CABECALHO = { minWidth: 'var(--ck-touch-min)', minHeight: 'var(--ck-touch-min)', borderRadius: 'var(--ck-radius-chip)', fontSize: 'var(--ck-text-lg)', color: 'var(--ck-text-secondary)' } as const;


/** Troca que a pessoa fechou com "Ficar assim" ou "Voltar ao chat", por agente. */
const dispensadas = new Map<string, string>();
/** Troca que esta aba viu andar, por agente. Sucesso só vira recibo para quem
 *  acompanhou: troca que terminou bem longe daqui abre direto na escolha. */
const acompanhadas = new Map<string, string>();

function usaRelogio(ativo: boolean): number {
  const [agora, setAgora] = useState(() => Date.now());
  useEffect(() => {
    setAgora(Date.now());
    if (!ativo) return;
    const id = setInterval(() => setAgora(Date.now()), 500);
    return () => clearInterval(id);
  }, [ativo]);
  return agora;
}

export function PainelDoMotor({ agentSlug, fecharHref }: { agentSlug: string; fecharHref: string }) {
  const { agents } = usaFrota();
  const nome = agents.find((a) => a.slug === agentSlug)?.name ?? agentSlug;
  const vida = usaVidaDoAgente(agentSlug, false);
  const { troca } = vida;
  const [dispensada, setDispensada] = useState<string | null>(() => dispensadas.get(agentSlug) ?? null);
  const agora = usaRelogio(troca?.estado === 'andando');
  if (troca?.estado === 'andando') acompanhadas.set(agentSlug, troca.id);
  const visto = momentoDaTela(troca, agora, dispensada);
  const momento = visto === 'pronto' && acompanhadas.get(agentSlug) !== troca?.id ? 'escolher' : visto;

  function dispensa() {
    if (!troca) return;
    dispensadas.set(agentSlug, troca.id);
    setDispensada(troca.id);
  }

  const painel = vida.painel;
  const noAr = noArNaTela(vida);
  const catalogos = painel?.catalogo;
  const rotulaComCatalogo = (id: string) => {
    for (const f of FAMILIAS) {
      const achado = achaNoCatalogo(catalogos?.[f.id], id);
      if (achado) return achado.nome;
    }
    return rotulaModelo(id);
  };
  const nomeDoAlvo = troca ? rotulaComCatalogo(troca.escolha.modelo) : '';

  const subtitulo = momento === 'acompanhar' ? `Trocando para ${nomeDoAlvo}` : nome;

  return (
    <div className="ck-gv flex min-h-0 flex-auto flex-col overflow-y-auto" style={{ gap: 'var(--ck-space-2)', padding: 'var(--ck-space-3)' }}>
      <header className="flex shrink-0 flex-col" style={{ gap: 'var(--ck-space-2)' }}>
        <div className="flex items-center" style={{ gap: 'var(--ck-space-1)', minHeight: '48px' }}>
          <LinkDaGaveta href={`${fecharHref}?painel=detalhes`} aria-label="Voltar para a gaveta do agente" className="ck-veil flex items-center justify-center" style={ALVO_DO_CABECALHO}>
            ‹
          </LinkDaGaveta>
          <div className="flex min-w-0 flex-1 flex-col">
            <h2 className="truncate" style={{ fontSize: 'var(--ck-text-md)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>
              Trocar motor
            </h2>
            <span className="truncate" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>{subtitulo}</span>
          </div>
          <LinkFechaPainel href={fecharHref} rotulo="trocar motor" className="ck-veil flex items-center justify-center" style={ALVO_DO_CABECALHO}>
            ×
          </LinkFechaPainel>
        </div>
        {momento === 'acompanhar' && troca ? (
          <div
            className="ck-troca-barra"
            role="progressbar"
            aria-label="Andamento da troca"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progresso(troca) * 100)}
          >
            <span style={{ transform: `scaleX(${Math.max(0.04, progresso(troca))})` }} />
          </div>
        ) : null}
      </header>

      {vida.falhou && painel ? (
        <Bloco>
          <p role="status" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-state-attention)' }}>Não consegui atualizar o motor deste agente.</p>
          <div className="flex"><Pilula aoTocar={() => vida.buscar()}>Tentar de novo</Pilula></div>
        </Bloco>
      ) : null}

      {momento === 'escolher' ? (
        vida.carga !== 'pronto' || !painel ? (
          <Bloco>
            <p role="status" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
              {vida.carga === 'indisponivel' ? 'Não consegui ler o motor deste agente.' : 'Lendo o motor de agora…'}
            </p>
            {vida.carga === 'indisponivel' ? <div className="flex"><Pilula aoTocar={() => vida.buscar()}>Tentar de novo</Pilula></div> : null}
          </Bloco>
        ) : !catalogos || !painel.motor ? (
          <Bloco>
            <p role="status" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
              O servidor ainda não oferece a troca de motor para este agente.
            </p>
          </Bloco>
        ) : (
          <Escolher
            key={troca?.id ?? 'sem-troca'}
            agentSlug={agentSlug}
            nome={nome}
            catalogos={catalogos}
            ultimoPorFamilia={painel.motor.ultimo_por_familia}
            agora={{ familia: painel.motor.familia, modelo: painel.model?.value ?? null, esforco: painel.effort.value ?? null }}
            noAr={noAr}
            fresco={vida.fresco}
          />
        )
      ) : null}

      {momento !== 'escolher' && troca ? (
        <Andamento
          troca={troca}
          momento={momento}
          nome={nome}
          nomeDoAlvo={nomeDoAlvo}
          agora={agora}
          previsaoQuente={troca.escolha.familia === 'anthropic' && painel?.motor?.familia === 'anthropic' && noAr}
          noAr={noAr}
          fresco={vida.fresco}
          rotulaModelo={rotulaComCatalogo}
          fecharHref={fecharHref}
          aoDispensar={dispensa}
          aoLigar={() => { dispensa(); void vida.acionarLigar(); }}
          agentSlug={agentSlug}
        />
      ) : null}
    </div>
  );
}
