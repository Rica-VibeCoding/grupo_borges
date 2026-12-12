'use client';

/**
 * A voz do composer: a transcrição, a fala ao vivo, o gravador e o modo da fala
 * que a caixa desenha. Saiu de `composer.tsx` (02/10) com os comentários; o que
 * a voz escreve cai no mesmo rascunho do campo.
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useSyncExternalStore,
  type Dispatch,
  type RefObject,
  type SetStateAction,
} from 'react';
import type { OrigemRascunho } from '../../lib/usa-rascunho';
import { modoDaFala } from './modo-da-fala';
import { usaFalaAoVivo } from './usa-fala-ao-vivo';
import { usaGravador } from './usa-gravador';
import {
  DITADO_INCOMPLETO,
  aparenciaDaVoz,
  diagnosticaTranscricao,
  mesclaTranscricao,
  type Impedimento,
} from './voz';

// A rota do agente desmonta o composer. Só o último ditado de cada
// rascunho atravessa essa troca, sem persistir áudio nem URL no navegador.
type Ditado = {
  audio: Blob;
  base: string;
  parcial: string;
  transcrevendo?: boolean;
  final?: string;
  falha?: Impedimento;
};
const ditados = new Map<string, Ditado>();
const ouvintes = new Set<() => void>();

function assinar(ouvinte: () => void) {
  ouvintes.add(ouvinte);
  return () => { ouvintes.delete(ouvinte); };
}

function guardar(chave: string, ditado: Ditado | null) {
  if (ditado) ditados.set(chave, ditado);
  else ditados.delete(chave);
  for (const avisar of ouvintes) avisar();
}

function finalAposEdicao(atual: string, base: string, parcial: string, final: string): string {
  if (!final) return atual;
  // A introdução ou o sufixo mudou. Não confundir "4" com o início de "42".
  const inicio = atual.indexOf(parcial);
  const fim = inicio + parcial.length;
  if (
    parcial && inicio >= 0 && inicio === atual.lastIndexOf(parcial) && !base.includes(parcial) &&
    (inicio === 0 || atual[inicio - 1] === '\n') && (fim === atual.length || /\s/.test(atual[fim]))
  ) {
    return atual.slice(0, inicio) + final + atual.slice(fim);
  }
  // Prévia editada ou ambígua: deixa ambos para revisão.
  return atual ? atual + '\n' + final : final;
}

export function usaVozDoComposer({
  agentSlug,
  agentName,
  lateral,
  texto,
  setTexto,
  setOrigemDoRascunho,
  setRecusa,
  textareaRef,
}: {
  agentSlug: string;
  agentName: string;
  lateral: boolean;
  texto: string;
  setTexto: Dispatch<SetStateAction<string>>;
  setOrigemDoRascunho: Dispatch<SetStateAction<OrigemRascunho>>;
  setRecusa: (recusa: null) => void;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
}) {
  // ---- voz ----------------------------------------------------------------
  const chave = lateral ? 'lateral:' + agentSlug : agentSlug;
  const ditado = useSyncExternalStore(assinar, () => ditados.get(chave), () => undefined);

  // ---- fala ao vivo (F3) ---------------------------------------------------
  const baseDaFalaRef = useRef('');
  const parcialRef = useRef('');
  const restaurarSelecao = useRef<(() => void) | null>(null);
  const textoRef = useRef(texto);
  useLayoutEffect(() => {
    textoRef.current = texto;
    restaurarSelecao.current?.();
    restaurarSelecao.current = null;
  }, [texto]);

  const aoComecarFala = useCallback(() => {
    baseDaFalaRef.current = textoRef.current;
    parcialRef.current = '';
  }, []);

  const aoTexto = useCallback(
    (falado: string, firme: boolean) => {
      const novo = falado.trim();
      if (!firme && !novo) return;
      const base = baseDaFalaRef.current;
      const parcial = parcialRef.current;
      const anterior = parcial ? mesclaTranscricao(base, parcial) : base;
      const campo = textareaRef.current;
      // Depois de uma edição, um delta atrasado não pode tomar a correção
      // por prévia, mesmo se o texto dele coincidir com o que foi digitado.
      if (!firme && campo && !campo.readOnly && campo.value !== anterior) return;
      setRecusa(null);
      parcialRef.current = novo;
      const atualizar = (atual: string) => {
        if (atual === anterior) return mesclaTranscricao(base, novo);
        return firme ? finalAposEdicao(atual, base, parcial, novo) : atual;
      };
      // A troca do value controlado pode levar o cursor ao fim. Só restaura
      // a seleção na mesma caixa focada e se o resultado ainda estiver lá.
      restaurarSelecao.current = null;
      if (campo && campo.ownerDocument.activeElement === campo && campo.selectionStart < campo.value.length) {
        const { selectionStart, selectionEnd, selectionDirection } = campo;
        const esperado = atualizar(campo.value);
        restaurarSelecao.current = () => {
          if (campo === textareaRef.current && campo.ownerDocument.activeElement === campo && campo.value === esperado) {
            campo.setSelectionRange(selectionStart, selectionEnd, selectionDirection);
          }
        };
      }
      setTexto(atualizar);
      setOrigemDoRascunho('stt');
    },
    [setOrigemDoRascunho, setTexto, textareaRef],
  );

  const falaAoVivo = usaFalaAoVivo({
    agentSlug,
    aoComecar: aoComecarFala,
    aoTexto,
  });

  async function transcrever({ audio, base, parcial }: Ditado): Promise<void> {
    const tentativa = { audio, base, parcial, transcrevendo: true };
    guardar(chave, tentativa);
    setRecusa(null);
    try {
      const { postAgentTranscription } = await import('@grupo_borges/cockpit-core/api');
      const { text } = await postAgentTranscription(agentSlug, audio);
      if (!text.trim()) throw new Error('stt_empty');
      if (ditados.get(chave) === tentativa) guardar(chave, { audio, base, parcial, final: text });
    } catch (erro) {
      const falha = diagnosticaTranscricao(erro);
      if (parcial) falha.resumo = DITADO_INCOMPLETO.resumo;
      if (ditados.get(chave) === tentativa) guardar(chave, { audio, base, parcial, falha });
    }
  }

  // Se o POST terminou em outra conversa, só o dono consome o resultado,
  // depois de recuperar o rascunho. Reaproveita a conciliação da prévia.
  useEffect(() => {
    if (!ditado?.final || ditados.get(chave) !== ditado) return;
    baseDaFalaRef.current = ditado.base;
    parcialRef.current = ditado.parcial;
    aoTexto(ditado.final, true);
    guardar(chave, { audio: ditado.audio, base: '', parcial: '' });
  }, [chave, ditado, aoTexto]);

  const gravador = usaGravador({
    aoGravar(audio, entregueAoVivo) {
      if (entregueAoVivo) return guardar(chave, { audio, base: '', parcial: '' });
      return transcrever({ audio, base: baseDaFalaRef.current, parcial: parcialRef.current });
    },
    aoVivo: falaAoVivo,
  });
  const faseVoz = ditado?.transcrevendo || ditado?.final ? 'transcrevendo' : gravador.fase;
  const emRevisao = faseVoz === 'ociosa' || (faseVoz === 'impedida' && !gravador.impedimento);
  const segundosVoz = gravador.segundos;
  const vozAparencia = aparenciaDaVoz(faseVoz, {
    segundos: segundosVoz,
    nome: agentName,
    impedimento: gravador.impedimento ?? undefined,
  });
  const niveisVoz = gravador.niveis;
  // Dois problemas, uma linha só: microfone que não abre e transcrição que não
  // veio. São momentos diferentes do mesmo gesto e nunca coexistem — dar duas
  // faixas de aviso ensinaria dois lugares para olhar quando a fala falha.
  const avisoDaVoz = emRevisao ? ditado?.falha ?? null : gravador.impedimento;

  // O MODO DA FALA — um valor calculado, em vez dos cinco predicados que o JSX
  // recombinava à mão em dez pontos. Equivalente exato ao que os ternários
  // montavam: `emCaptura(modo)` = `capturando(faseVoz)`, e `modo === 'travada'`
  // = `faseVoz === 'travada'`.
  //
  // Só a fala: `compactando` e `enviando` CONVIVEM com o microfone aberto, e
  // enum é para estado que se exclui — eles seguem em eixo próprio, com as
  // funções de aparência que o repo já usa. `gerando` fica de fora em qualquer
  // hipótese: é estado do AGENTE e mora na linha da bolinha.
  const modo = modoDaFala({ faseVoz, falaFalhou: avisoDaVoz !== null });
  // O ÚNICO recado da voz que ainda se vê. Gravação travada passando de 20s é
  // o teto de 30s do STT chegando: a moldura vira âmbar, e cor sem motivo
  // escrito é enfeite. O resto do que `aparenciaDaVoz` diz virou narração de
  // fase e não aparece mais — ver a linha da voz, abaixo.
  const avisoDoTetoDoStt = modo === 'travada' && vozAparencia.longa;

  return {
    // Só com falha: ditado que deu certo não ganha faixa nova acima da caixa
    // (a conversa não pula — ver faixa-da-voz-nao-empurra).
    audioGuardado: emRevisao && ditado?.falha ? ditado.audio : null,
    descartarAudio() {
      if (ditado && ditados.get(chave) === ditado) guardar(chave, null);
    },
    transcreverDeNovo: ditado?.falha ? () => {
      if (ditados.get(chave) === ditado) return transcrever(ditado);
    } : null,
    gravador,
    faseVoz,
    vozAparencia,
    niveisVoz,
    avisoDaVoz,
    modo,
    avisoDoTetoDoStt,
  };
}
