import type { MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { buildRenderItems, type RenderItem } from '@grupo_borges/cockpit-core/render-items';

import { anexoRecebido, type AnexoPendente } from '../anexo-pendente.ts';
import { ecosRecebidos, type EcoPendente } from '../eco-pendente.ts';
import { textosDoUsuario } from '../textos-do-usuario.ts';
import { temConteudoVisivel } from './conteudo-visivel.ts';
import type { createIncrementalRenderItems } from './render-items-incremental.ts';

/** Só o stream entra na cauda. O incremental reutiliza o array de saída,
 *  então copiamos antes de pendurar as prévias, inclusive no feed vazio. */
export function criaFeedComEco(incremental: ReturnType<typeof createIncrementalRenderItems>) {
  let cache = new Map<string, RenderItem[]>();
  let ordinal = 0;
  let lote: {
    messages: readonly MessagePayload[];
    textos: ReturnType<typeof textosDoUsuario>;
    entregues: Set<string>;
  } | null = null;

  return (
    messages: readonly MessagePayload[],
    pendentes: readonly EcoPendente[],
    anexos: readonly AnexoPendente[],
  ) => {
    const itens = [...incremental.update(messages)];
    if (!pendentes.length && !anexos.length) {
      cache.clear();
      lote = null;
      return { itens, lote };
    }

    // O recibo substitui a prévia antes da baixa no store. Ao sair o envio
    // confirmado, o mesmo lote não pode consumir outro de texto igual.
    if (lote?.messages !== messages) {
      const textos = textosDoUsuario(messages);
      lote = { messages, textos, entregues: ecosRecebidos(pendentes, textos) };
    }
    const { textos, entregues } = lote;
    const previas = [
      ...pendentes.filter(p => !entregues.has(p.id)),
      ...anexos.filter(p => !anexoRecebido(p, textos)),
    ].sort((a, b) => a.emMs - b.emMs);

    const ativas = new Map<string, RenderItem[]>();
    for (const p of previas) {
      // O uuid combina id do envio e estado visível. Confirmar um upload
      // mantém a bolha, mas passar a "rede" ou "incerta" precisa redesenhá-la.
      const uuid = 'aguardandoRede' in p && p.aguardandoRede ? `cc-rede-${p.id}`
        : 'incerta' in p && p.incerta ? `cc-incerta-${p.id}` : `cc-otimista-${p.id}`;
      let bolha = cache.get(uuid);
      if (!bolha) {
        const texto = 'texto' in p ? p.texto : p.legenda || p.nome;
        const payload: MessagePayload = {
          id: --ordinal,
          kind: 'user',
          uuid,
          parent_uuid: null,
          session_id: null,
          is_sidechain: false,
          user_type: 'external',
          timestamp: new Date(p.emMs).toISOString(),
          created_at: p.emMs,
          message: { role: 'user', content: texto },
        };
        bolha = buildRenderItems([payload]).filter(temConteudoVisivel);
      }
      ativas.set(uuid, bolha);
      itens.push(...bolha);
    }
    cache = ativas;
    return { itens, lote };
  };
}
