'use client';

/**
 * A LEITURA de uma conversa do Histórico — rodada 2 (Rica, 01/10): olhar não é
 * trocar. Título, "3h atrás, 24 turnos", a nota de onde parou e as últimas
 * mensagens no desenho do chat (Rica em balão, agente em markdown leve), lidas
 * do JSONL pela API (`/leitura`) sem tocar no agente. O rodapé, com as ações e
 * o Continuar esta, chega pronto do painel.
 *
 * O título e o resumo saem da lista e aparecem no ato; só as mensagens esperam
 * a rede, em esqueleto — e só na primeira vez: reabrir mostra o que já foi
 * lido (`loja-da-leitura.ts`). Vêm as 20 mais novas; subir até o topo delas
 * (ou o botão, pelo toque ou teclado) traz as 20 anteriores por cima, com o
 * texto à vista parado no lugar. O título é o da linha tocada (`layoutId`): enquanto a
 * leitura está aberta ele é o "líder"; ao fechar vira texto comum e o da linha
 * volta a ser o dono, e é a Motion que leva um ao outro.
 */
import type { ReactNode, RefObject } from 'react';
import { useRef } from 'react';
import { AnimatePresence, motion } from 'motion/react';

import type { Conversa } from '@grupo_borges/cockpit-core/api';

import { AssistantMarkdown } from '@/components/renderers/markdown';

import { descreveTrava, resumoDaLeitura } from './conversas';
import { MensagensEsqueleto } from './esqueleto';
import { idDoTitulo } from './linha-de-conversa';
import { CONVERSA_PAROU, type EntradaDaLeitura } from './loja-da-leitura';
import { comMotivo, MarcaDoLote } from './marca-do-lote';
import { estadoDoLote } from './paginas-do-historico';
import { Bloco } from './pecas';
import { CALMA, ENTRADA } from './ritmo-do-historico';
import { usaAncoraAoAntepor, usaGatilho } from './usa-rolagem-do-historico';
import { usaLeituraDoHistorico } from './usa-leitura-do-historico';

const ESTILO_DO_TITULO = { fontSize: 'var(--ck-text-lg)', fontWeight: 600, lineHeight: 1.25, color: 'var(--ck-text-primary)' } as const;
const TEXTO = { fontSize: 'var(--ck-text-base)', lineHeight: 'var(--ck-leading-body)', color: 'var(--ck-text-primary)', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' } as const;

type Acoes = { anteriores: () => void; continua: () => void; tentaDeNovo: () => void };

/** O que a ponta de cima diz enquanto pula páginas só de ferramentas. */
function notaDosSaltos(e: EntradaDaLeitura): string {
  if (e.falha || e.pulados === 0) return '';
  if (e.procuraParada) return `${e.pulados === 1 ? 'O trecho anterior só tinha' : `Os ${e.pulados} trechos anteriores só tinham`} ferramentas, sem mensagem de texto.`;
  return e.ida === 'anteriores' ? 'Pulando trechos só com ferramentas…' : '';
}

function Mensagens({ entrada, raiz, acoes }: { entrada: EntradaDaLeitura; raiz: RefObject<HTMLDivElement | null>; acoes: Acoes }) {
  const marca = useRef<HTMLDivElement>(null);
  const { mensagens } = entrada;
  const total = mensagens.length;
  // Recarregar (depois de cursor recusado) é a ida 'primeira' com mensagens na mão: o botão fica, ocupado.
  const recarregando = entrada.ida === 'primeira';
  const lote = recarregando ? 'carregando' : estadoDoLote({ ...entrada, fim: entrada.proximo === null && !entrada.antigasForaDoAlcance, paginas: entrada.lotes }, 'anteriores');
  // A leitura abre com o topo à vista: só a mão que sobe de novo pede o lote
  // seguinte; a procura parada depois de muitos trechos vazios espera o botão.
  usaGatilho({ alvo: marca, raiz, pode: lote === 'mais' && !entrada.procuraParada, aoVer: acoes.anteriores, margem: '240px 0px 0px 0px', exigeSaida: true });
  return (
    <>
      <MarcaDoLote
        alvo={marca}
        estado={lote}
        rotulo={recarregando ? 'Recarregar mensagens' : entrada.procuraParada ? 'Continuar procurando' : 'Carregar mensagens anteriores'}
        // Só ferramentas até o começo: o fim diz que não há texto, no mesmo status que recebe o foco.
        fim={total === 0 ? 'Nenhuma mensagem de texto nesta conversa.' : 'Começo da conversa.'}
        falha={comMotivo(entrada.falha?.onde === 'anteriores' ? 'Não consegui ler as mensagens anteriores' : 'Não consegui atualizar as mensagens', entrada.falha?.motivo)}
        mudou={entrada.falha?.motivo === CONVERSA_PAROU ? CONVERSA_PAROU : 'A conversa mudou no servidor desde que foi aberta.'}
        recarregar="Recarregar mensagens"
        nota={notaDosSaltos(entrada)}
        aoCarregar={entrada.procuraParada ? acoes.continua : acoes.anteriores}
        aoTentar={acoes.tentaDeNovo}
      />
      {entrada.antigasForaDoAlcance ? (
        <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>As mensagens mais antigas ficam de fora.</p>
      ) : null}
      {total === 0 && lote === 'nada' ? (
        <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>Nenhuma mensagem de texto nesta conversa.</p>
      ) : null}
      {/* A chave conta do fim: lote que entra por cima não remonta as de baixo. */}
      {mensagens.map((m, i) =>
        m.papel === 'rica' ? (
          <p key={m.id ?? `f${total - i}`} className="self-end" style={{ ...TEXTO, maxWidth: '85%', padding: 'var(--ck-space-2) var(--ck-space-3)', borderRadius: '14px', background: 'var(--ck-gv-pilula)' }}>
            {m.texto}
          </p>
        ) : (
          <AssistantMarkdown key={m.id ?? `f${total - i}`} leve>
            {m.texto}
          </AssistantMarkdown>
        ),
      )}
    </>
  );
}

export function LeituraDoHistorico({
  agentSlug,
  conversa,
  agora,
  lider,
  nomeDoAgente,
  rodape,
}: {
  agentSlug: string;
  conversa: Conversa;
  agora: number;
  /** A leitura está aberta: o título dela é o dono do `layoutId`. */
  lider: boolean;
  nomeDoAgente: (slug: string) => string;
  rodape: ReactNode;
}) {
  const { entrada, acoes, tentaDeNovo } = usaLeituraDoHistorico(agentSlug, conversa);
  const fase = entrada?.lida ? 'pronto' : entrada?.falha && entrada.ida === null ? 'falhou' : 'carregando';
  const rolagem = useRef<HTMLDivElement>(null);
  usaAncoraAoAntepor(rolagem, entrada?.lotes ?? 0);

  return (
    <div className="flex min-h-0 flex-auto flex-col" style={{ gap: 'var(--ck-space-2)' }}>
      <motion.div ref={rolagem} layoutScroll className="flex min-h-0 flex-auto flex-col overflow-y-auto" style={{ gap: 'var(--ck-space-4)', overflowAnchor: 'none' }}>
        <div className="flex flex-col" style={{ gap: 'var(--ck-space-1)', padding: '0 var(--ck-space-1)' }}>
          {lider ? (
            <motion.h3 key="lider" layoutId={idDoTitulo(conversa.id)} layoutDependency={lider} transition={CALMA} style={ESTILO_DO_TITULO}>
              {conversa.titulo}
            </motion.h3>
          ) : (
            <h3 key="sombra" style={ESTILO_DO_TITULO}>
              {conversa.titulo}
            </h3>
          )}
          <span className="ck-tabular" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
            {resumoDaLeitura(conversa, agora)}
          </span>
        </div>

        {conversa.nota ? (
          <Bloco>
            <span style={{ fontSize: 'var(--ck-text-sm)', fontWeight: 600, color: 'var(--ck-text-secondary)' }}>Onde parou</span>
            <p style={TEXTO}>{conversa.nota}</p>
          </Bloco>
        ) : null}

        {conversa.bloqueada ? (
          <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)', padding: '0 var(--ck-space-1)' }}>
            {descreveTrava(conversa, nomeDoAgente)}: sem continuar nem excluir até ela fechar lá.
          </p>
        ) : null}

        <div className="grid grid-cols-[minmax(0,1fr)]" style={{ padding: '0 var(--ck-space-1)' }}>
          <AnimatePresence initial={false}>
            <motion.div
              key={fase}
              className="flex flex-col"
              style={{ gridArea: '1 / 1', gap: 'var(--ck-space-3)' }}
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0 }}
              transition={ENTRADA}
            >
              {fase === 'carregando' ? <MensagensEsqueleto /> : null}
              {fase === 'pronto' && entrada ? <Mensagens entrada={entrada} raiz={rolagem} acoes={acoes} /> : null}
              {fase === 'falhou' ? (
                <div className="flex flex-col items-start" style={{ gap: 'var(--ck-space-2)' }}>
                  <p role="alert" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-state-attention)' }}>
                    {comMotivo('Não consegui ler as mensagens', entrada?.falha?.motivo)}
                  </p>
                  <button type="button" onClick={tentaDeNovo} className="ck-gv-pilula ck-veil ck-foco-fio" style={{ minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-4)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}>
                    Tentar de novo
                  </button>
                </div>
              ) : null}
            </motion.div>
          </AnimatePresence>
        </div>
      </motion.div>

      <div className="flex shrink-0 flex-col" style={{ gap: 'var(--ck-space-2)', paddingTop: 'var(--ck-space-1)' }}>
        {rodape}
      </div>
    </div>
  );
}
