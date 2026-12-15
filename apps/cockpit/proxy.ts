import { NextResponse, type NextRequest } from 'next/server';

import { COOKIE_SO, desvioDoSo, leSo } from '@/lib/so-agentes';

// Vista restrita (`lib/so-agentes.ts`): `/so/<slugs>` grava o cookie, e com ele
// toda tela fora dos agentes liberados volta para o primeiro deles.
export default function proxy(req: NextRequest) {
  const { pathname } = req.nextUrl;

  if (pathname.startsWith('/so/')) {
    const so = leSo(decodeURIComponent(pathname.slice('/so/'.length)));
    const todos = so.length === 0 || so[0] === 'todos';
    const res = NextResponse.redirect(new URL(todos ? '/' : `/agente/${encodeURIComponent(so[0])}`, req.nextUrl));
    if (todos) res.cookies.delete(COOKIE_SO);
    else res.cookies.set(COOKIE_SO, so.join(','), { path: '/', maxAge: 60 * 60 * 24 * 400, sameSite: 'lax' });
    return res;
  }

  const desvio = desvioDoSo(pathname, leSo(req.cookies.get(COOKIE_SO)?.value));
  return desvio ? NextResponse.redirect(new URL(desvio, req.nextUrl)) : NextResponse.next();
}

export const config = {
  matcher: ['/((?!api|_next/static|_next/image|.*\\.[a-z0-9]+$).*)'],
};
