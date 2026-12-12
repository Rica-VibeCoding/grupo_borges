/** O controle de um envio do composer: o POST, a retentativa da recusa que passa
 *  sozinha, o prazo do eco e a máquina (`envio.ts`) que a tela lê. O que a resposta
 *  quer dizer mora em `leitura-do-envio.ts`; o stream, em `observacao-do-eco.ts`. */

import {
  estadoInicialEnvio,
  PRAZO_ECO_MS,
  reduzEnvio,
  type EstadoEnvio,
  type EventoEnvio,
} from './envio.ts';
import { aoVencerEco, descartaEcoPendente, lePendentes, lePrevias, type EcoPendente } from './eco-pendente.ts';
import {
  leErroDoEnvio,
  leRespostaDoEnvio,
  MARCA_VOZ,
  PREFIXO_VOZ,
  respostaTemFronteira,
  type OrigemEnvio,
  type RespostaComFronteira,
} from './leitura-do-envio.ts';
import {
  criaObservacaoDoEco,
  observaRecibosTardios,
  type ConstrutorFonteEventosEnvio,
} from './observacao-do-eco.ts';

type Timer = ReturnType<typeof setTimeout>;

export type DependenciasEnvio = {
  postar?: (
    agentSlug: string,
    texto: string,
    origem: OrigemEnvio,
  ) => Promise<RespostaComFronteira>;
  FonteEventos?: ConstrutorFonteEventosEnvio;
  agora?: () => number;
  agendar?: (callback: () => void, atrasoMs: number) => Timer;
  cancelar?: (timer: Timer) => void;
  atrasoReconexaoMs?: number;
};

export type ControleEnvio = {
  getEstado(): EstadoEnvio;
  subscribe(ouvinte: () => void): () => void;
  /** `aoFalhar` roda só quando o POST rejeita com erro HTTP real (fase
   *  `falhou`) — é o gancho para quem registrou uma pendência otimista ANTES
   *  do envio (`registraEcoPendente`) desfazê-la, já que a máquina
   *  acabou de provar que o texto não saiu daqui. */
  enviar(texto: string, aoFalhar?: () => void, origem?: OrigemEnvio, aoConcluirPost?: (aceito: boolean) => void): Promise<void>;
  reenviar(aoFalhar?: () => void): Promise<void>;
  /** Recibo vindo de FORA do stream SSE, para quem prova a entrega por outro
   *  caminho (`lib/eco-pendente.ts`). Sem isto a mensagem expira o prazo e
   *  termina em âmbar, dizendo que podia não ter entrado. */
  confirmarPorEco(texto: string): void;
  dispose(): void;
};

export function createControleEnvio(
  agentSlug: string,
  dependencias: DependenciasEnvio = {},
): ControleEnvio {
  const postar =
    dependencias.postar ??
    (async (slug, texto, origem) => {
      const { postAgentInput } = await import('./acoes-no-agente.ts');
      const resposta = await postAgentInput(slug, texto, { origin: origem });
      if (!respostaTemFronteira(resposta)) {
        throw new Error('Resposta de envio sem event_boundary_id válido');
      }
      return resposta;
    });
  const FonteEventos =
    dependencias.FonteEventos ??
    (globalThis.EventSource as unknown as
      | ConstrutorFonteEventosEnvio
      | undefined);
  const agora = dependencias.agora ?? Date.now;
  const agendar = dependencias.agendar ?? setTimeout;
  const cancelar = dependencias.cancelar ?? clearTimeout;
  const atrasoReconexaoMs = dependencias.atrasoReconexaoMs ?? 1_000;

  let estado = estadoInicialEnvio;
  let descartado = false;
  let previa: EcoPendente | undefined;
  let desassinaPrazo: (() => void) | undefined;
  let timerPrazo: Timer | undefined;
  let timerRetentativa: Timer | undefined;
  /** A tentativa corrente preserva a origem STT até o eco voltar. */
  let origemEmVoo: OrigemEnvio = 'text';
  const ouvintes = new Set<() => void>();

  function publicar(evento: EventoEnvio): void {
    if (descartado) return;
    const proximo = reduzEnvio(estado, evento);
    if (proximo === estado) return;
    const vencida = estado.fase === 'entrega-incerta';
    estado = proximo;
    if (estado.fase === 'confirmado') {
      limparTimerPrazo();
      if (vencida && previa) descartaEcoPendente(agentSlug, previa.id);
      if (!estado.fila) eco.encerrar();
    }
    for (const ouvinte of ouvintes) ouvinte();
  }

  function limparTimerPrazo(): void {
    desassinaPrazo?.();
    desassinaPrazo = undefined;
    if (timerPrazo === undefined) return;
    cancelar(timerPrazo);
    timerPrazo = undefined;
  }

  function limparTimerRetentativa(): void {
    if (timerRetentativa === undefined) return;
    cancelar(timerRetentativa);
    timerRetentativa = undefined;
  }

  /** Um texto do Rica voltou — pelo stream ou por recibo de fora. */
  function publicarTexto(item: { id: number; papel: 'user' | 'fila'; texto: string }): void {
    const texto = origemEmVoo === 'stt' ? item.texto.replace(PREFIXO_VOZ, '') : item.texto;
    publicar({ tipo: 'item-do-stream', item: { ...item, texto } });
  }

  const opcoes = { agentSlug, FonteEventos, agendar, cancelar, atrasoReconexaoMs, descartado: () => descartado };
  const tardios = observaRecibosTardios(opcoes, (deliveryId, id) => {
    publicar({ tipo: 'entrega-confirmada', deliveryId, id });
  });
  const eco = criaObservacaoDoEco({
    ...opcoes,
    aoTexto: (item) => {
      publicarTexto(item);
      // Confirmado pela fila NÃO encerra a observação: o eco `user` da
      // drenagem ainda precisa chegar para apagar a marca `fila` — senão o
      // composer fica preso no "entrou na fila" para sempre.
      return estado.fase === 'confirmado' && estado.fila !== true;
    },
    aoEntrega: (deliveryId, id) => {
      publicar({ tipo: 'entrega-confirmada', deliveryId, id });
      return estado.fase === 'confirmado';
    },
    retomarDe: () => {
      const aguardandoEco =
        estado.fase === 'aceito' ||
        estado.fase === 'nao-confirmado' ||
        estado.fase === 'entrega-incerta' ||
        (estado.fase === 'confirmado' && estado.fila === true);
      return aguardandoEco && 'fronteira' in estado ? estado.fronteira : undefined;
    },
  });

  function prazoVencido(): void {
    if (estado.fase !== 'aceito') return;
    const { deliveryId, fronteira } = estado;
    publicar(previa ? { tipo: 'previa-venceu' } : { tipo: 'tempo-passou', agoraMs: agora() });
    if (!deliveryId) return;
    if (previa) tardios.acompanhar(previa.id, deliveryId, fronteira);
    else eco.observar(fronteira, deliveryId);
  }

  // O feed pode consumir a prévia sem confirmar o reenvio. O controle mantém seu próprio prazo.
  function armarPrazo(): void {
    if (estado.fase !== 'aceito') return;
    const agoraMs = agora();
    let limite = estado.aceitoEmMs + PRAZO_ECO_MS;
    if (previa && lePrevias(agentSlug).includes(previa)) {
      desassinaPrazo ??= aoVencerEco(previa.id, prazoVencido);
      if (agoraMs >= limite) limite = previa.emMs + previa.prazoMs;
    } else if (previa && !desassinaPrazo && agoraMs >= previa.emMs + previa.prazoMs) return prazoVencido();
    else previa = undefined;
    if (agoraMs >= limite) return prazoVencido();
    timerPrazo = agendar(armarPrazo, limite - agoraMs);
  }

  async function executar(
    texto: string,
    aoFalhar?: () => void,
    origem: OrigemEnvio = 'text',
    aoConcluirPost?: (aceito: boolean) => void,
  ): Promise<void> {
    if (
      descartado ||
      !texto.trim() ||
      estado.fase === 'enviando' ||
      estado.fase === 'aceito'
    ) {
      return;
    }
    origemEmVoo = origem;
    limparTimerPrazo();
    limparTimerRetentativa();
    eco.encerrar();
    const corpo = origem === 'stt' ? MARCA_VOZ + texto : texto;
    previa = lePendentes(agentSlug).findLast(p => p.texto === corpo.trim());
    publicar({ tipo: 'enviar', texto });
    await entregar(texto, aoFalhar, 0, origem, aoConcluirPost);
  }

  /**
   * O POST em si, separado de `executar` para que a retentativa não precise
   * atravessar a guarda de entrada — que recusa `enviando`, exatamente a fase
   * em que a espera acontece.
   *
   * Ficar em `enviando` durante a espera é o ponto: a porta continua recusando
   * `envio-em-voo`, e o que o Rica escrever nesses segundos vai para a FILA, à
   * vista, em vez de bater num vermelho que já não vale. Era esse o defeito.
   *
   * `aoConcluirPost` recebe o resultado depois da última tentativa.
   */
  async function entregar(
    texto: string,
    aoFalhar: (() => void) | undefined,
    jaTentadas: number,
    origem: OrigemEnvio,
    aoConcluirPost?: (aceito: boolean) => void,
  ): Promise<void> {
    let aceito: boolean | undefined;
    try {
      const resposta = await postar(agentSlug, texto, origem);
      if (descartado) return;
      const leitura = leRespostaDoEnvio(resposta);
      aceito = true;
      if (leitura.tipo === 'enfileirada') {
        // Sem `armarPrazo`: o recibo JÁ é a confirmação e não há eco a esperar
        // agora. Mas com `observar`, porque o eco chega quando a fila drenar —
        // minutos depois — e é ele que apaga a marca `fila`.
        publicar({ tipo: 'enfileirar', fronteira: leitura.fronteira });
        eco.observar(leitura.fronteira);
        return;
      }
      // Ausência de prova vai a `nao-confirmado`, nunca a `falhou` — o porquê
      // está em `leRespostaDoEnvio`.
      if (leitura.tipo === 'sem-prova') {
        publicar({
          tipo: 'nao-confirmar',
          erro: new Error('O backend não conseguiu provar a entrega no pane — o texto pode ter entrado'),
          fronteira: leitura.fronteira, deliveryId: leitura.deliveryId,
        });
        if (leitura.deliveryId) eco.observar(leitura.fronteira, leitura.deliveryId);
        return;
      }
      publicar({ ...leitura, tipo: 'aceitar', agoraMs: agora() });
      eco.observar(leitura.fronteira);
      armarPrazo();
    } catch (erro) {
      if (descartado) return;
      const leitura = leErroDoEnvio(erro, jaTentadas);
      if (leitura.tipo === 'retentar') {
        timerRetentativa = agendar(() => {
          timerRetentativa = undefined;
          // A fase pode ter mudado na espera — outro envio, um dispose, uma
          // retomada. Quem saiu de `enviando` já não é esta tentativa.
          if (descartado || estado.fase !== 'enviando') return;
          void entregar(texto, aoFalhar, jaTentadas + 1, origem, aoConcluirPost);
        }, leitura.atrasoMs);
        return;
      }
      aceito = false;
      // Só `falhou` prova que não saiu; `nao-confirmado` mantém a pendência.
      if (leitura.tipo === 'falhou') aoFalhar?.();
      publicar(
        leitura.tipo === 'falhou'
          ? { tipo: 'falhar', erro }
          : { ...leitura, tipo: 'nao-confirmar', erro },
      );
      if (leitura.tipo === 'incerto' && leitura.deliveryId && leitura.fronteira) {
        eco.observar(leitura.fronteira, leitura.deliveryId);
      }
    } finally {
      if (aceito !== undefined) aoConcluirPost?.(aceito);
    }
  }

  return {
    getEstado: () => estado,
    subscribe(ouvinte) {
      ouvintes.add(ouvinte);
      return () => ouvintes.delete(ouvinte);
    },
    enviar: executar,
    async reenviar(aoFalhar?: () => void) {
      if (estado.fase !== 'nao-confirmado' && estado.fase !== 'entrega-incerta') return;
      await executar(estado.texto, aoFalhar, origemEmVoo);
    },
    confirmarPorEco(texto) {
      publicarTexto({ id: Date.now(), papel: 'user', texto });
    },
    dispose() {
      if (descartado) return;
      descartado = true;
      limparTimerPrazo();
      limparTimerRetentativa();
      eco.encerrar();
      tardios.encerrar();
      ouvintes.clear();
    },
  };
}
