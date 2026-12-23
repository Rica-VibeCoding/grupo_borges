'use client';

/**
 * A GAVETA DO ZERO — ideia para o Rica olhar (branch `ideia/gaveta-do-zero`).
 *
 * Mesmas funções da gaveta de 28/09, forma nova, na linguagem da referência
 * ACI Biller dark: um cartão-mãe preto com o herói no topo e, embaixo, cartões
 * grafite com blocos pretos dentro.
 *
 * Versão DISCRETA (`ideia/gaveta-discreta`): o herói virou cabeçalho de uma
 * linha e o interruptor subiu para ele — o cartão Sessão perdeu o título.
 *
 * - **Sessão** — o interruptor É o ciclo de vida: ligado = "Ativo" (azul),
 *   um toque desliga direto (sem armar, pedido do Rica 01/10); desligado,
 *   tocar liga. Dentro: o pulso, a porta do Histórico de conversas
 *   (`?painel=conversas`, `porta-e-nova`) e a pesquisa (só onde existe). A
 *   porta tomou o lugar do Destravar, que saiu da gaveta (Rica, 01/10), e
 *   aparece com o agente ligado e desligado. A Nova conversa e os comandos
 *   moram na faixa acima do composer (06/12).
 * - **Motor e conta** — os blocos de sempre, cada um num bloco preto.
 * - **MCPs** — a área tracejada com "+", porta para `?painel=mcps`.
 * - **Conversa** — só quando a gaveta abre pela tela de voz.
 *
 * Estado e rede vêm de `usaVidaDoAgente`, cópia fiel do antigo `BlocoDeAcoes`. O
 * `flex-auto` (não `flex-1`) segue a lição do iPhone de 02/08 (estética §5).
 */
import { usePathname, useSearchParams } from 'next/navigation';

import type { Agent } from '@grupo_borges/cockpit-core/cockpit-types';

import { mostraConversaNoPainel } from '../conversa/conversa-no-painel';

import { descreveAcaoBruta, descreveLigar } from '../shell/acoes-rapidas';
import { BlocoDeCota } from '../shell/bloco-de-cota';
import { PortaDaConta } from './porta-da-conta';
import { FaixaDoPulso } from '../shell/faixa-do-pulso';
import { rotulaModelo } from '../shell/motor';
import { IconeBusca, IconeDescartar } from '../shell/icones';
import { alternaPesquisa, podePesquisar } from '../shell/pesquisa-canario';
import { usaPesquisaAtiva } from '../shell/usa-pesquisa';
import { LinkDaGaveta } from '../shell/vista-da-gaveta';
import { CartaoDaConversa } from './cartao-da-conversa';
import { LinhaDoMotor } from './linha-do-motor';
import { Heroi } from './heroi';
import { Bloco, Cartao, Interruptor, Mais, Pilula } from './pecas';
import { PortaDasConversas } from './porta-e-nova';
import { usaVidaDoAgente } from './usa-vida-do-agente';

type Vida = ReturnType<typeof usaVidaDoAgente>;

function InterruptorDaSessao({ v }: { v: Vida }) {
  if (v.carga !== 'pronto') {
    return <Interruptor ligado={false} rotulo="…" descricao="Lendo o estado do agente" desabilitado aoAlternar={() => {}} />;
  }
  if (!v.fresco) {
    return <Interruptor ligado={v.dePe} rotulo={v.dePe ? 'Ativo' : 'Desligado'} descricao={v.falhou ? 'Sem leitura do agente agora' : 'Conferindo o estado do agente'} desabilitado aoAlternar={() => {}} />;
  }
  if (v.aplicandoMotor) {
    return <Interruptor ligado rotulo="Trocando" descricao="Trocando o motor — os passos estão em Trocar motor" ocupado desabilitado aoAlternar={() => {}} />;
  }
  if (v.dePe) {
    const rotulo =
      v.desligar === 'enviando' ? 'Desligando…' : v.desligar === 'concluido' ? 'Desligado' : 'Ativo';
    return (
      <Interruptor
        ligado={v.desligar !== 'concluido'}
        rotulo={rotulo}
        descricao={descreveAcaoBruta(v.desligar)}
        ocupado={v.desligar === 'enviando'}
        aoAlternar={() => void v.acionarDesligar()}
      />
    );
  }
  return (
    <Interruptor
      ligado={v.ligar === 'entregue'}
      rotulo={v.ligar === 'enviando' ? 'Ligando…' : v.ligar === 'entregue' ? 'Ligado' : 'Desligado'}
      descricao={descreveLigar(v.ligar)}
      ocupado={v.ligar === 'enviando'}
      aoAlternar={() => void v.acionarLigar()}
    />
  );
}

/** A releitura falhou e o que está na tela é o de antes. */
function AvisoDeLeitura({ v }: { v: Vida }) {
  return (
    <Bloco>
      <span role="status" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-attention)' }}>
        não consegui atualizar os controles deste agente
      </span>
      <div className="flex">
        <Pilula aoTocar={() => v.buscar()}>Tentar de novo</Pilula>
      </div>
    </Bloco>
  );
}

/** Linha de bloco com interruptor — a pesquisa do canário. */
function LinhaDaPesquisa({ agentSlug }: { agentSlug: string }) {
  const ativa = usaPesquisaAtiva(agentSlug);
  return (
    <Bloco style={{ padding: 'var(--ck-space-1) var(--ck-space-3) var(--ck-space-1) var(--ck-space-4)' }}>
      <div className="flex items-center justify-between" style={{ gap: 'var(--ck-space-2)' }}>
        <span className="flex items-center" style={{ gap: 'var(--ck-space-2)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}>
          <IconeBusca tamanho={15} /> Pesquisa
        </span>
        <Interruptor
          ligado={ativa}
          rotulo={ativa ? 'Ligada' : 'Desligada'}
          descricao={ativa ? 'Pesquisa ligada — toque para desligar' : 'Ligar pesquisa'}
          aoAlternar={() => alternaPesquisa(agentSlug)}
        />
      </div>
    </Bloco>
  );
}

function Avisos({ v }: { v: Vida }) {
  return (
    <>
      {v.avisoConfirmacao ? (
        <p role="status" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-attention)' }}>
          {v.avisoConfirmacao}
        </p>
      ) : null}
      {v.falha ? (
        <div className="flex items-start justify-between" style={{ gap: 'var(--ck-space-3)' }} role="alert">
          <span style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-attention)' }}>
            {v.falha.resumo} — {v.falha.saida}
          </span>
          <button
            type="button"
            onClick={() => v.setFalha(null)}
            aria-label="Dispensar aviso"
            className="ck-veil flex shrink-0 items-center justify-center rounded-full"
            style={{ minHeight: 'var(--ck-touch-min)', minWidth: 'var(--ck-touch-min)', color: 'var(--ck-text-secondary)' }}
          >
            <IconeDescartar tamanho={13} />
          </button>
        </div>
      ) : null}
    </>
  );
}

function CartaoDaSessao({ v, agentSlug, fecharHref }: { v: Vida; agentSlug: string; fecharHref: string }) {
  const pronto = v.carga === 'pronto';
  return (
    <Cartao rotulo="Sessão">
      {v.carga === 'indisponivel' ? (
        <Bloco>
          <span style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
            não consegui ler os controles deste agente
          </span>
          <div className="flex">
            <Pilula aoTocar={() => v.buscar()}>Tentar de novo</Pilula>
          </div>
        </Bloco>
      ) : null}

      {/* Reserva enquanto o `/painel` não volta: sem ela o cartão cresce com o
          dedo no ar (o incidente de 09/08). É a altura do bloco do pulso. */}
      {!pronto && v.carga !== 'indisponivel' ? <div aria-hidden style={{ height: '122px' }} /> : null}

      {pronto && v.falhou ? <AvisoDeLeitura v={v} /> : null}

      {pronto && v.aplicandoMotor ? (
        <Bloco>
          <p role="status" aria-live="polite" aria-busy style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)', textAlign: 'center' }}>
            Trocando o motor. Os passos estão em Motor, logo abaixo.
          </p>
        </Bloco>
      ) : null}

      {pronto && !v.dePe && !v.aplicandoMotor ? (
        <Bloco>
          <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}>Fora do ar</span>
          <span style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
            A conversa ficou guardada. Ligar retoma de onde parou.
          </span>
        </Bloco>
      ) : null}

      {pronto && v.dePe ? (
        <Bloco>
          {v.pulso.leitura ? (
            <FaixaDoPulso slug={agentSlug} leitura={v.pulso.leitura} alturas={v.pulso.alturas} />
          ) : (
            <div aria-hidden style={{ height: '98px' }} />
          )}
        </Bloco>
      ) : null}

      {/* A porta não depende do `/painel`: aparece com o cartão. */}
      <PortaDasConversas fecharHref={fecharHref} />

      {pronto && v.dePe && !v.aplicandoMotor && podePesquisar(agentSlug) ? <LinhaDaPesquisa agentSlug={agentSlug} /> : null}

      <Avisos v={v} />

    </Cartao>
  );
}

export function GavetaNova({ agente, fecharHref, agora }: { agente: Agent; fecharHref: string; agora: number }) {
  const v = usaVidaDoAgente(agente.slug, false);
  const pronto = v.carga === 'pronto';
  const alerta = v.carga === 'indisponivel' || v.falhou || v.semSinal || v.falha !== null;
  const conversa = mostraConversaNoPainel(usePathname() ?? '', useSearchParams()?.toString() ?? '');

  return (
    <div
      className="ck-gv flex min-h-0 flex-auto flex-col overflow-y-auto"
      style={{ gap: 'var(--ck-space-2)', padding: 'var(--ck-space-3)' }}
    >
      <Heroi
        agente={agente}
        agora={agora}
        fecharHref={fecharHref}
        alerta={alerta}
        interruptor={<InterruptorDaSessao v={v} />}
      />

      {conversa ? <CartaoDaConversa agentSlug={agente.slug} /> : null}

      <CartaoDaSessao v={v} agentSlug={agente.slug} fecharHref={fecharHref} />

      {pronto ? (
        <Cartao titulo="Motor e conta">
          {v.painel?.motor ? (
            <Bloco cru>
              <LinhaDoMotor painel={v.painel} trocando={v.aplicandoMotor} fecharHref={fecharHref} />
            </Bloco>
          ) : null}
          {/* A conta Claude é da máquina: no motor Anthropic a gaveta só leva até ela (Rica, 29/11). */}
          {v.painel?.motor?.familia === 'anthropic' ? (
            <Bloco cru>
              <PortaDaConta quotas={v.painel?.quotas} />
            </Bloco>
          ) : (
            <Bloco cru style={{ paddingTop: 'var(--ck-space-2)' }}>
              <BlocoDeCota quotas={v.painel?.quotas} agentSlug={agente.slug} aoAtualizar={v.buscar} modelo={v.painel?.model?.value ? rotulaModelo(v.painel.model.value, v.painel.model.labels) : null} />
            </Bloco>
          )}
        </Cartao>
      ) : null}

      <Cartao rotulo="MCPs">
        <LinkDaGaveta
          href={`${fecharHref}?painel=mcps`}
          className="ck-gv-tracejado ck-veil flex items-center justify-center"
          style={{
            gap: 'var(--ck-space-3)',
            minHeight: '48px',
            borderRadius: 'var(--ck-gv-raio-bloco)',
            fontSize: 'var(--ck-text-sm)',
            fontWeight: 500,
            color: 'var(--ck-text-primary)',
          }}
        >
          <Mais />
          MCPs do agente
        </LinkDaGaveta>
      </Cartao>
    </div>
  );
}
