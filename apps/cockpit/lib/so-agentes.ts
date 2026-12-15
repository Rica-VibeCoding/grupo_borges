/**
 * Vista restrita do cockpit: um link que mostra só alguns agentes — 15/12.
 *
 * Nasceu para a Dani abrir no celular só a Bambuzinha. Quem visita
 * `/so/<slug>[,<slug>…]` ganha o cookie e passa a ver só esses agentes; a
 * tropa filtra e as outras telas voltam para o primeiro da lista.
 * `/so/todos` desfaz. É atalho, não tranca: a API continua aberta a quem está
 * na Tailscale (decisão do Rica, que aceitou isso).
 */
export const COOKIE_SO = 'ck_so';

export function leSo(valor: string | undefined | null): string[] {
  return (valor ?? '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean);
}

/** Para onde mandar quem está na vista restrita, ou `null` se a rota pode. */
export function desvioDoSo(pathname: string, so: string[]): string | null {
  if (so.length === 0) return null;
  const [, raiz, slug] = pathname.split('/');
  if ((raiz === 'agente' || raiz === 'conversa') && so.includes(decodeURIComponent(slug ?? ''))) {
    return null;
  }
  return `/agente/${encodeURIComponent(so[0])}`;
}
