'use client';

/**
 * A lista do Histórico (rodada 2, agora em lotes de 20): filtros, busca e um
 * bloco só com as linhas de título e tempo. Filtro e busca vão ao servidor; o
 * que já foi lido para cada um fica no cache (`loja-do-historico.ts`), então
 * voltar a um filtro mostra as linhas de antes enquanto o começo é relido.
 *
 * Esqueleto só na primeira leitura de cada filtro/busca. Depois dela, cada
 * estado é dito: o servidor organizando o histórico, a releitura que falhou
 * (com as linhas mantidas), o próximo lote (sozinho perto do fim, ou pelo
 * botão), a falha dele e o fim.
 */
import { useRef, type RefObject } from 'react';
import { AnimatePresence } from 'motion/react';

import type { Conversa } from '@grupo_borges/cockpit-core/api';

import { listaVazia, type FiltroDeConversa } from './conversas';
import { ListaEsqueleto, PontoPendente } from './esqueleto';
import { Busca, Filtros } from './filtros-de-conversa';
import { LinhaDeConversa } from './linha-de-conversa';
import { LISTA_PAROU, type EntradaDoHistorico } from './loja-do-historico';
import { comMotivo, MarcaDoLote } from './marca-do-lote';
import { estadoDoLote } from './paginas-do-historico';
import { Bloco, Cartao, Pilula } from './pecas';
import { usaGatilho } from './usa-rolagem-do-historico';

const NOTA = { fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' } as const;
const RESPIRO = { gap: 'var(--ck-space-2)', padding: 'var(--ck-space-2) var(--ck-space-4)' } as const;

export function ListaDoHistorico({
  raiz,
  entrada,
  linhas,
  congelada,
  provisoria,
  falhaDaBase,
  tentaBase,
  agora,
  filtro,
  escolheFiltro,
  busca,
  buscando,
  mudaBusca,
  aoAbrir,
  carregaMais,
  tentaDeNovo,
}: {
  /** A área que rola: é nela que o próximo lote é vigiado. */
  raiz: RefObject<HTMLDivElement | null>;
  entrada: EntradaDoHistorico | undefined;
  linhas: Conversa[];
  /** A leitura está aberta por cima: nada de lote novo nem aviso novo embaixo. */
  congelada: boolean;
  /** As linhas são as da busca anterior, enquanto a nova não volta. */
  provisoria: boolean;
  /** A leitura de Todas (que diz qual é a conversa de agora) falhou, com outro filtro na tela. */
  falhaDaBase: string | null;
  tentaBase: () => void;
  agora: number;
  filtro: FiltroDeConversa;
  escolheFiltro: (f: FiltroDeConversa) => void;
  busca: string;
  /** A busca digitada ainda não virou pedido, ou o pedido ainda não voltou. */
  buscando: boolean;
  mudaBusca: (v: string) => void;
  aoAbrir: (conversa: Conversa) => void;
  carregaMais: () => void;
  tentaDeNovo: () => void;
}) {
  const marca = useRef<HTMLDivElement>(null);
  const ordem = linhas.map((c) => c.id).join(',');
  const primeira = !provisoria && (!entrada || (!entrada.lida && !entrada.falha));
  const falhouAntes = entrada && !entrada.lida && entrada.falha;
  const lote = entrada ? estadoDoLote(entrada, 'mais', 'revalida') : 'nada';
  usaGatilho({ alvo: marca, raiz, pode: lote === 'mais' && !congelada, aoVer: carregaMais, margem: '0px 0px 320px 0px' });

  return (
    <>
      <Filtros filtro={filtro} escolhe={escolheFiltro} />
      <Busca valor={busca} muda={mudaBusca} ocupado={buscando} />
      {falhaDaBase ? (
        <div className="flex items-center" style={{ gap: 'var(--ck-space-2)' }}>
          <p role="alert" className="min-w-0 flex-1 text-pretty" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>
            {comMotivo('Não consegui saber qual conversa está em uso', falhaDaBase)}
          </p>
          <span className="flex shrink-0">
            <Pilula aoTocar={tentaBase}>Tentar de novo</Pilula>
          </span>
        </div>
      ) : null}
      <Cartao rotulo="Conversas">
        <Bloco style={{ gap: 0, padding: 'var(--ck-space-1) 0' }}>
          {/* Região sempre montada: o leitor de tela anuncia quando o texto entra. */}
          <div role="status">
            {entrada?.indexando && !congelada ? (
              <div className="flex items-center" style={RESPIRO}>
                {entrada.indexacaoParada ? null : <PontoPendente />}
                <p className="min-w-0 flex-1 text-pretty" style={NOTA}>
                  {entrada.indexacaoParada ? 'O servidor ainda está organizando o histórico. Pode faltar conversa aqui.' : 'Organizando o histórico no servidor. A lista ainda pode crescer.'}
                </p>
                {entrada.indexacaoParada ? (
                  <span className="flex shrink-0">
                    <Pilula aoTocar={tentaDeNovo}>Tentar de novo</Pilula>
                  </span>
                ) : null}
              </div>
            ) : null}
          </div>

          {entrada?.lida && entrada.falha?.onde === 'revalida' && !congelada ? (
            <div className="flex items-center" style={RESPIRO}>
              <p role="alert" className="min-w-0 flex-1 text-pretty" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>
                {comMotivo('Não consegui atualizar a lista', entrada.falha.motivo)}
              </p>
              <span className="flex shrink-0">
                <Pilula aoTocar={tentaDeNovo}>Tentar de novo</Pilula>
              </span>
            </div>
          ) : null}

          {falhouAntes ? (
            <div className="flex flex-col items-start" style={RESPIRO}>
              <p role="alert" className="text-pretty" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>
                {comMotivo('Não consegui ler as conversas', entrada.falha?.motivo)}
              </p>
              <Pilula aoTocar={tentaDeNovo}>Tentar de novo</Pilula>
            </div>
          ) : primeira ? (
            <ListaEsqueleto />
          ) : (
            <div className="relative flex flex-col" aria-busy={provisoria || undefined}>
              <AnimatePresence mode="popLayout">
                {linhas.map((c) => (
                  <LinhaDeConversa key={c.id} conversa={c} agora={agora} ordem={ordem} aoAbrir={() => aoAbrir(c)} />
                ))}
              </AnimatePresence>
              {linhas.length === 0 && lote !== 'mais' && lote !== 'carregando' && !entrada?.indexando && !provisoria ? (
                <p role="status" style={{ padding: 'var(--ck-space-3) var(--ck-space-4)', ...NOTA }}>
                  {listaVazia(filtro, busca)}
                </p>
              ) : null}
            </div>
          )}

          <MarcaDoLote
            alvo={marca}
            estado={lote}
            rotulo="Carregar mais conversas"
            fim={busca.trim() ? 'Não há mais resultados.' : 'Não há conversas mais antigas.'}
            falha={comMotivo('Não consegui ler mais conversas', entrada?.falha?.motivo)}
            mudou={entrada?.falha?.motivo === LISTA_PAROU ? LISTA_PAROU : 'A lista mudou no servidor desde a última leitura.'}
            recarregar="Recarregar do início"
            aoCarregar={carregaMais}
            aoTentar={tentaDeNovo}
          />
        </Bloco>
      </Cartao>
    </>
  );
}
