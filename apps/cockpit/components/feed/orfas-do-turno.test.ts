import assert from 'node:assert/strict';
import { describe, it } from 'node:test';

import type { ContentPart, MessagePayload } from '@grupo_borges/cockpit-core/messages-types';
import { buildToolResultLookup } from '@grupo_borges/cockpit-core/render-items';

import { indiceDaFalaComCursor } from '../../lib/escrita-viva.ts';
import { turnoVivoDe } from '../../lib/turno-vivo.ts';
import { entradasDoGrupo, faseDoGrupo, resumeGrupo } from './resumo-do-grupo.ts';
import { execucaoDaParte } from './execucao-do-item.ts';
import { encerraOrfas, foiInterrompida, INTERROMPIDO } from './orfas-do-turno.ts';

type Uso = Extract<ContentPart, { type: 'tool_use' }>;

function resposta(
  n: number,
  partes: ContentPart[],
  extras: { msgId?: string; sidechain?: boolean; agente?: string } = {},
): MessagePayload {
  return {
    id: n,
    kind: 'assistant',
    uuid: `uuid-${n}`,
    parent_uuid: null,
    session_id: 'sessao',
    is_sidechain: extras.sidechain ?? false,
    agent_id: extras.agente ?? null,
    user_type: 'external',
    timestamp: '2026-10-01T04:01:12Z',
    created_at: n,
    message: { role: 'assistant', id: 'msgId' in extras ? extras.msgId : `msg-${n}`, content: partes },
  };
}

function resultado(n: number, idDoUso: string): MessagePayload {
  return {
    id: n,
    kind: 'user',
    uuid: `uuid-${n}`,
    parent_uuid: null,
    session_id: 'sessao',
    is_sidechain: false,
    user_type: 'external',
    timestamp: '2026-10-01T04:01:13Z',
    created_at: n,
    message: { role: 'user', content: [{ type: 'tool_result', tool_use_id: idDoUso, content: 'ok' }] },
  };
}

const uso = (id: string, name = 'Bash'): Uso => ({ type: 'tool_use', id, name, input: { command: 'ls' } });
const fecha = (messages: MessagePayload[], turnoAcabou: boolean) =>
  encerraOrfas(messages, buildToolResultLookup(messages), turnoAcabou);

describe('órfãs do turno — só o último turno em voo pode ter running', () => {
  it('percorre no máximo um id por resposta em média no mesmo fluxo', () => {
    const msgs = Array.from({ length: 5_000 }, (_, i) => resposta(i, [uso(`u-${i}`)]));
    const base = buildToolResultLookup(msgs);
    const SetOriginal = globalThis.Set;
    let iteracoes = 0;
    globalThis.Set = class<T> extends SetOriginal<T> {
      override *[Symbol.iterator](): SetIterator<T> {
        for (const id of super[Symbol.iterator]()) {
          iteracoes++;
          yield id;
        }
      }
    };
    try {
      const lookup = encerraOrfas(msgs, base, false);
      assert.equal(lookup.size, msgs.length - 1);
    } finally {
      globalThis.Set = SetOriginal;
    }
    assert.ok(iteracoes <= msgs.length, `${iteracoes} ids percorridos para ${msgs.length} respostas`);
  });

  it('com o turno em voo, a ferramenta do fim continua rodando', () => {
    const msgs = [resposta(1, [uso('a')])];
    const lookup = fecha(msgs, false);
    assert.equal(lookup.has('a'), false);
    assert.equal(execucaoDaParte(uso('a'), lookup).estado, 'running');
  });

  it('turno acabou: a sem resultado vira erro interrompido, não running', () => {
    const msgs = [resposta(1, [uso('a')])];
    const entrada = execucaoDaParte(uso('a'), fecha(msgs, true));
    assert.equal(entrada.estado, 'complete');
    assert.equal(entrada.isError, true);
    assert.equal(entrada.result, INTERROMPIDO);
    assert.equal(foiInterrompida(entrada), true);
  });

  it('resposta posterior do agente encerra a órfã mesmo com o turno em voo (o caso das 04:01 de 01/10)', () => {
    const msgs = [resposta(1, [uso('orfa')]), resposta(2, [uso('nova')])];
    const lookup = fecha(msgs, false);
    assert.equal(execucaoDaParte(uso('orfa'), lookup).estado, 'complete');
    assert.equal(execucaoDaParte(uso('nova'), lookup).estado, 'running');
  });

  it('várias ferramentas da MESMA resposta (mesmo message.id) esperam juntas', () => {
    const msgs = [resposta(1, [uso('a')], { msgId: 'm' }), resposta(2, [uso('b')], { msgId: 'm' })];
    const lookup = fecha(msgs, false);
    assert.equal(lookup.has('a'), false);
    assert.equal(lookup.has('b'), false);
  });

  it('outro id posterior encerra a órfã mesmo se o próprio id também se repetir', () => {
    const msgs = [
      resposta(1, [uso('a')], { msgId: 'm' }),
      resposta(2, [uso('b')]),
      resposta(3, [uso('c')], { msgId: 'm' }),
    ];
    assert.equal(fecha(msgs, false).get('a')?.content, INTERROMPIDO);
  });

  it('resposta de subagente não encerra ferramenta do principal', () => {
    const msgs = [resposta(1, [uso('a')]), resposta(2, [uso('s')], { sidechain: true, agente: 'x' })];
    assert.equal(fecha(msgs, false).has('a'), false);
  });

  it('cada subagente encerra apenas as próprias órfãs', () => {
    const msgs = [
      resposta(1, [uso('a')], { sidechain: true, agente: 'x' }),
      resposta(2, [uso('b')], { sidechain: true, agente: 'y' }),
      resposta(3, [uso('c')], { sidechain: true, agente: 'x' }),
    ];
    const lookup = fecha(msgs, false);
    assert.equal(lookup.get('a')?.content, INTERROMPIDO);
    assert.equal(lookup.has('b'), false);
    assert.equal(lookup.has('c'), false);
  });

  it('AskUserQuestion: o fim do turno não encerra; resposta posterior encerra', () => {
    const pergunta = uso('q', 'AskUserQuestion');
    assert.equal(fecha([resposta(1, [pergunta])], true).has('q'), false);
    const lookup = fecha([resposta(1, [pergunta]), resposta(2, [{ type: 'text', text: 'segui' }])], false);
    assert.equal(execucaoDaParte(pergunta, lookup).estado, 'complete');
  });

  it('ferramenta com resultado de verdade não é tocada, e sem órfã o lookup é o mesmo objeto', () => {
    const msgs = [resposta(1, [uso('a')]), resultado(2, 'a'), resposta(3, [uso('b')])];
    const base = buildToolResultLookup(msgs);
    assert.equal(encerraOrfas(msgs, base, false), base);
    const fechado = encerraOrfas(msgs, base, true);
    assert.equal(fechado.get('a')?.content, 'ok');
    assert.equal(fechado.get('b')?.content, INTERROMPIDO);
  });

  it('resposta sem message.id não conta como posterior (não dá pra provar que é outra)', () => {
    const msgs = [resposta(1, [uso('a')], { msgId: undefined }), resposta(2, [uso('b')], { msgId: undefined })];
    assert.equal(fecha(msgs, false).has('a'), false);
  });

  it('qualquer id posterior encerra a órfã de uma resposta sem message.id', () => {
    const msgs = [resposta(1, [uso('a')], { msgId: undefined }), resposta(2, [uso('b')])];
    assert.equal(fecha(msgs, false).get('a')?.content, INTERROMPIDO);
  });
});

describe('órfãs do turno — o grupo', () => {
  it('grupo cujo último passo foi interrompido sai de rodando e diz "interrompido"', () => {
    const msgs = [resposta(1, [uso('a')]), resultado(2, 'a'), resposta(3, [uso('b')])];
    const itens = msgs.filter((m) => m.kind === 'assistant').map((payload) => ({
      kind: 'assistant' as const,
      payload,
      parts: payload.message!.content as ContentPart[],
    }));
    const resumo = resumeGrupo(entradasDoGrupo(itens, fecha(msgs, true)));
    assert.equal(resumo.estado, 'falhou');
    assert.equal(resumo.rendimento?.texto, 'interrompido');
    assert.equal(resumo.atual, null);
  });

  it('erro de verdade continua "erro"', () => {
    assert.equal(foiInterrompida({ result: 'estourou', isError: true }), false);
  });
});

describe('órfãs do turno — turno que morreu sem despedida (isRunning preso)', () => {
  // Limite de uso: o log para de crescer com a corrida de pé. Passado o prazo
  // da linha viva, o feed inteiro tem de parar junto — anel, relógio e cursor.
  const vivo = turnoVivoDe({ isRunning: true, vencida: true, statusDaFrota: 'trabalhando' });
  const itensDe = (msgs: MessagePayload[]) =>
    msgs.filter((m) => m.kind === 'assistant').map((payload) => ({
      kind: 'assistant' as const,
      payload,
      parts: payload.message!.content as ContentPart[],
    }));

  it('a régua do turno vivo cai com o prazo vencido e com a frota offline', () => {
    assert.equal(vivo, false);
    assert.equal(turnoVivoDe({ isRunning: true, vencida: false, statusDaFrota: 'offline' }), false);
    assert.equal(turnoVivoDe({ isRunning: true, vencida: false, statusDaFrota: null }), true);
  });

  it('grupo com passo órfão fecha em falha: não gira, e fechado o relógio vira duração', () => {
    const msgs = [resposta(1, [uso('a')]), resultado(2, 'a'), resposta(3, [uso('b')])];
    const { estado } = resumeGrupo(entradasDoGrupo(itensDe(msgs), fecha(msgs, !vivo)));
    assert.equal(faseDoGrupo(estado, vivo), 'falha');
  });

  it('grupo todo concluído fecha em ok, não segue girando como "em curso"', () => {
    const msgs = [resposta(1, [uso('a')]), resultado(2, 'a'), resposta(3, [uso('b')]), resultado(4, 'b')];
    const { estado } = resumeGrupo(entradasDoGrupo(itensDe(msgs), fecha(msgs, !vivo)));
    assert.equal(faseDoGrupo(estado, vivo), 'ok');
  });

  it('fala no fim não leva cursor', () => {
    const itens = itensDe([resposta(1, [{ type: 'text', text: 'parei no meio' }])]);
    const indice = indiceDaFalaComCursor(itens);
    assert.equal(indice, 0);
    assert.equal(vivo && indice === itens.length - 1, false);
  });
});
