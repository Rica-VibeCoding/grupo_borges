'use client';

/**
 * A fileira de conversas da gaveta (F16, protótipo aprovado pelo Rica em
 * 01/10): a porta do Histórico, rotulada "Conversas" (pedido do Rica em 02/10).
 *
 * **06/12 — a Nova conversa desceu para a faixa acima do composer** (Rica,
 * prévia A; `shell/nova-da-faixa.tsx`), com o mesmo comportamento que tinha
 * aqui. A porta fica sozinha na fileira, na largura toda.
 */
import { IconeHistorico } from '../shell/icones';
import { LinkDaGaveta } from '../shell/vista-da-gaveta';

export function PortaDasConversas({ fecharHref }: { fecharHref: string }) {
  return (
    <div className="flex">
      <LinkDaGaveta
        href={`${fecharHref}?painel=conversas`}
        className="ck-gv-pilula-contorno ck-veil flex flex-1 items-center justify-center"
        style={{
          gap: 'var(--ck-space-2)',
          minHeight: '52px',
          padding: '0 var(--ck-space-3)',
          borderRadius: 'var(--ck-radius-pill)',
          fontSize: 'var(--ck-text-sm)',
          whiteSpace: 'nowrap',
          color: 'var(--ck-text-secondary)',
        }}
      >
        <IconeHistorico tamanho={16} />
        Conversas
      </LinkDaGaveta>
    </div>
  );
}
