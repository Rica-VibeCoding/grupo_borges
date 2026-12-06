'use client';

// O `/encerrar` no feed: no lugar do ritual inteiro como fala do Rica, uma
// divisa de ponta a ponta na tinta do botão encerrar da faixa — marca onde a
// sessão fechou sem parecer mensagem. Fechada por padrão; o toque abre o texto
// (Rica, 06/12, prévia B).

import { useId, useState } from 'react';

import { Chevron } from '../renderers/linha-execucao';

const FIO = { flex: 1, height: 1, background: 'var(--ck-fx-encerrar-fio)' };

export function MarcoDoEncerrar({ texto }: { texto: string }) {
  const [aberto, setAberto] = useState(false);
  const idCorpo = useId();

  return (
    <div className="flex flex-col self-stretch" style={{ gap: 'var(--ck-space-2)' }}>
      <div className="flex items-center" style={{ gap: 'var(--ck-space-3)' }}>
        <span aria-hidden style={FIO} />
        <button
          type="button"
          onClick={() => setAberto((a) => !a)}
          aria-expanded={aberto}
          aria-controls={idCorpo}
          className="flex items-center"
          style={{
            gap: 'var(--ck-space-2)',
            minHeight: 'var(--ck-touch-min)',
            padding: '0 var(--ck-space-3)',
            background: 'none',
            color: 'var(--ck-text-secondary)',
            fontSize: 'var(--ck-text-sm)',
          }}
        >
          <span
            style={{
              padding: '0.25rem var(--ck-space-3)',
              borderRadius: 'var(--ck-radius-pill)',
              background: 'var(--ck-fx-encerrar-fundo)',
              border: '1px solid var(--ck-fx-encerrar-fio)',
              color: 'var(--ck-text-primary)',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 'var(--ck-space-2)',
            }}
          >
            sessão encerrada por você
            <Chevron aberto={aberto} />
          </span>
        </button>
        <span aria-hidden style={FIO} />
      </div>
      {aberto ? (
        <div
          id={idCorpo}
          style={{
            background: 'var(--ck-surface-nav)',
            borderLeft: '2px solid var(--ck-fx-encerrar-fio)',
            borderRadius: '0 var(--ck-radius-frame) var(--ck-radius-frame) 0',
            padding: 'var(--ck-space-3)',
            color: 'var(--ck-text-secondary)',
            fontSize: 'var(--ck-text-sm)',
            lineHeight: 1.5,
            whiteSpace: 'pre-wrap',
            overflowWrap: 'anywhere',
            maxHeight: '16rem',
            overflowY: 'auto',
          }}
        >
          {texto}
        </div>
      ) : null}
    </div>
  );
}
