'use client';

/**
 * As abas da tela Abertos. Trocar de aba só muda o `?m=` — o `loading.tsx` não
 * reaparece —, então a aba tocada acende no toque (`useOptimistic`), como a
 * linha da tropa, e a URL alcança a tela atrás. Até lá o conteúdo embaixo é o
 * da máquina anterior: fica esmaecido e inerte, para nenhum Fechar agir nela
 * sob o nome da outra.
 */
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { createContext, useContext, useOptimistic, useTransition, type ReactNode } from 'react';

import { cliqueSimples } from '@/components/shell/contexto-da-superficie';
import { MIOLO_ACESO, MIOLO_DA_PASTILHA, TRILHO_DA_PASTILHA } from '@/components/shell/pastilha-do-chrome';
import { conteudoEmTransito } from '@/lib/conteudo-em-transito';

type Troca = { acesa: string | undefined; pendente: boolean; escolhe: (id: string, href: string) => void };

const Contexto = createContext<Troca | null>(null);

/** Envolve o cabeçalho com as abas e o conteúdo da aba. */
export function TrocaDeAba({ atual, children }: { atual: string | undefined; children: ReactNode }) {
  const router = useRouter();
  const [acesa, acende] = useOptimistic(atual);
  const [pendente, transicao] = useTransition();
  const escolhe = (id: string, href: string) =>
    transicao(() => {
      acende(id);
      router.push(href);
    });

  return <Contexto.Provider value={{ acesa, pendente, escolhe }}>{children}</Contexto.Provider>;
}

export function ConteudoDaAba({ children }: { children: ReactNode }) {
  const pendente = useContext(Contexto)?.pendente ?? false;
  const { style, ...atributos } = conteudoEmTransito(pendente);
  return (
    <div {...atributos} className="flex flex-col" style={{ ...style, gap: 'var(--ck-space-3)' }}>
      {children}
    </div>
  );
}

export function AbasDasMaquinas({ abas }: { abas: { id: string; nome: string }[] }) {
  const troca = useContext(Contexto);

  return (
    <nav aria-label="Escolher máquina" className="flex self-start" style={{ ...TRILHO_DA_PASTILHA, gap: '2px' }}>
      {abas.map((m) => {
        const href = `/abertos?m=${encodeURIComponent(m.id)}`;
        const acesa = m.id === troca?.acesa;
        return (
          <Link
            key={m.id}
            href={href}
            onClick={(e) => {
              if (!troca || !cliqueSimples(e)) return;
              e.preventDefault();
              troca.escolhe(m.id, href);
            }}
            aria-current={acesa ? 'page' : undefined}
            className="flex items-center"
            style={{
              ...MIOLO_DA_PASTILHA,
              background: acesa ? MIOLO_ACESO : 'transparent',
              color: acesa ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)',
            }}
          >
            {m.nome}
          </Link>
        );
      })}
    </nav>
  );
}
