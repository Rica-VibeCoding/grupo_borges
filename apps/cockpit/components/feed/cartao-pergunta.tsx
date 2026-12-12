'use client';

// O CARTÃO DA PERGUNTA do agente (MCP `ask_user`). Mora na pilha do composer,
// acima da fila, enquanto o agente espera — não rola junto com o feed, porque
// é a única coisa da tela que segura o trabalho dele. Lê o MESMO stream do
// feed (mesma chave no cache): nenhuma conexão a mais.
//
// Gesto do Telegram com botões: uma opção = um toque e pronto. Várias opções
// marcáveis ou texto livre pedem o botão Responder. Mais de uma pergunta vai
// uma por vez, e a resposta só sai na última.

import { useState } from 'react';

import { HISTORICO_PADRAO } from '../../lib/preaquece-conversa';
import { useCanarioStream } from '../../lib/spike/use-canario-stream';
import {
  montaResposta,
  respondePergunta,
  type PerguntaPendente,
} from '../../lib/perguntas-do-agente';

type Aviso = 'falhou' | 'ja-respondida' | null;

function Cartao({ pendente }: { pendente: PerguntaPendente }) {
  const { perguntas } = pendente;
  const [indice, setIndice] = useState(0);
  const [respostas, setRespostas] = useState<string[]>([]);
  const [marcados, setMarcados] = useState<string[]>([]);
  const [livre, setLivre] = useState('');
  const [enviando, setEnviando] = useState(false);
  const [aviso, setAviso] = useState<Aviso>(null);

  const atual = perguntas[indice];
  const total = perguntas.length;

  async function conclui(resposta: string) {
    const todas = [...respostas, resposta];
    if (todas.length < total) {
      setRespostas(todas);
      setIndice(todas.length);
      setMarcados([]);
      setLivre('');
      return;
    }
    setEnviando(true);
    setAviso(null);
    const desfecho = await respondePergunta(pendente.requestId, todas);
    // Sucesso não mexe em nada: o `answered` do stream tira o cartão.
    if (desfecho !== 'ok') {
      setEnviando(false);
      setAviso(desfecho);
    }
  }

  function alterna(rotulo: string) {
    setMarcados((m) => (m.includes(rotulo) ? m.filter((r) => r !== rotulo) : [...m, rotulo]));
  }

  const resposta = montaResposta(atual.multiSelect ? marcados : [], livre);
  const titulo = atual.header ? `Aguardando você · ${atual.header}` : 'Aguardando você';

  return (
    <section className="ck-pergunta" aria-label={titulo} aria-busy={enviando || undefined}>
      <header className="ck-pergunta-topo">
        <span className="ck-pergunta-rotulo">{titulo}</span>
        {total > 1 ? <span className="ck-pergunta-conta">{`${indice + 1} de ${total}`}</span> : null}
      </header>
      <p className="ck-pergunta-texto">{atual.question}</p>

      {atual.options.length > 0 ? (
        <ul className="ck-pergunta-opcoes">
          {atual.options.map((opcao) => {
            const marcado = marcados.includes(opcao.label);
            return (
              <li key={opcao.label}>
                <button
                  type="button"
                  className="ck-pergunta-opcao"
                  disabled={enviando}
                  aria-pressed={atual.multiSelect ? marcado : undefined}
                  onClick={() => (atual.multiSelect ? alterna(opcao.label) : void conclui(opcao.label))}
                >
                  {atual.multiSelect ? <span className="ck-pergunta-marca" aria-hidden /> : null}
                  <span className="ck-pergunta-opcao-corpo">
                    <span className="ck-pergunta-opcao-rotulo">{opcao.label}</span>
                    {opcao.description ? (
                      <span className="ck-pergunta-opcao-desc">{opcao.description}</span>
                    ) : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      ) : null}

      <form
        className="ck-pergunta-livre"
        onSubmit={(e) => {
          e.preventDefault();
          if (resposta && !enviando) void conclui(resposta);
        }}
      >
        <input
          className="ck-pergunta-campo"
          value={livre}
          onChange={(e) => setLivre(e.target.value)}
          placeholder={atual.options.length > 0 ? 'Outra resposta' : 'Sua resposta'}
          aria-label="Responder com texto"
          disabled={enviando}
          enterKeyHint="send"
        />
        <button type="submit" className="ck-pergunta-enviar" disabled={!resposta || enviando}>
          {enviando ? 'Enviando…' : indice + 1 < total ? 'Próxima' : 'Responder'}
        </button>
      </form>

      {aviso ? (
        <p className="ck-pergunta-aviso" role="alert">
          {aviso === 'falhou'
            ? 'A resposta não chegou ao agente. Toque de novo.'
            : 'Essa pergunta já foi respondida ou o prazo acabou.'}
        </p>
      ) : null}
    </section>
  );
}

/** Uma por vez: a mais antiga primeiro. O `key` pelo request zera o cartão
 *  quando a próxima pergunta entra. */
export function PerguntasDoAgente({ agentSlug }: { agentSlug: string }) {
  const { perguntas } = useCanarioStream({ slug: agentSlug, limit: HISTORICO_PADRAO, recentes: true });
  const primeira = perguntas[0];
  if (!primeira) return null;
  return <Cartao key={primeira.requestId} pendente={primeira} />;
}
