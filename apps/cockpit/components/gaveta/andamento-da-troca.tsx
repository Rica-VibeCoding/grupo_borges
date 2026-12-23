'use client';

/**
 * Trocar motor, momentos 2 a 4 — Acompanhar, Pronto, Falhou. Os passos são
 * os que o servidor marcou; rótulos, tempos e a frase da falha vêm da régua
 * (`shell/regua-da-troca.ts`).
 */
import { useState } from 'react';

import type { TrocaDeMotor } from '@grupo_borges/cockpit-core/cockpit-types';

import { linhasDosPassos, resumoDaFalha, resumoDoPronto, type LinhaDoPasso } from '../shell/regua-da-troca';
import { LinkFechaPainel } from '../shell/superficie-otimista';
import { pedirTroca } from '../shell/troca-de-motor-cliente';
import { ACAO_PRINCIPAL, NOTA } from './estilo-da-troca';
import { Bloco, Pilula } from './pecas';

function MarcaDoPasso({ estado }: { estado: LinhaDoPasso['estado'] }) {
  if (estado === 'andando') return <span className="ck-troca-marca" data-estado="andando" aria-hidden><span className="ck-troca-girador" /></span>;
  return (
    <span className="ck-troca-marca" data-estado={estado} aria-hidden>
      {estado === 'ok' ? '✓' : estado === 'falhou' ? '!' : ''}
    </span>
  );
}

const PALAVRA_DO_ESTADO: Record<LinhaDoPasso['estado'], string> = {
  pendente: 'a fazer',
  andando: 'em andamento',
  ok: 'feito',
  falhou: 'falhou',
};

function ListaDosPassos({ linhas }: { linhas: LinhaDoPasso[] }) {
  return (
    <Bloco style={{ padding: 'var(--ck-space-3) var(--ck-space-3) var(--ck-space-3) var(--ck-space-2)' }}>
      <ol className="flex flex-col" style={{ gap: 'var(--ck-space-3)' }} aria-live="polite">
        {linhas.map((l) => (
          <li key={l.nome} className="ck-troca-passo flex" data-estado={l.estado} style={{ gap: 'var(--ck-space-3)' }}>
            <MarcaDoPasso estado={l.estado} />
            <div className="flex min-w-0 flex-1 flex-col" style={{ gap: '2px' }}>
              <div className="flex items-baseline justify-between" style={{ gap: 'var(--ck-space-2)' }}>
                <span style={{ fontSize: 'var(--ck-text-base)', fontWeight: l.estado === 'andando' ? 600 : 400, color: l.estado === 'pendente' ? 'var(--ck-text-secondary)' : 'var(--ck-text-primary)' }}>
                  {l.rotulo}
                  <span className="sr-only"> — {PALAVRA_DO_ESTADO[l.estado]}</span>
                </span>
                {l.tempo ? <span className="shrink-0 tabular-nums" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>{l.tempo}</span> : null}
              </div>
              {l.detalhe ? (
                <span style={{ fontSize: 'var(--ck-text-sm)', color: l.estado === 'falhou' ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)' }}>{l.detalhe}</span>
              ) : null}
            </div>
          </li>
        ))}
      </ol>
    </Bloco>
  );
}

function Cabecalho({ estado, titulo, texto }: { estado: 'ok' | 'falhou'; titulo: string; texto: string }) {
  return (
    <Bloco>
      <div className="flex items-center" style={{ gap: 'var(--ck-space-3)' }} role={estado === 'falhou' ? 'alert' : 'status'}>
        <span className="ck-troca-marca" data-estado={estado} data-grande aria-hidden>{estado === 'ok' ? '✓' : '!'}</span>
        <div className="flex min-w-0 flex-col" style={{ gap: '2px' }}>
          <span style={{ fontSize: 'var(--ck-text-md)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>{titulo}</span>
          <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>{texto}</span>
        </div>
      </div>
    </Bloco>
  );
}

export function Andamento({
  troca, momento, nome, nomeDoAlvo, agora, previsaoQuente, noAr, fresco, rotulaModelo: rotula, fecharHref, aoDispensar, aoLigar, agentSlug,
}: {
  troca: TrocaDeMotor;
  momento: 'acompanhar' | 'pronto' | 'falhou';
  nome: string;
  nomeDoAlvo: string;
  agora: number;
  previsaoQuente: boolean;
  noAr: boolean;
  /** Ligar e Tentar de novo esperam a leitura fresca do agente. */
  fresco: boolean;
  rotulaModelo: (id: string) => string;
  fecharHref: string;
  aoDispensar: () => void;
  aoLigar: () => void;
  agentSlug: string;
}) {
  const [repetindo, setRepetindo] = useState(false);
  const [pergunta, setPergunta] = useState<string | null>(null);
  const [pedeForce, setPedeForce] = useState(false);
  const linhas = linhasDosPassos(troca, nome, agora, previsaoQuente);

  async function tentar(force: boolean) {
    setRepetindo(true);
    const { familia, modelo, esforco } = troca.escolha;
    const resposta = await pedirTroca(agentSlug, { familia, modelo, esforco }, force);
    setRepetindo(false);
    setPedeForce(resposta.tipo === 'ocupado');
    setPergunta(
      resposta.tipo === 'ocupado' ? `${nome} está no meio de um turno. Trocar agora interrompe o que ele está fazendo.`
      : resposta.tipo === 'recusada' ? resposta.motivo
      : null,
    );
  }

  if (momento === 'acompanhar') {
    return (
      <>
        <ListaDosPassos linhas={linhas} />
        <p style={NOTA}>Pode fechar a gaveta: quem conduz é o servidor. Ao abrir de novo, os passos estão aqui.</p>
      </>
    );
  }

  if (momento === 'pronto') {
    const { titulo, texto } = resumoDoPronto(troca, nomeDoAlvo, nome);
    return (
      <>
        <Cabecalho estado="ok" titulo={titulo} texto={texto} />
        <ListaDosPassos linhas={linhas} />
        {/* Voltar ao chat encerra a leitura do resultado: ao reabrir, a gaveta volta a Escolher. */}
        <div className="flex shrink-0 flex-col" onClick={aoDispensar}>
          <LinkFechaPainel href={fecharHref} rotulo="trocar motor e voltar ao chat" className="ck-veil flex items-center justify-center" style={ACAO_PRINCIPAL}>
            Voltar ao chat
          </LinkFechaPainel>
        </div>
      </>
    );
  }

  const falha = resumoDaFalha(troca, nome, noAr, rotula);
  return (
    <>
      <Cabecalho estado="falhou" titulo={falha.titulo} texto={falha.texto} />
      <ListaDosPassos linhas={linhas} />
      {pergunta ? (
        <p role="alert" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>⚠ {pergunta}</p>
      ) : null}
      <div className="flex shrink-0" style={{ gap: 'var(--ck-space-2)' }}>
        <button
          type="button"
          onClick={() => (falha.acao === 'ligar' ? aoLigar() : void tentar(pedeForce))}
          disabled={repetindo || !fresco}
          aria-busy={repetindo}
          className="ck-veil flex flex-1 items-center justify-center"
          style={{ ...ACAO_PRINCIPAL, opacity: fresco ? 1 : 0.45 }}
        >
          {falha.acao === 'ligar' ? 'Ligar' : repetindo ? 'Enviando…' : pedeForce ? 'Trocar agora' : 'Tentar de novo'}
        </button>
        <Pilula aoTocar={aoDispensar}>Ficar assim</Pilula>
      </div>
    </>
  );
}
