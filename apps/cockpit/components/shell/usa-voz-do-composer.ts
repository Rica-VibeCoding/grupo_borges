'use client';

/**
 * A voz do composer: a transcrição, a fala ao vivo, o gravador e o modo da fala
 * que a caixa desenha. Saiu de `composer.tsx` (02/10) com os comentários; o que
 * a voz escreve cai no mesmo rascunho do campo.
 */
import {
  useCallback,
  useLayoutEffect,
  useRef,
  useState,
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
  texto,
  setTexto,
  setOrigemDoRascunho,
  setRecusa,
  textareaRef,
}: {
  agentSlug: string;
  agentName: string;
  texto: string;
  setTexto: Dispatch<SetStateAction<string>>;
  setOrigemDoRascunho: Dispatch<SetStateAction<OrigemRascunho>>;
  setRecusa: (recusa: null) => void;
  textareaRef: RefObject<HTMLTextAreaElement | null>;
}) {
  // ---- voz ----------------------------------------------------------------
  const [falhaDaFala, setFalhaDaFala] = useState<Impedimento | null>(null);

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
      setFalhaDaFala(null);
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

  const subirAudio = useCallback(
    async (audio: Blob) => {
      const parcial = falaAoVivo.parcial;
      setRecusa(null);
      setFalhaDaFala(null);
      try {
        const { postAgentTranscription } = await import('@grupo_borges/cockpit-core/api');
        const { text: falado } = await postAgentTranscription(agentSlug, audio);
        if (!falado.trim()) throw new Error('stt_empty');
        aoTexto(falado, true);
      } catch (erro) {
        setFalhaDaFala(parcial ? DITADO_INCOMPLETO : diagnosticaTranscricao(erro));
      }
    },
    [agentSlug, falaAoVivo, aoTexto],
  );

  const gravador = usaGravador({
    aoIniciar: () => setFalhaDaFala(null),
    aoGravar: subirAudio,
    aoVivo: falaAoVivo,
  });
  const faseVoz = gravador.fase;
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
  const avisoDaVoz =
    faseVoz === 'impedida'
      ? gravador.impedimento ?? null
      : falhaDaFala;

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
    setFalhaDaFala,
    gravador,
    faseVoz,
    vozAparencia,
    niveisVoz,
    avisoDaVoz,
    modo,
    avisoDoTetoDoStt,
  };
}
