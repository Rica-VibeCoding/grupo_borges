'use client';

import { useEffect, useLayoutEffect, useMemo, useRef, useSyncExternalStore, type RefObject } from 'react';
import { voaParaBolha } from '../../lib/voo-do-envio';
import { safeUUID } from '@grupo_borges/cockpit-core/ids';
import { HISTORICO_PADRAO } from '../../lib/preaquece-conversa';
import { useCanarioStream } from '../../lib/spike/use-canario-stream';
import { textosDoUsuario } from '../../lib/textos-do-usuario';
import { criaPendencias, SEM_PENDENCIAS } from './pendencias-de-envio';
import { soltaPausa, type ItemDaFila } from './fila-de-envio';
import { aparenciaDe, type AcaoEnvio } from './aparencia-envio';
import { copyText } from '../../lib/clipboard';
import { usaCompact } from '../../lib/compact';
import { arquivoRetido, type usaAnexo } from '../../lib/usa-anexo';
import type { usaRascunho } from '../../lib/usa-rascunho';
import {
  descartaEcoPendente,
  registraEcoPendente,
  PRAZO_CC_MS,
} from '../../lib/eco-pendente';
import { MARCA_VOZ, usaEnvio, type OrigemEnvio } from '../../lib/usa-envio';
import { fallbackCopy } from '../renderers/copia-fallback';
import { preparaEnvio } from './porta-de-envio';
import { podePesquisar, prefixaPesquisa } from './pesquisa-canario';
import { usaCanalEntrega } from './usa-canal-entrega';
import { usaDrenagemDaFila } from './usa-drenagem-da-fila';
import { usaRecusaDaPorta } from './usa-recusa-da-porta';
import type { usaTurnoDoAgente } from './usa-turno-do-agente';
import { usaVozDoComposer } from './usa-voz-do-composer';

/** O `/compact` com argumentos (`/compact foca no deploy`) também é compact —
 *  o que não pode casar é um `/compactar` hipotético ou a palavra no meio da
 *  frase. */
const COMPACT_RE = /^\s*\/compact(?:\s|$)/;

function copiar(texto: string) {
  const writeText = navigator.clipboard?.writeText.bind(navigator.clipboard);
  void copyText(texto, { writeText, fallbackCopy });
}

export function usaEnvioDoComposer({
  agentSlug, agentName, principal, texto, setTexto, setOrigemDoRascunho, pesquisaAtiva,
  textareaRef, vooEmCursoRef, turno, anexo, enviarAnexo,
}: {
  agentSlug: string;
  agentName: string;
  principal: ReturnType<typeof usaRascunho>;
  texto: string;
  setTexto: ReturnType<typeof usaRascunho>[1];
  setOrigemDoRascunho: ReturnType<typeof usaRascunho>[3];
  pesquisaAtiva: boolean;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
  vooEmCursoRef: RefObject<boolean>;
  enviarAnexo: (corpo: string, legenda: string, origem: OrigemEnvio) => Promise<boolean>;
  turno: ReturnType<typeof usaTurnoDoAgente>;
  anexo: ReturnType<typeof usaAnexo>;
}) {
  const { gerando, motorEnfileiraSozinho, setInterrompido } = turno;
  const [, setTextoPrincipal, origemPrincipal, setOrigemPrincipal] = principal;
  const retidoAnexo = arquivoRetido(anexo.estado);
  // Mesma chave do feed, inclusive limite e recorte, para reaproveitar o SSE.
  const { sessaoResolvida, messages } = useCanarioStream({ slug: agentSlug, limit: HISTORICO_PADRAO, recentes: true });
  const pendencias = useMemo(() => criaPendencias(agentSlug, sessaoResolvida), [agentSlug, sessaoResolvida]);
  const atuais = useRef<typeof pendencias | undefined>(undefined);
  useLayoutEffect(() => {
    pendencias.recuperarProvisorias(atuais.current);
    atuais.current = pendencias;
  }, [pendencias]);
  const { fila, copias, ativa, erro } = useSyncExternalStore(
    pendencias.assinar, pendencias.ler, () => SEM_PENDENCIAS,
  );
  const envio = usaEnvio(agentSlug, pendencias.reagir);
  const { restaurar } = envio;
  useEffect(() => {
    if (messages?.length && copias.some(c => c.estado !== 'recusada')) {
      pendencias.conciliar(textosDoUsuario(messages));
    }
    restaurar(pendencias.espera());
  }, [messages, copias, pendencias, restaurar]);
  // Enquanto o relógio aparece no feed, a porta enfileira o próximo texto
  // e a faixa não oferece o reenvio manual de uma tentativa automática.
  const aguardandoRede = copias.some(c => c.id === ativa && c.estado === 'sem-resposta');
  const faseLocal = aguardandoRede ? 'enviando'
    : !ativa && ['falhou', 'entrega-incerta', 'nao-confirmado'].includes(envio.estado.fase)
      ? 'ocioso' : envio.estado.fase;
  const ultimoEnviado = envio.estado.fase === 'ocioso' ? '' : envio.estado.texto;
  const { estado: estadoCompact, iniciar: iniciarCompact, cancelar: cancelarCompact } =
    usaCompact(agentSlug);
  const travaCompact =
    estadoCompact.fase === 'compactando' || estadoCompact.fase === 'concluindo';
  const compactPendenteRef = useRef(false);
  const anexoEmVoo = anexo.estado.fase === 'enviando';
  const { setRecusa, sinalRecusa, setSinalRecusa, avisoDaPorta } = usaRecusaDaPorta({
    texto, retidoAnexo, anexoEmVoo, gerando, motorEnfileiraSozinho, travaCompact, faseLocal,
  });

  useEffect(() => {
    if (estadoCompact.fase === 'concluindo' || estadoCompact.fase === 'sem-retorno') {
      compactPendenteRef.current = false;
      return;
    }
    // `falhou` é certeza (o POST não foi aceito): o compact não existe e a
    // barra não pode esperar por um resumo que nunca virá. `nao-confirmado`
    // é ambiguidade — o texto PODE ter entrado — então a espera continua.
    if (faseLocal === 'falhou' && compactPendenteRef.current) {
      compactPendenteRef.current = false;
      cancelarCompact();
    }
  }, [faseLocal, estadoCompact.fase, cancelarCompact]);

  const fase = faseLocal;
  // Só os dois estados de insucesso perguntam ao back por quê. No caminho
  // normal ninguém faz essa pergunta, e o `/painel` não é consultado.
  const { canalBloqueado, destravaFalhou, destravar } = usaCanalEntrega(
    agentSlug,
    fase === 'nao-confirmado' || fase === 'falhou',
  );
  const aparencia = aparenciaDe(fase, agentName, {
    canalBloqueado,
    destravaFalhou,
    emFila: envio.estado.fase === 'confirmado' && envio.estado.fila === true,
  });

  if (fase === 'falhou') aparencia.acoes.push('copiar');
  if (fase === 'entrega-incerta' && ativa) aparencia.acoes.push('descartar');

  const voz = usaVozDoComposer({
    agentSlug, agentName, texto, setTexto, setOrigemDoRascunho, setRecusa, textareaRef,
  });
  const { setFalhaDaFala } = voz;

  async function enviar(
    corpo: string,
    retomada = false,
    origemRetomada: OrigemEnvio = 'text',
    aoConcluirPost?: (aceito: boolean) => void,
    id?: string,
  ): Promise<boolean> {
    if (vooEmCursoRef.current && (!retomada || id)) return false;
    const origem = retomada ? origemRetomada : origemPrincipal;
    // O toggle altera só o gesto que nasceu AGORA no campo. O corpo de uma
    // retomada já foi decidido quando entrou na fila ou na máquina de envio;
    // prefixá-lo aqui de novo mudaria a tentativa que o Rica está reabrindo.
    const corpoParaEnviar = prefixaPesquisa(corpo, podePesquisar(agentSlug) && pesquisaAtiva, retomada);
    const anexar = retidoAnexo !== null && !retomada;
    const efeito = preparaEnvio({
      texto: corpoParaEnviar,
      temAnexo: anexar,
      // Só trava o gesto que LEVA o arquivo. Reenviar um texto pendurado
      // enquanto uma foto sobe não duplica nada e não tem por que esperar.
      anexoEmVoo: anexar && anexoEmVoo,
      turnoEmVoo: gerando,
      motorEnfileiraSozinho,
      compactando: travaCompact,
      faseEnvio: faseLocal,
      retomada,
    });
    setRecusa(
      efeito.aviso !== null && efeito.motivo !== null
        ? { motivo: efeito.motivo, aviso: efeito.aviso }
        : null,
    );
    if (!retomada && !efeito.despacha && efeito.aviso !== null) {
      setSinalRecusa(true);
    }
    if (efeito.enfileira) {
      if (!pendencias.enfileirar({ id: safeUUID(), texto: corpoParaEnviar, origem })) return false;
      if (efeito.limpaCampo) {
        setTextoPrincipal('');
        setOrigemPrincipal('text');
      }
      return false;
    }
    if (!efeito.despacha) return false;
    setInterrompido(false);
    if (anexar) return enviarAnexo(corpo, corpoParaEnviar, origem);
    // `/compact` é mensagem comum pro back, mas pra ESTA tela é também o
    // gatilho da espera: inicia a máquina ANTES do POST voltar, porque a
    // barra precisa nascer com o clique, não com o 200.
    if (COMPACT_RE.test(corpoParaEnviar)) {
      compactPendenteRef.current = true;
      iniciarCompact();
    }
    // O VOO (28/09): esvaziar o campo e pintar a bolha acontecem no mesmo
    // quadro, dentro da View Transition, e o texto voa de um para o outro. Só
    // voa quando o texto SAIU do campo — numa retomada o campo guarda outra
    // mensagem, e ela não é a que está indo. Ver `lib/voo-do-envio.ts`.
    vooEmCursoRef.current = true;
    const idEcoPendente = await voaParaBolha(efeito.limpaCampo ? textareaRef.current : null, () => {
      const destino = atuais.current?.slug === agentSlug ? atuais.current : pendencias;
      destino.iniciar({ id: id ?? safeUUID(), texto: corpoParaEnviar, origem });
      if (efeito.limpaCampo) {
        setTextoPrincipal('');
        setOrigemPrincipal('text');
      }
      setFalhaDaFala(null);
      return registraEcoPendente(
        agentSlug,
        origem === 'stt' ? `${MARCA_VOZ}${corpoParaEnviar}` : corpoParaEnviar,
        PRAZO_CC_MS,
        origem === 'stt' ? corpoParaEnviar : undefined,
      );
    });
    vooEmCursoRef.current = false;
    await envio.enviar(
      corpoParaEnviar,
      idEcoPendente ? () => descartaEcoPendente(agentSlug, idEcoPendente) : undefined,
      origem,
      aoConcluirPost,
    );
    return true;
  }

  function tentar(item: ItemDaFila) {
    return enviar(item.texto, true, item.origem, undefined, item.id);
  }

  usaDrenagemDaFila({ fila, setFila: pendencias.definirFila, estadoCompact, faseLocal, enviar: tentar });

  function editarDaFila(item: ItemDaFila) {
    pendencias.retirar(item.id);
    setTextoPrincipal((atual) => (atual.trim() ? `${item.texto}\n${atual}` : item.texto));
    setOrigemPrincipal((atual) => (atual === 'stt' || item.origem === 'stt' ? 'stt' : 'text'));
    textareaRef.current?.focus();
  }

  function acionar(acao: AcaoEnvio) {
    if (acao === 'descartar') {
      if (ativa) pendencias.retirar(ativa);
      return;
    }
    if (acao === 'destravar') {
      void destravar();
      return;
    }
    if (acao === 'copiar') {
      copiar(ultimoEnviado);
      return;
    }
    // `nao-confirmado` tem caminho próprio na máquina — ela sabe que a tentativa
    // anterior pode ter sido entregue e conta o eco ambíguo em vez de confirmar
    // o reenvio com o eco do primeiro. `falhou` é reenvio comum.
    if (fase === 'nao-confirmado') {
      void envio.reenviar();
      return;
    }
    const recusada = copias.find(c => c.id === ativa && c.estado === 'recusada');
    if (recusada) void tentar(recusada);
  }

  return {
    enviar, acionar, aparencia, voz, estadoCompact, cancelarCompact, travaCompact, faseLocal,
    sinalRecusa, setSinalRecusa, avisoDaPorta,
    bloco: {
      estado: fila, erro, aoEditar: editarDaFila, aoCopiar: copiar, aoTentar: tentar, aoDescartar: pendencias.retirar,
      aoForcar: () => pendencias.definirFila(soltaPausa(fila)),
      copias: copias.filter(c => c.id !== ativa),
    },
  };
}
