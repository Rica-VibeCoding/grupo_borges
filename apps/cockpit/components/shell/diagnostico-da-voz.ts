/**
 * O microfone e o STT que falham — o diagnóstico, sempre com uma saída. Saiu de
 * `voz.ts` (02/10) com os comentários; lá ficam o gesto, o piso e a aparência.
 */

// ---------------------------------------------------------------------------
// Microfone indisponível — o item 4 do despacho.
// ---------------------------------------------------------------------------

export type Impedimento = {
  /** O que aconteceu, na voz do Rica. */
  resumo: string;
  /** O que fazer a respeito. Nunca vazio: mensagem de erro sem saída é o mesmo
   *  botão morto que esta peça existe pra consertar. */
  saida: string;
  /** `true` quando insistir no mesmo lugar não resolve (precisa mexer em
   *  ajuste do sistema ou trocar de URL) — a tela esconde o "tentar de novo". */
  definitivo: boolean;
  /** A MÁQUINA NÃO TEM MICROFONE. Não é impedimento a explicar, é controle que
   *  não deveria estar na tela: quem lê isto retira o botão em vez de escrever
   *  um aviso (ver a nota do slot de entrada em `composer.tsx`). */
  semAparelho?: boolean;
};

/** A rota de transcrição só produz texto. Mesmo sem resposta, o arquivo
 *  continua no navegador e a tentativa não abriu um turno. */
export function diagnosticaTranscricao(erro: unknown): Impedimento {
  const motivo = motivoDaFalha(erro);
  return {
    ...motivo,
    saida: 'áudio guardado nesta aba. Nada foi enviado ao agente.' + (motivo.saida ? ' ' + motivo.saida : ''),
  };
}

function motivoDaFalha(erro: unknown): Impedimento {
  const texto =
    typeof erro === 'string'
      ? erro
      : erro instanceof Error
        ? erro.message
        : typeof erro === 'object' && erro !== null && 'message' in erro
          ? String((erro as { message: unknown }).message)
          : '';

  if (texto.includes('stt_empty')) {
    return {
      resumo: 'não veio fala nenhuma no áudio',
      saida: 'Segure o botão, espere meio segundo e fale — o começo costuma se perder',
      definitivo: false,
    };
  }
  if (texto.includes('stt_timeout')) {
    return {
      resumo: 'o áudio passou do tempo que o servidor transcreve',
      saida: 'Grave em trechos mais curtos — o teto é 30s de processamento',
      definitivo: false,
    };
  }
  if (texto.includes('stt_script_not_found')) {
    return {
      resumo: 'o servidor está sem o script de transcrição',
      saida: 'Mande por texto e avise o Pavan',
      definitivo: true,
    };
  }
  if (texto.includes('stt_failed')) {
    return {
      resumo: 'a transcrição falhou no servidor',
      saida: '',
      definitivo: false,
    };
  }
  if (texto.includes('422')) {
    return {
      resumo: 'o servidor recusou o formato ou o tamanho do áudio',
      saida: 'Áudios acima de 10 MB não sobem — grave um trecho menor',
      definitivo: false,
    };
  }
  return {
    resumo: 'a transcrição falhou',
    saida: '',
    definitivo: false,
  };
}

export function impedimentoDeContexto(): Impedimento {
  return {
    resumo: 'o navegador não libera o microfone nesta página',
    saida: 'abra o cockpit pelo endereço .ts.net, não pelo IP 100.x — o microfone só existe em HTTPS',
    definitivo: true,
  };
}

/** Traduz o erro do `getUserMedia`. Os nomes vêm do padrão e são os mesmos em
 *  Safari, Chrome e Firefox; o `name` é o contrato, a `message` não é. */
export function diagnosticaMicrofone(erro: unknown): Impedimento {
  const nome =
    typeof erro === 'object' && erro !== null && 'name' in erro
      ? String((erro as { name: unknown }).name)
      : '';

  switch (nome) {
    case 'NotAllowedError':
    case 'SecurityError':
      return {
        resumo: 'microfone bloqueado para esta página',
        saida: 'no iPhone: Ajustes ▸ Safari ▸ Microfone, ou o "aA" na barra de endereço ▸ Ajustes do Site',
        definitivo: true,
      };
    case 'NotFoundError':
      // `OverconstrainedError` morava junto e SAIU: ele diz "o aparelho existe,
      // as exigências é que não fecham", e a exigência daqui é `{ audio: true }`
      // — a mais frouxa que existe. Agrupar os dois faria um aparelho presente
      // ser tratado como ausente e o botão sumir por engano.
      return {
        resumo: 'nenhum microfone encontrado',
        saida: 'conecte um microfone ou use o teclado',
        definitivo: true,
        semAparelho: true,
      };
    case 'NotReadableError':
      return {
        resumo: 'o microfone está ocupado por outro app',
        saida: 'feche quem está usando (chamada, gravador) e tente de novo',
        definitivo: false,
      };
    case 'AbortError':
      return {
        resumo: 'a captura foi interrompida',
        saida: 'tente de novo',
        definitivo: false,
      };
    default:
      return {
        resumo: 'não consegui abrir o microfone',
        saida: 'tente de novo, ou use o teclado',
        definitivo: false,
      };
  }
}
