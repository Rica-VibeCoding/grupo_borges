'use client';

/**
 * O canal de fala ao vivo — a parte que toca no hardware e na rede. A REGRA
 * (reamostragem, leitura de evento) mora em `fala-ao-vivo.ts`, que é puro e
 * testado.
 *
 * Roda EM PARALELO ao `MediaRecorder` do `usa-gravador.ts`, que fica intocado.
 * Não é redundância à toa: o arquivo gravado é a rede de segurança e ela sai de
 * graça. Se o bilhete não vier, se o canal não abrir ou se faltar um final íntegro,
 * o composer sobe o arquivo como sempre fez — o Rica perde o palavra-por-palavra
 * daquela vez, não a fala.
 *
 * Duas ordens que importam:
 *
 * 1. **O worklet começa a captar ANTES do bilhete voltar.** O áudio espera numa
 *    fila e sobe quando o canal abre. Sem isso, a primeira palavra de quem fala
 *    rápido morreria no tempo da rede.
 * 2. **O commit é MANUAL, no fim do gesto.** A API recusa detecção automática
 *    de fala nos dois modelos de transcrição (medido em 20/08, HTTP 400 já na
 *    cunhagem do bilhete) — e aqui não faz falta nenhuma: quem marca começo e
 *    fim é o dedo do Rica, não o silêncio.
 */
import { useCallback, useEffect, useRef } from 'react';

import {
  AMOSTRAS_POR_BLOCO,
  criaReamostrador,
  interpretaEvento,
  paraBase64,
} from './fala-ao-vivo';

const URL_CANAL = 'wss://api.openai.com/v1/realtime';
const ARQUIVO_WORKLET = '/worklet-fala.js';
/** Depois do commit, quanto esperar pelo texto definitivo antes de desistir. */
const ESPERA_PELO_FINAL_MS = 4_000;
/** Teto da fila de espera, em blocos (~8s a 48 kHz). Canal que não abre não
 *  pode crescer memória para sempre — e áudio velho já não serve pra nada. */
const TETO_DA_FILA = 200;

export type FalaAoVivo = {
  liga: (stream: MediaStream, contexto: AudioContext) => Promise<void>;
  readonly parcial: string;
  /** Só um final não vazio, sem perda de áudio, dispensa o arquivo. */
  fecha: (descartar: boolean) => Promise<boolean>;
};

type Captura = {
  ws: WebSocket | null;
  lacuna: boolean;
  concluir?: (texto: string | null) => void;
};

type Opcoes = {
  agentSlug: string;
  /** Avisa que a captura começou. Serve pra quem escreve o rascunho tirar a
   *  foto do que já estava escrito — é a base sobre a qual a fala é colada, e
   *  ela precisa ser lida ANTES da primeira palavra chegar. */
  aoComecar: () => void;
  /** Texto acumulado do turno. `firme` marca o definitivo — o que vem antes
   *  ainda pode mudar de forma quando o modelo ouve o resto da frase. */
  aoTexto: (texto: string, firme: boolean) => void;
};

export function usaFalaAoVivo({ agentSlug, aoComecar, aoTexto }: Opcoes): FalaAoVivo {
  const capturaRef = useRef<Captura | null>(null);
  const noRef = useRef<AudioWorkletNode | null>(null);
  const fonteRef = useRef<MediaStreamAudioSourceNode | null>(null);
  const acumuladoRef = useRef('');

  const desmontaAudio = useCallback(() => {
    noRef.current?.disconnect();
    noRef.current = null;
    fonteRef.current?.disconnect();
    fonteRef.current = null;
  }, []);

  useEffect(
    () => () => {
      desmontaAudio();
      capturaRef.current?.ws?.close();
      capturaRef.current = null;
    },
    [desmontaAudio],
  );

  const liga = useCallback(
    async (stream: MediaStream, contexto: AudioContext) => {
      acumuladoRef.current = '';
      const captura: Captura = { ws: null, lacuna: false };
      capturaRef.current = captura;
      const fila: string[] = [];
      const falhou = () => {
        captura.lacuna = true;
        captura.concluir?.(null);
      };
      aoComecar();
      const reamostra = criaReamostrador(contexto.sampleRate);

      try {
        await contexto.audioWorklet.addModule(ARQUIVO_WORKLET);
        if (capturaRef.current !== captura) return;
        const no = new AudioWorkletNode(contexto, 'coletor-de-fala', {
          processorOptions: { porBloco: AMOSTRAS_POR_BLOCO },
        });
        const fonte = contexto.createMediaStreamSource(stream);
        fonte.connect(no);
        // Precisa alcançar o destino pra o grafo puxar o processador. Não é
        // eco: o worklet não escreve na saída, e saída não escrita é silêncio.
        no.connect(contexto.destination);
        no.port.onmessage = (ev) => {
          if (noRef.current !== no || captura.lacuna) return;
          const pcm = reamostra(ev.data as Float32Array);
          if (pcm.length === 0) return;
          const quadro = JSON.stringify({
            type: 'input_audio_buffer.append',
            audio: paraBase64(pcm),
          });
          const ws = captura.ws;
          if (ws && ws.readyState === WebSocket.OPEN) ws.send(quadro);
          else if ((!ws || ws.readyState === WebSocket.CONNECTING) && fila.length < TETO_DA_FILA) {
            fila.push(quadro);
          } else falhou();
        };
        noRef.current = no;
        fonteRef.current = fonte;
      } catch {
        // Sem worklet não há captura — navegador antigo, arquivo fora do ar.
        if (capturaRef.current === captura) desmontaAudio();
        return;
      }

      let ws: WebSocket;
      try {
        const { postAgentLiveToken } = await import('@grupo_borges/cockpit-core/api');
        const { token } = await postAgentLiveToken(agentSlug);
        if (capturaRef.current !== captura || captura.lacuna) return;
        ws = new WebSocket(URL_CANAL, ['realtime', `openai-insecure-api-key.${token}`]);
      } catch {
        if (capturaRef.current === captura) desmontaAudio();
        return;
      }

      captura.ws = ws;

      ws.onopen = () => {
        if (capturaRef.current !== captura || captura.lacuna) return;
        for (const quadro of fila) {
          if (ws.readyState !== WebSocket.OPEN) return falhou();
          ws.send(quadro);
        }
        fila.length = 0;
      };
      ws.onmessage = (ev) => {
        if (capturaRef.current !== captura || captura.lacuna) return;
        const evento = interpretaEvento(typeof ev.data === 'string' ? ev.data : '');
        if (evento.tipo === 'parcial') {
          acumuladoRef.current += evento.texto;
          aoTexto(acumuladoRef.current, false);
          return;
        }
        if (evento.tipo === 'erro') falhou();
        if (evento.tipo === 'final') captura.concluir?.(evento.texto.trim() || null);
      };
      ws.onerror = falhou;
      ws.onclose = falhou;
    },
    [agentSlug, aoComecar, aoTexto, desmontaAudio],
  );

  const fecha = useCallback(
    async (descartar: boolean): Promise<boolean> => {
      desmontaAudio();
      const captura = capturaRef.current;
      const ws = captura?.ws;
      if (descartar || !captura || captura.lacuna || !ws || ws.readyState !== WebSocket.OPEN) {
        capturaRef.current = null;
        if (descartar && acumuladoRef.current.trim()) {
          aoTexto('', true);
          acumuladoRef.current = '';
        }
        ws?.close();
        return false;
      }

      const final = await new Promise<string | null>((resolve) => {
        const prazo = setTimeout(() => resolve(null), ESPERA_PELO_FINAL_MS);
        captura.concluir = (texto) => {
          clearTimeout(prazo);
          resolve(texto);
        };
        ws.send(JSON.stringify({ type: 'input_audio_buffer.commit' }));
      });
      ws.close();
      if (capturaRef.current !== captura) return false;
      capturaRef.current = null;
      if (!final) return false;
      aoTexto(final, true);
      acumuladoRef.current = '';
      return true;
    },
    [aoTexto, desmontaAudio],
  );

  return {
    liga,
    fecha,
    get parcial(): string {
      return acumuladoRef.current.trim();
    },
  };
}
