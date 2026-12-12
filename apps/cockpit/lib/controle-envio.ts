/** O controle de um envio do composer: o POST, a retentativa da recusa que passa
 *  sozinha, o prazo do eco e a máquina (`envio.ts`) que a tela lê. O que a resposta
 *  quer dizer mora em `leitura-do-envio.ts`; o stream, em `observacao-do-eco.ts`. */

import { safeUUID } from '@grupo_borges/cockpit-core/ids';
import { aguardaRede, dentroDoPrazo, semRede, type EnvioGuardado, type EsperaRede } from './aguarda-rede.ts';
import { estadoInicialEnvio, PRAZO_ECO_MS, reduzEnvio, type EstadoEnvio, type EventoEnvio } from './envio.ts';
import {
  aoVencerEco, descartaEcoPendente, esperaRedeNoEco, lePendentes, lePrevias, marcaEcoIncerto, type EcoPendente,
} from './eco-pendente.ts';
import {
  leErroDoEnvio, leRespostaDoEnvio, MARCA_VOZ, PREFIXO_VOZ, type OrigemEnvio,
} from './leitura-do-envio.ts';
import { criaObservacaoDoEco, observaRecibosTardios, type ConstrutorFonteEventosEnvio } from './observacao-do-eco.ts';
import { postarTexto } from './postar-texto.ts';

type Timer = ReturnType<typeof setTimeout>;

export type DependenciasEnvio = {
  postar?: typeof postarTexto;
  FonteEventos?: ConstrutorFonteEventosEnvio;
  agora?: () => number;
  agendar?: (callback: () => void, atrasoMs: number) => Timer;
  cancelar?: (timer: Timer) => void;
  atrasoReconexaoMs?: number;
};

export type ControleEnvio = {
  getEstado(): EstadoEnvio;
  subscribe(ouvinte: () => void): () => void;
  restaurar(copia?: EnvioGuardado): void;
  /** `aoFalhar` desfaz a prévia somente na recusa comprovada. */
  enviar(texto: string, aoFalhar?: () => void, origem?: OrigemEnvio, aoConcluirPost?: (aceito: boolean) => void): Promise<void>;
  reenviar(aoFalhar?: () => void): Promise<void>;
  /** O feed reconcilia a prévia pelo texto e pelo instante do envio. */
  confirmarPorEco(texto: string, idPrevia?: string): void;
  dispose(): void;
};

export function createControleEnvio(
  agentSlug: string,
  dependencias: DependenciasEnvio = {},
): ControleEnvio {
  const postar = dependencias.postar ?? postarTexto;
  const FonteEventos = dependencias.FonteEventos ??
    (globalThis.EventSource as unknown as ConstrutorFonteEventosEnvio | undefined);
  const agora = dependencias.agora ?? Date.now;
  const agendar = dependencias.agendar ?? setTimeout;
  const cancelar = dependencias.cancelar ?? clearTimeout;
  const atrasoReconexaoMs = dependencias.atrasoReconexaoMs ?? 1_000;

  let estado = estadoInicialEnvio;
  let tentativa: EsperaRede;
  let pararEspera: (() => void) | undefined;
  let semResposta = false;
  let descartado = false;
  let previa: EcoPendente | undefined;
  let desassinaPrazo: (() => void) | undefined;
  let timerPrazo: Timer | undefined;
  let timerRetentativa: Timer | undefined;
  /** A tentativa corrente preserva a origem STT até o eco voltar. */
  let origemEmVoo: OrigemEnvio = 'text';
  const ouvintes = new Set<() => void>();
  const previaAtual = () => previa && lePrevias(agentSlug).find(p => p.id === previa?.id);

  function publicar(evento: EventoEnvio): void {
    if (descartado) return;
    const proximo = reduzEnvio(estado, evento);
    if (proximo === estado) return;
    if (proximo.fase !== 'nao-confirmado' || !proximo.rede) {
      pararEspera?.();
      pararEspera = undefined;
    }
    estado = proximo;
    if (estado.fase === 'confirmado') {
      limparTimerPrazo();
      if (previa && previaAtual()?.incerta) descartaEcoPendente(agentSlug, previa.id);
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
  function publicarTexto(item: { id: number; papel: 'user' | 'fila'; texto: string }, previaReconciliada = false): void {
    const texto = origemEmVoo === 'stt' ? item.texto.replace(PREFIXO_VOZ, '') : item.texto;
    publicar({ tipo: 'item-do-stream', item: { ...item, texto }, previaReconciliada });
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
    desassinaPrazo = undefined;
    if (estado.fase !== 'aceito') return;
    const { deliveryId, fronteira } = estado;
    publicar(previa ? { tipo: 'previa-venceu' } : { tipo: 'tempo-passou', agoraMs: agora() });
    if (!deliveryId) return;
    if (previa && previaAtual()) tardios.acompanhar(previa.id, deliveryId, fronteira);
    else eco.observar(fronteira, deliveryId);
  }

  // O feed pode consumir a prévia sem confirmar o reenvio. O controle mantém seu próprio prazo.
  function armarPrazo(): void {
    if (estado.fase !== 'aceito') return;
    const agoraMs = agora();
    let limite = estado.aceitoEmMs + PRAZO_ECO_MS;
    const atual = previaAtual();
    if (atual?.incerta) return prazoVencido();
    if (atual) {
      if (agoraMs >= limite) limite = atual.emMs + atual.prazoMs;
    } else if (previa && !desassinaPrazo && agoraMs >= previa.emMs + previa.prazoMs) return prazoVencido();
    else previa = undefined;
    if (agoraMs >= limite) return prazoVencido();
    timerPrazo = agendar(armarPrazo, limite - agoraMs);
  }

  async function executar(
    texto: string, aoFalhar?: () => void, origem: OrigemEnvio = 'text',
    aoConcluirPost?: (aceito: boolean) => void, reenvio = false, salva?: EsperaRede,
  ): Promise<void> {
    if (descartado || !texto.trim() || estado.fase === 'enviando' || estado.fase === 'aceito' || (pararEspera && !reenvio)) return;
    origemEmVoo = origem;
    limparTimerPrazo();
    limparTimerRetentativa();
    eco.encerrar();
    const mesmaIntencao = !!salva || (reenvio && semResposta);
    semResposta = false;
    if (!mesmaIntencao) tentativa = { chave: safeUUID(), desde: agora() };
    const corpo = (origem === 'stt' ? MARCA_VOZ + texto : texto).trim();
    if (salva) {
      tentativa = salva;
      previa = { id: 'eco-' + salva.chave, texto: corpo, emMs: salva.desde, prazoMs: 0 };
      aoFalhar = () => descartaEcoPendente(agentSlug, 'eco-' + salva.chave);
    } else if (!reenvio) previa = lePendentes(agentSlug).findLast(p => p.texto === corpo);
    if (previa && (salva || previa.aguardandoRede)) previa = esperaRedeNoEco(agentSlug, previa, false);
    // Se a rede só falhar depois dos 45 s, a prévia ainda precisa receber o eco.
    if (previa) desassinaPrazo = aoVencerEco(previa.id, prazoVencido);
    publicar({ tipo: 'enviar', texto, mesmaIntencao });
    await entregar(texto, aoFalhar, 0, origem, aoConcluirPost);
  }

  /** A retentativa mantém a chave e a fase `enviando` até a última resposta. */
  async function entregar(
    texto: string, aoFalhar: (() => void) | undefined, jaTentadas: number,
    origem: OrigemEnvio, aoConcluirPost?: (aceito: boolean) => void,
  ): Promise<void> {
    let aceito: boolean | undefined;
    try {
      if (semRede()) throw new TypeError('Sem rede');
      const resposta = await postar(agentSlug, texto, origem, tentativa.chave);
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
      if (estado.fase === 'confirmado') return;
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
      if (leitura.tipo === 'sem-resposta' || leitura.tipo === 'entrega-incerta') {
        semResposta = leitura.tipo === 'sem-resposta';
        limparTimerPrazo();
        if (previa && leitura.tipo === 'entrega-incerta') marcaEcoIncerto(agentSlug, previa.id);
        // Com a rede no ar, um 502 pode nunca gerar um evento online. O reenvio é manual.
        const rede = semResposta && semRede() && dentroDoPrazo(tentativa, agora()) ? tentativa : undefined;
        publicar({ tipo: leitura.tipo, erro, rede });
        if (rede && estado.fase === 'nao-confirmado') {
          if (previa) previa = esperaRedeNoEco(agentSlug, previa, true);
          pararEspera = aguardaRede(rede, agora,
            () => { void executar(texto, aoFalhar, origem, undefined, true); },
            () => {
              if (previa) descartaEcoPendente(agentSlug, previa.id);
              publicar({ tipo: 'espera-venceu' });
            });
        }
        return;
      }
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
    restaurar(copia): void {
      if (estado.fase === 'nao-confirmado' && estado.rede) {
        if (estado.rede.chave === copia?.rede.chave) return;
        if (previa) descartaEcoPendente(agentSlug, previa.id);
        publicar({ tipo: 'espera-venceu' });
      }
      if (copia && dentroDoPrazo(copia.rede, agora())) {
        void executar(copia.texto, undefined, copia.origem, undefined, true, copia.rede);
      }
    },
    async reenviar(aoFalhar?: () => void): Promise<void> {
      if (estado.fase !== 'nao-confirmado') return;
      await executar(estado.texto, aoFalhar, origemEmVoo, undefined, true);
    },
    confirmarPorEco(texto, idPrevia) {
      publicarTexto({ id: Date.now(), papel: 'user', texto }, !!idPrevia && idPrevia === previa?.id);
    },
    dispose() {
      if (descartado) return;
      descartado = true;
      pararEspera?.();
      if (previa?.aguardandoRede) descartaEcoPendente(agentSlug, previa.id);
      limparTimerPrazo();
      limparTimerRetentativa();
      eco.encerrar();
      tardios.encerrar();
      ouvintes.clear();
    },
  };
}
