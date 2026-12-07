'use client';

// A APROVAÇÃO DE PLANO fora do terminal (Rica, 06/12). Quando o Claude Code
// abre "Would you like to proceed?" no fim do modo plano, a frota traz o menu
// lido da tela e o plano que o gancho `PermissionRequest` entregou; aqui o
// Rica lê e responde. O back aperta a opção no próprio menu, então terminal,
// cockpit e Telegram ficam valendo juntos: quem responder primeiro decide.
// Mora acima da caixa, como a barra do "trocar mesmo?".

import { useEffect, useState } from 'react';

import { AgentInputError, responderPlano } from '@grupo_borges/cockpit-core/api';
import type { AcaoDoPlano } from '@grupo_borges/cockpit-core/cockpit-types';

import { AssistantMarkdown } from '../renderers/markdown';
import { usaFrota } from './frota-provider';

const TEXTO_DO_BOTAO: Record<Exclude<AcaoDoPlano, 'fechar'>, string> = {
  aprovar_tudo: 'Aprovar e liberar',
  aprovar_manual: 'Aprovar, eu confirmo edições',
  mudar: 'Pedir mudança',
};

export function BarraPerguntaPlano({ agentSlug }: { agentSlug: string }) {
  const { agents } = usaFrota();
  const pergunta = agents.find((a) => a.slug === agentSlug)?.pergunta_plano ?? null;
  // A chave é o plano, não a leitura: cada leitura da frota traz um objeto novo.
  const chave = pergunta ? `${pergunta.id ?? ''}:${pergunta.opcoes.map((o) => o.rotulo).join('|')}` : null;
  const [respondida, setRespondida] = useState<string | null>(null);
  const [aberto, setAberto] = useState(false);
  const [mudanca, setMudanca] = useState<string | null>(null);
  const [respondendo, setRespondendo] = useState(false);
  const [erro, setErro] = useState<string | null>(null);

  useEffect(() => {
    setMudanca(null);
    setErro(null);
  }, [chave]);
  useEffect(() => {
    setRespondida(null);
    setAberto(false);
  }, [agentSlug]);

  if (!pergunta || chave === respondida) return null;
  const acoes = new Set(pergunta.opcoes.map((o) => o.acao));

  async function responder(acao: AcaoDoPlano, texto?: string) {
    setRespondendo(true);
    setErro(null);
    try {
      const corpo = await responderPlano(agentSlug, { acao, texto });
      if (corpo.respondida) setRespondida(chave);
      else setErro('O menu continua na tela. Toque de novo.');
    } catch (falha) {
      // 409 `sem_pergunta_plano`: já respondido no terminal ou no Telegram.
      if (falha instanceof AgentInputError && falha.detail === 'sem_pergunta_plano') setRespondida(chave);
      else setErro('Não chegou ao agente. Toque de novo.');
    } finally {
      setRespondendo(false);
    }
  }

  const estiloDoBotao = (principal: boolean) => ({
    minHeight: 'var(--ck-touch-min)',
    padding: '0 var(--ck-space-3)',
    borderRadius: 'var(--ck-radius-chip)',
    borderColor: principal ? 'var(--ck-edge-functional)' : 'transparent',
    color: principal ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)',
    fontSize: 'var(--ck-text-sm)',
    fontWeight: principal ? 500 : 400,
  });

  return (
    <div
      role="group"
      aria-label="Plano esperando aprovação"
      className="ck-sobre-material ck-barra-entra mx-auto flex w-full flex-col"
      style={{ maxWidth: 'var(--ck-w-composer)', padding: '0 var(--ck-space-2)', gap: 'var(--ck-space-2)' }}
    >
      <div className="flex items-center justify-between" style={{ gap: 'var(--ck-space-2)' }}>
        <span
          role="status"
          aria-live="polite"
          className="min-w-0 truncate"
          style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-state-attention)' }}
        >
          Plano esperando você
        </span>
        {pergunta.plano ? (
          <button
            type="button"
            aria-expanded={aberto}
            onClick={() => setAberto((a) => !a)}
            className="ck-veil shrink-0 border"
            style={estiloDoBotao(false)}
          >
            {aberto ? 'Esconder plano' : 'Ver plano'}
          </button>
        ) : null}
      </div>

      {aberto && pergunta.plano ? (
        <div
          className="overflow-y-auto"
          style={{
            maxHeight: '45vh',
            padding: 'var(--ck-space-3)',
            borderRadius: 'var(--ck-radius-frame)',
            background: 'var(--ck-surface-canvas)',
            fontSize: 'var(--ck-text-sm)',
          }}
        >
          <AssistantMarkdown leve>{pergunta.plano}</AssistantMarkdown>
        </div>
      ) : null}

      {mudanca !== null ? (
        <form
          className="flex flex-col"
          style={{ gap: 'var(--ck-space-2)' }}
          onSubmit={(e) => {
            e.preventDefault();
            if (mudanca.trim()) void responder('mudar', mudanca.trim());
          }}
        >
          <textarea
            autoFocus
            value={mudanca}
            maxLength={4000}
            rows={3}
            onChange={(e) => setMudanca(e.target.value)}
            placeholder="O que mudar no plano"
            aria-label="O que mudar no plano"
            className="w-full resize-y border"
            style={{
              padding: 'var(--ck-space-2)',
              borderRadius: 'var(--ck-radius-chip)',
              borderColor: 'var(--ck-edge-functional)',
              background: 'var(--ck-surface-composer)',
              color: 'var(--ck-text-primary)',
              fontSize: 'var(--ck-text-sm)',
            }}
          />
          <span className="flex justify-end" style={{ gap: 'var(--ck-space-1)' }}>
            <button type="button" disabled={respondendo} onClick={() => setMudanca(null)} className="ck-veil border" style={estiloDoBotao(false)}>
              Cancelar
            </button>
            <button type="submit" disabled={respondendo || !mudanca.trim()} className="ck-veil border" style={estiloDoBotao(true)}>
              Enviar mudança
            </button>
          </span>
        </form>
      ) : (
        <span className="flex flex-wrap items-center justify-end" style={{ gap: 'var(--ck-space-1)' }}>
          {(['aprovar_tudo', 'aprovar_manual'] as const)
            .filter((acao) => acoes.has(acao))
            .map((acao) => (
              <button
                key={acao}
                type="button"
                disabled={respondendo}
                onClick={() => void responder(acao)}
                className="ck-veil border"
                style={estiloDoBotao(acao === 'aprovar_tudo')}
              >
                {TEXTO_DO_BOTAO[acao]}
              </button>
            ))}
          {acoes.has('mudar') ? (
            <button type="button" disabled={respondendo} onClick={() => setMudanca('')} className="ck-veil border" style={estiloDoBotao(false)}>
              {TEXTO_DO_BOTAO.mudar}
            </button>
          ) : null}
          <button type="button" disabled={respondendo} onClick={() => void responder('fechar')} className="ck-veil border" style={estiloDoBotao(false)}>
            Fechar
          </button>
        </span>
      )}

      {erro ? (
        <span role="alert" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-fail)' }}>
          {erro}
        </span>
      ) : null}
    </div>
  );
}
