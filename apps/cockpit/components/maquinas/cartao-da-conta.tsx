/**
 * A conta Claude da máquina, na tela Abertos (Rica, 29/11). A conta é UMA por
 * máquina — o `.credentials.json` é do usuário, não da sessão —, então ela mora
 * aqui e não na gaveta do agente, que só tem a porta para cá.
 *
 * Um bloco só (Rica, 29/11: "uma tela só, eu escolher entre elas"): a pastilha
 * em cima escolhe qual conta se vê, e abre na que está em uso. A semana (7d) é
 * a medida principal: o número grande e a barra larga. Embaixo, finas, a de 5h
 * — apagada na conta que não tem essa janela (a woodpro deixou de mandar em
 * 29/11) — e a do Fable, só onde a conta tem. Trocar pede o segundo toque,
 * mesma régua do Fechar: a troca vale para todo agente da máquina.
 *
 * Dono: Daniel (pele).
 */
'use client';

import { useEffect, useId, useRef, useState } from 'react';
import type { ContaDaMaquina, ContasResponse } from '@grupo_borges/cockpit-core/api';

import { corDaCota } from '@/components/shell/cota';
import { IconeVisto } from '@/components/shell/icones';
import { MIOLO_ACESO, MIOLO_DA_PASTILHA, TRILHO_DA_PASTILHA } from '@/components/shell/pastilha-do-chrome';
import { leituraDaJanela, ordemDasContas, type JanelaDaConta } from '@/lib/maquinas';

import { PilulaDaMaquina } from './linha-aberta';

const INTERVALO_MS = 60_000;
/** O back avisou que a sonda está em voo: a releitura traz o número novo. */
const RELEITURA_MS = 2_500;

type Leitura = { contas: ContasResponse } | { falha: string } | null;

export function CartaoDaConta({
  nomeDaMaquina,
  ler,
  trocar,
}: {
  nomeDaMaquina: string;
  ler: (signal: AbortSignal) => Promise<ContasResponse>;
  trocar: (contaId: string) => Promise<unknown>;
}) {
  const [leitura, setLeitura] = useState<Leitura>(null);
  const [rodada, setRodada] = useState(0);
  // A conta que se está olhando; `null` = a que está em uso.
  const [vista, setVista] = useState<string | null>(null);
  const [agora, setAgora] = useState(() => Date.now() / 1000);
  // Pedido de leitura que saiu antes de uma troca terminar traria a conta de
  // antes como ativa: só vale a resposta da geração em que saiu.
  const geracao = useRef(0);

  useEffect(() => {
    const controle = new AbortController();
    let releitura: number | undefined;
    const le = (podeRepetir: boolean) => {
      if (document.hidden) return;
      const saiuEm = geracao.current;
      ler(controle.signal).then(
        (contas) => {
          if (controle.signal.aborted || saiuEm !== geracao.current) return;
          setLeitura({ contas });
          setAgora(Date.now() / 1000);
          if (podeRepetir && contas.revalidando) releitura = window.setTimeout(() => le(false), RELEITURA_MS);
        },
        (erro: Error) => {
          if (controle.signal.aborted || saiuEm !== geracao.current) return;
          // Leitura que falha DEPOIS da primeira mantém a última na tela, como o resto da Abertos.
          setLeitura((antes) => (antes && 'contas' in antes ? antes : { falha: erro.message }));
        },
      );
    };
    le(true);
    const ronda = window.setInterval(() => le(true), INTERVALO_MS);
    const aoVoltar = () => le(true);
    document.addEventListener('visibilitychange', aoVoltar);
    return () => {
      controle.abort();
      window.clearInterval(ronda);
      window.clearTimeout(releitura);
      document.removeEventListener('visibilitychange', aoVoltar);
    };
  }, [ler, rodada]);

  async function trocarPara(contaId: string) {
    geracao.current += 1;
    try {
      await trocar(contaId);
      setVista(null);
    } finally {
      geracao.current += 1;
      setRodada((r) => r + 1);
    }
  }

  const resposta = leitura && 'contas' in leitura ? leitura.contas : null;
  const contas = resposta ? ordemDasContas(resposta) : [];
  const aberta = contas.find((c) => c.conta.id === vista) ?? contas[0] ?? null;

  return (
    <section
      aria-label={`Conta Claude: ${nomeDaMaquina}`}
      className="ck-vps flex flex-col"
      style={{ gap: 'var(--ck-space-2)', padding: 'var(--ck-space-3) var(--ck-space-3) var(--ck-space-3)' }}
    >
      <div className="flex items-baseline" style={{ gap: 'var(--ck-space-3)', padding: '0 var(--ck-space-1)', minHeight: '24px' }}>
        <h3 style={{ fontSize: 'var(--ck-text-sm)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>Conta Claude</h3>
        {/* Sem conta para escolher, a frase não tem do que falar. */}
        {contas.length > 0 ? (
          <span className="ml-auto min-w-0 truncate" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
            Vale para todos os agentes
          </span>
        ) : null}
      </div>

      {leitura === null ? (
        // Reserva a altura da pastilha e de um bloco: o cartão não pula quando o dado chega.
        <div aria-hidden style={{ minHeight: '200px' }} />
      ) : 'falha' in leitura ? (
        <p style={{ padding: '0 var(--ck-space-1) var(--ck-space-1)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
          {leitura.falha}
        </p>
      ) : contas.length === 0 ? (
        <p style={{ padding: '0 var(--ck-space-1) var(--ck-space-1)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
          Nenhuma conta guardada nesta máquina.
        </p>
      ) : (
        <>
          {contas.length > 1 ? (
            <div role="radiogroup" aria-label="Ver a conta" className="flex self-start" style={{ ...TRILHO_DA_PASTILHA, gap: '2px' }}>
              {/* Ordem fixa pelo nome: o botão não muda de lugar quando a conta em uso troca. */}
              {[...contas].sort((a, b) => a.conta.id.localeCompare(b.conta.id)).map(({ conta, ativa }) => {
                const marcada = conta.id === aberta?.conta.id;
                return (
                  <button
                    key={conta.id}
                    type="button"
                    role="radio"
                    aria-checked={marcada}
                    aria-label={ativa ? `${conta.id}, em uso` : conta.id}
                    onClick={() => setVista(conta.id)}
                    className="flex items-center"
                    style={{
                      ...MIOLO_DA_PASTILHA,
                      gap: '4px',
                      background: marcada ? MIOLO_ACESO : 'transparent',
                      color: marcada ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)',
                    }}
                  >
                    {conta.id}
                    {ativa ? <IconeVisto tamanho={14} className="shrink-0" /> : null}
                  </button>
                );
              })}
            </div>
          ) : null}
          {aberta ? (
            // `key`: trocar de conta na pastilha zera a confirmação que estava aberta na outra.
            <BlocoDaConta
              key={aberta.conta.id}
              conta={aberta.conta}
              ativa={aberta.ativa}
              agora={agora}
              nomeDaMaquina={nomeDaMaquina}
              aoTrocar={() => trocarPara(aberta.conta.id)}
            />
          ) : null}
        </>
      )}
    </section>
  );
}

type Fase = 'parado' | 'confirmando' | 'trocando';

function BlocoDaConta({
  conta,
  ativa,
  agora,
  nomeDaMaquina,
  aoTrocar,
}: {
  conta: ContaDaMaquina;
  ativa: boolean;
  agora: number;
  nomeDaMaquina: string;
  aoTrocar: () => Promise<void>;
}) {
  const [fase, setFase] = useState<Fase>('parado');
  const [falha, setFalha] = useState<string | null>(null);
  const idDoAviso = useId();
  const semana = leituraDaJanela('7d', conta.cota_7d, conta.reset_7d, agora);
  // Sem a semana, a conta nunca foi lida: a falta de 5h aí não quer dizer nada.
  const cinco = leituraDaJanela('5h', conta.cota_5h, conta.reset_5h, agora, semana.pct !== null);
  const fable = leituraDaJanela('Fable', conta.cota_fable, conta.reset_fable, agora, false);

  async function confirma() {
    setFase('trocando');
    setFalha(null);
    try {
      await aoTrocar();
    } catch (erro) {
      setFalha(erro instanceof Error ? erro.message : 'erro desconhecido');
    } finally {
      setFase('parado');
    }
  }

  return (
    <div
      className={`flex flex-col${ativa ? ' ck-lit' : ''}`}
      style={{
        gap: 'var(--ck-space-2)',
        padding: 'var(--ck-space-3)',
        borderRadius: 'var(--ck-radius-frame)',
        background: 'var(--ck-surface-canvas)',
      }}
    >
      <div className="flex items-start" style={{ gap: 'var(--ck-space-3)' }}>
        <div className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center" style={{ gap: 'var(--ck-space-1)', fontSize: 'var(--ck-text-base)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>
            <span className="truncate">{conta.id}</span>
            {ativa ? (
              <span className="flex shrink-0 items-center" style={{ gap: '2px', fontSize: 'var(--ck-text-xs)', fontWeight: 500, color: 'var(--ck-text-secondary)' }}>
                <IconeVisto tamanho={14} className="shrink-0" />
                em uso
              </span>
            ) : null}
          </span>
          <span className="truncate" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
            {conta.email}
          </span>
        </div>
        {/* O número da semana é o dado principal do bloco; a barra é o resumo dele. */}
        <span className="flex shrink-0 flex-col items-end">
          <span
            className="ck-tabular"
            style={{
              fontSize: 'var(--ck-text-lg)',
              fontWeight: 500,
              color: semana.pct === null ? 'var(--ck-text-secondary)' : semana.pct >= 80 ? corDaCota(semana.pct) : 'var(--ck-text-primary)',
            }}
          >
            {semana.pct === null ? '—' : `${semana.pct}%`}
          </span>
          <span style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>da semana</span>
        </span>
      </div>

      <Janela janela={semana} grossa />
      <Janela janela={cinco} />
      {/* O Fable tem semana própria, e só vem na conta que tem acesso a ele. */}
      {fable.pct === null ? null : <Janela janela={fable} />}

      {ativa ? null : (
        <div className="flex items-center justify-end" style={{ gap: 'var(--ck-space-2)', minHeight: 'var(--ck-touch-min)' }}>
          {fase === 'confirmando' ? (
            <>
              <span id={idDoAviso} className="min-w-0 flex-1" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
                Todos os agentes do {nomeDaMaquina} passam a usar esta.
              </span>
              <PilulaDaMaquina aria-describedby={idDoAviso} aoTocar={() => void confirma()}>
                Trocar
              </PilulaDaMaquina>
              <button
                type="button"
                autoFocus
                onClick={() => setFase('parado')}
                className="ck-veil ck-abertos-cancelar shrink-0"
                style={{
                  minHeight: 'var(--ck-touch-min)',
                  padding: '0 var(--ck-space-3)',
                  marginRight: 'calc(var(--ck-space-3) * -1)',
                  borderRadius: 'var(--ck-radius-pill)',
                  fontSize: 'var(--ck-text-sm)',
                  color: 'var(--ck-text-secondary)',
                }}
              >
                Cancelar
              </button>
            </>
          ) : (
            <PilulaDaMaquina
              aria-label={`Usar a conta ${conta.id} no ${nomeDaMaquina}`}
              disabled={fase === 'trocando'}
              aria-busy={fase === 'trocando' || undefined}
              aoTocar={() => setFase('confirmando')}
            >
              {fase === 'trocando' ? 'Trocando…' : 'Usar esta'}
            </PilulaDaMaquina>
          )}
        </div>
      )}

      {falha ? (
        <p role="alert" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-fail)' }}>
          Não trocou: {falha}
        </p>
      ) : null}
    </div>
  );
}

function Janela({ janela, grossa = false }: { janela: JanelaDaConta; grossa?: boolean }) {
  const apagada = janela.pct === null;
  return (
    <div
      role="meter"
      aria-label={janela.nome}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={janela.pct ?? undefined}
      aria-valuetext={janela.falado}
      className="grid items-center"
      style={{
        gridTemplateColumns: grossa ? '5ch minmax(0, 1fr) auto' : '5ch minmax(0, 1fr) 4ch auto',
        gap: 'var(--ck-space-2)',
        opacity: janela.semJanela ? 0.5 : undefined,
      }}
    >
      <span aria-hidden className="ck-tabular" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
        {janela.rotulo}
      </span>
      <span
        aria-hidden
        className="block overflow-hidden"
        style={{ height: grossa ? '6px' : '3px', borderRadius: 'var(--ck-radius-pill)', background: 'var(--ck-surface-composer)' }}
      >
        <span
          className="block"
          style={{
            height: '100%',
            borderRadius: 'var(--ck-radius-pill)',
            transform: `scaleX(${apagada ? 0 : (janela.pct ?? 0) / 100})`,
            transformOrigin: 'left',
            transition: 'transform var(--ck-dur-calm) var(--ck-ease)',
            background: apagada ? 'transparent' : corDaCota(janela.pct ?? 0),
          }}
        />
      </span>
      {/* Na semana o número grande já está no topo do bloco; nas finas ele vem ao lado da barra. */}
      {grossa ? null : (
        <span aria-hidden className="ck-tabular text-right" style={{ fontSize: 'var(--ck-text-xs)', fontWeight: 500, color: 'var(--ck-text-primary)' }}>
          {janela.semJanela ? '' : apagada ? '—' : `${janela.pct}%`}
        </span>
      )}
      <span aria-hidden className="ck-tabular truncate text-right" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
        {janela.detalhe}
      </span>
    </div>
  );
}
