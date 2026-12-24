'use client';

/**
 * A pílula de tokens — o tamanho do contexto da sessão, na ponta direita do
 * topo do chat (saiu da faixa do composer em 28/09).
 *
 * O NÚMERO É O TAMANHO, NÃO A FRAÇÃO (Rica, 16/08: *"sem teto, só tokens"*).
 * Ela não muda de cor aos 30%, não desenha barra e não compara com nada: a
 * leitura contra o teto já existe na tropa e na gaveta, em percentual, e repetir
 * aquele julgamento aqui embaixo seria dizer a mesma coisa duas vezes com peso
 * diferente. Aqui é só quanto contexto está em pé agora.
 *
 * Milhares, três casas, sem sufixo — o pedido foi literal ("tipo 155, só 3 casas
 * e nada mais"). Não trunco em 999: passar disso exige a janela de 1M cheia, e
 * mostrar 999 no lugar de 1000 seria trocar um dígito a mais por um número
 * falso.
 *
 * `ck-tabular` não é enfeite: o valor troca a cada turno e sem largura fixa de
 * dígito ele dança na horizontal ao lado do seletor de motor.
 *
 * Bebe da frota VIVA (`usaFrota`), não de prop do servidor — o composer não
 * remonta a cada turno (nem a barra do topo), e o número do retrato de navegação congelaria no valor
 * de quando a página abriu. É o mesmo motivo da `statusline-ao-vivo.tsx`.
 *
 * À ESQUERDA, QUANTAS VEZES O CHECKPOINT JÁ RODOU (Rica, 24/12). O tamanho cai a
 * cada Checkpoint e sozinho esconde que a conversa vem de longe; os dois números
 * são a mesma leitura, por isso moram na mesma pílula. Zero não aparece.
 */
import { usaFrota } from './frota-provider';
import { IconeReenviar } from './icones';

export function PilulaDeTokens({ agentSlug }: { agentSlug: string }) {
  const { agents } = usaFrota();
  const agente = agents.find((a) => a.slug === agentSlug);
  const tokens = agente?.context_tokens;
  const rodadas = agente?.checkpoints ?? 0;
  // ZERO TAMBÉM É AUSÊNCIA, não medida. O back soma os quatro campos com `or 0`,
  // então sessão recém-aberta e campo renomeado no harness caem os dois em zero
  // — e "0" na tela afirmaria contexto vazio com a mesma cara de quem mediu.
  // O falsy cobre junto o `undefined` da janela em que a API ainda não
  // reiniciou, que sem guarda nenhuma derrubava a página em 500.
  // Logo depois do Checkpoint ainda não há medida, e a contagem fica sozinha.
  if (!tokens && !rodadas) return null;

  const emTexto = [
    rodadas ? `Checkpoint rodou ${rodadas} ${rodadas === 1 ? 'vez' : 'vezes'} nesta conversa` : null,
    tokens ? `${tokens.toLocaleString('pt-BR')} tokens no contexto da sessão` : null,
  ]
    .filter(Boolean)
    .join('; ');

  return (
    <span
      className="ck-tabular inline-flex shrink-0 items-center"
      role="img"
      aria-label={emTexto}
      title={emTexto}
      // Mesma família da pílula da conversa, do outro lado da faixa: o vidro
      // escuro da cápsula sem desfoque, o mesmo respiro e a mesma entrelinha,
      // tudo em token (§9.15). Com 13px as duas têm a mesma altura e se leem
      // como par; a mono segue porque número é a voz da máquina (§4).
      style={{
        gap: 'var(--ck-space-2)',
        padding: 'var(--ck-space-1) var(--ck-space-3)',
        borderRadius: 'var(--ck-radius-pill)',
        border: '1px solid var(--ck-conversa-pilula-fio)',
        backgroundColor: 'var(--ck-conversa-pilula)',
        fontFamily: 'var(--ck-font-mono)',
        fontSize: 'var(--ck-text-sm)',
        color: 'var(--ck-text-secondary)',
        lineHeight: 'var(--ck-leading-hero)',
      }}
    >
      {rodadas ? (
        <span className="inline-flex items-center" style={{ gap: 'var(--ck-space-1)' }}>
          <IconeReenviar tamanho={12} />
          {rodadas}
        </span>
      ) : null}
      {rodadas && tokens ? <span>·</span> : null}
      {tokens ? <span>{Math.round(tokens / 1000)}</span> : null}
    </span>
  );
}
