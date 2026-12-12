import { dentroDoPrazo, type EnvioGuardado, type EsperaRede } from '../../lib/aguarda-rede.ts';
import { normalizaTextoDoEco, type FaseEnvio } from '../../lib/envio.ts';
import type { MensagemReal } from '../../lib/eco-pendente.ts';
import { MARCA_VOZ } from '../../lib/leitura-do-envio.ts';
import { semEnvelopeDeColagem } from '../feed/anexo-imagem.ts';
import { enfileira, FILA_VAZIA, retira, type EstadoDaFila, type ItemDaFila } from './fila-de-envio.ts';

type Guarda = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;
export type Copia = ItemDaFila & { emMs?: number } & (
  | { estado: 'recusada' | 'incerta' }
  | { estado: 'sem-resposta'; rede: EsperaRede }
);
type Lista = {
  fila: EstadoDaFila;
  copias: Copia[];
  ativa: string | null;
  erro: boolean;
};
// Tipo explícito: `ReturnType<typeof criaPendencias>` dentro dela mesma quebra o `next build`.
type Origem = { slug: string; sessao: string | null; ler: () => Lista; retirar: (id: string) => unknown };
export const SEM_PENDENCIAS: Lista = { fila: FILA_VAZIA, copias: [], ativa: null, erro: false };

function itemValido(item: ItemDaFila) {
  return item && typeof item.id === 'string' && typeof item.texto === 'string' &&
    (item.origem === 'text' || item.origem === 'stt');
}

function restaurar(chave: string, guarda?: Guarda): Lista {
  try {
    const salvo = (guarda ?? window.localStorage).getItem(chave);
    if (!salvo) return SEM_PENDENCIAS;
    const { itens, copias } = JSON.parse(salvo);
    if (!Array.isArray(itens) || !Array.isArray(copias)) return SEM_PENDENCIAS;
    const fila = itens.filter(itemValido);
    const recuperadas: Copia[] = [];
    let ativa: string | null = null;
    for (const copia of copias) {
      if (!itemValido(copia)) continue;
      if (copia.estado === 'sem-resposta') {
        const { rede, ...item } = copia;
        if (ativa || typeof rede?.chave !== 'string' || !rede.chave ||
            !Number.isFinite(rede.desde) || !dentroDoPrazo(rede, Date.now())) {
          recuperadas.push({ ...item, estado: 'incerta' });
          continue;
        }
        ativa = copia.id;
      } else if (copia.estado !== 'recusada' && copia.estado !== 'incerta') continue;
      recuperadas.push(copia);
    }
    return {
      ...SEM_PENDENCIAS, ativa,
      fila: { itens: fila, pausa: fila.length ? 'restaurada' : null },
      copias: recuperadas,
    };
  } catch {
    return SEM_PENDENCIAS;
  }
}

export function criaPendencias(slug: string, sessao: string | null, guarda?: Guarda) {
  const chaveDa = (id: string | null) => `ck:pendencias:v1:${JSON.stringify([slug, id])}`;
  const chave = chaveDa(sessao);
  let lista = restaurar(chave, guarda);
  const ouvintes = new Set<() => void>();

  function salvar(fila: EstadoDaFila, copias = lista.copias, ativa = lista.ativa) {
    if (fila === lista.fila && copias === lista.copias && ativa === lista.ativa) return;
    let erro = false;
    try {
      const destino = guarda ?? window.localStorage;
      if (fila.itens.length || copias.length) {
        destino.setItem(chave, JSON.stringify({ itens: fila.itens, copias }));
      } else destino.removeItem(chave);
    } catch {
      erro = true;
    }
    // Sem espaço para enfileirar, o campo continua dono do texto. Um POST
    // já iniciado ainda precisa da cópia em memória, mesmo sem armazenamento.
    const entrouNaFila = fila.itens.length > lista.fila.itens.length;
    lista = erro && entrouNaFila ? { ...lista, erro } : { fila, copias, ativa, erro };
    for (const ouvir of ouvintes) ouvir();
    return !erro;
  }

  function retirar(id: string) {
    salvar(retira(lista.fila, id).estado, lista.copias.filter(c => c.id !== id),
      lista.ativa === id ? null : lista.ativa);
  }

  return {
    slug, sessao,
    ler: () => lista,
    assinar(ouvir: () => void) {
      ouvintes.add(ouvir);
      return () => { ouvintes.delete(ouvir); };
    },
    // Entre conversas só acompanha o controle a tentativa ainda sem resposta.
    // Fila e recusas continuam na conversa de origem.
    recuperarProvisorias(anterior?: Origem): void {
      const origem = anterior?.slug === slug ? anterior : undefined;
      if (origem?.sessao === sessao) return;
      const antiga = origem?.ler();
      const ativa = antiga?.copias.find(c => c.id === antiga.ativa);
      if (origem?.sessao && ativa?.estado === 'incerta') {
        const copias = [...lista.copias.filter(c => c.id !== ativa.id), ativa];
        if (salvar(lista.fila, copias, ativa.id)) origem.retirar(ativa.id);
      }
      if (!sessao) return;
      const provisoria = chaveDa(null);
      const antes = origem?.sessao === null ? origem.ler() : restaurar(provisoria, guarda);
      if (!antes.fila.itens.length && !antes.copias.length) return;
      const ids = new Set([...lista.fila.itens, ...lista.copias].map(i => i.id));
      const itens = [...lista.fila.itens, ...antes.fila.itens.filter(i => !ids.has(i.id))];
      const copias = [...lista.copias, ...antes.copias.filter(i => !ids.has(i.id))];
      if (salvar({ itens, pausa: itens.length ? 'restaurada' : null }, copias, antes.ativa ?? lista.ativa)) {
        try { (guarda ?? window.localStorage).removeItem(provisoria); } catch { /* cópia já salva */ }
      }
    },
    enfileirar: (item: ItemDaFila) => salvar(enfileira(lista.fila, item)),
    definirFila: (fila: EstadoDaFila) => salvar(fila),
    retirar,
    // Na mesma gravação, sai da espera e vira cópia. Se a página cair até
    // o recibo, não há prova de recusa e a cópia não pode voltar à drenagem.
    iniciar(item: ItemDaFila, emMs = Date.now()) {
      const copias = lista.copias.filter(c => c.id !== item.id);
      copias.push({ ...item, estado: 'incerta', emMs });
      salvar(retira(lista.fila, item.id).estado, copias, item.id);
    },
    conciliar(mensagens: readonly MensagemReal[]) {
      const { copias, fila, ativa } = lista;
      const ecos = mensagens.map(m => ({
        texto: normalizaTextoDoEco(semEnvelopeDeColagem(m.texto)), emMs: m.criadoEmMs,
      }));
      const restantes: Copia[] = [];
      const consumidos = new Map<string, number>();
      for (const copia of copias) {
        if (copia.estado === 'recusada') {
          restantes.push(copia);
          continue;
        }
        const texto = normalizaTextoDoEco(copia.origem === 'stt' ? MARCA_VOZ + copia.texto : copia.texto);
        // Uma ocorrência só quita uma cópia, inclusive no próximo replay.
        const desde = Math.max(copia.emMs ?? 0, consumidos.get(texto) ?? 0);
        const eco = ecos.find(m => m.texto === texto && m.emMs >= desde);
        if (eco) consumidos.set(texto, eco.emMs + 1);
        else restantes.push(desde > (copia.emMs ?? 0) ? { ...copia, emMs: desde } : copia);
      }
      if (restantes.length !== copias.length) {
        salvar(fila, restantes, restantes.some(c => c.id === ativa) ? ativa : null);
      }
    },
    espera(): EnvioGuardado | undefined {
      const copia = lista.copias.find(c => c.id === lista.ativa);
      return copia?.estado === 'sem-resposta' ? copia : undefined;
    },
    reagir(fase: FaseEnvio, rede?: EsperaRede) {
      const { ativa, fila, copias } = lista;
      if (!ativa) return;
      if (fase === 'confirmado') retirar(ativa);
      if (rede) {
        salvar(fila, copias.map(c => c.id === ativa ? { ...c, estado: 'sem-resposta', rede } : c));
      } else if (fase === 'enviando' || fase === 'nao-confirmado') {
        // Antes do próximo POST a cópia volta a ser incerta. Se a página cair
        // durante a entrega, não há autorização para outra tentativa automática.
        const copia = copias.find(c => c.id === ativa);
        if (copia?.estado !== 'sem-resposta') return;
        const { rede: _, ...item } = copia;
        salvar(fila, copias.map(c => c === copia ? { ...item, estado: 'incerta' } : c));
      } else if (fase === 'falhou') {
        salvar(fila, copias.map(c => c.id === ativa ? { ...c, estado: 'recusada' } : c));
      }
    },
  };
}
