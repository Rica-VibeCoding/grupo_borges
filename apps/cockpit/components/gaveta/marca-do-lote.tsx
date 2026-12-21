'use client';

/**
 * A ponta de uma lista em lotes — embaixo na lista de conversas, em cima nas
 * mensagens da leitura. É também o marcador que o `usaGatilho` observa: perto
 * da vista, o próximo lote vem sozinho; o botão faz o mesmo pelo toque ou pelo
 * teclado. Cada estado é dito em texto: carregando (o rótulo fica, com o ponto
 * pendente), falhou (o motivo e Tentar de novo), cursor recusado (a lista
 * mudou; recarregar é explícito) e fim.
 */
import { useEffect, useRef, type RefObject } from 'react';

import { PontoPendente } from './esqueleto';
import type { EstadoDoLote } from './paginas-do-historico';

const BOTAO = { gap: 'var(--ck-space-2)', minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-4)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' } as const;
const NOTA = { fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' } as const;

/** "Motivo: detalhe", sem dois-pontos pendurados quando não há detalhe. */
export const comMotivo = (texto: string, motivo?: string | null) => (motivo?.trim() ? `${texto}: ${motivo.trim()}` : `${texto}.`);

export function MarcaDoLote({
  alvo,
  estado,
  rotulo,
  fim,
  falha,
  mudou,
  recarregar,
  nota,
  aoCarregar,
  aoTentar,
}: {
  alvo: RefObject<HTMLDivElement | null>;
  estado: EstadoDoLote;
  /** O que o botão traz: "Carregar mais conversas", "Carregar mensagens anteriores". */
  rotulo: string;
  fim: string;
  /** O que falhou, já com o motivo. */
  falha: string;
  /** Por que o cursor foi recusado, dito para quem lê. */
  mudou: string;
  recarregar: string;
  /** O que a ida está fazendo além do rótulo ("pulando trechos só com ferramentas").
   *  Quem passa string (mesmo vazia) ganha uma região de status sempre montada. */
  nota?: string;
  aoCarregar: () => void;
  aoTentar: () => void;
}) {
  const fimRef = useRef<HTMLParagraphElement>(null);
  const tinhaFoco = useRef(false);
  const ocupado = estado === 'carregando';
  const comBotao = estado === 'mais' || ocupado || estado === 'falhou' || estado === 'cursor';

  // Um botão só, sempre o mesmo elemento: carregar, ocupado, tentar de novo e
  // recarregar trocam rótulo e ação, e o foco de quem usa teclado fica nele.
  // Se o botão some (fim), o foco desce para o texto do fim, não para o body.
  useEffect(() => {
    if (comBotao || !tinhaFoco.current) return;
    tinhaFoco.current = false;
    const solto = !document.activeElement || document.activeElement === document.body;
    if (solto) fimRef.current?.focus({ preventScroll: true });
  }, [comBotao]);

  if (estado === 'nada') return null;
  const aviso = estado === 'falhou' ? falha : estado === 'cursor' ? mudou : null;
  const acao = estado === 'falhou' ? aoTentar : estado === 'cursor' ? aoTentar : ocupado ? undefined : aoCarregar;
  const texto = estado === 'falhou' ? 'Tentar de novo' : estado === 'cursor' ? recarregar : rotulo;
  return (
    <div ref={alvo} className="flex flex-col items-center text-center" style={{ gap: 'var(--ck-space-2)', padding: 'var(--ck-space-2) var(--ck-space-3)' }}>
      {aviso ? (
        <p role="alert" className="text-pretty" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>
          {aviso}
        </p>
      ) : null}
      {nota !== undefined && comBotao ? (
        <p role="status" className={nota ? 'text-pretty' : 'sr-only'} style={NOTA}>
          {nota}
        </p>
      ) : null}
      {comBotao ? (
        <button
          type="button"
          onClick={acao}
          onFocus={() => (tinhaFoco.current = true)}
          // Sair pela mão (Tab, clique) tem destino; o botão sumindo não tem.
          onBlur={(e) => {
            if (e.relatedTarget) tinhaFoco.current = false;
          }}
          aria-busy={ocupado}
          aria-disabled={ocupado}
          className="ck-gv-pilula ck-veil ck-foco-fio flex items-center justify-center"
          style={BOTAO}
        >
          {ocupado ? <PontoPendente /> : null}
          {texto}
        </button>
      ) : (
        <p ref={fimRef} role="status" tabIndex={-1} style={NOTA}>
          {fim}
        </p>
      )}
    </div>
  );
}
