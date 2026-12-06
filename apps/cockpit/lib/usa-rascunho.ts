'use client';

/**
 * O RASCUNHO SOBREVIVE — o que ele escreveu e não mandou continua lá depois de
 * recarregar a página.
 *
 * Existe por um caso concreto: no iPhone, puxar a tela para baixo recarrega. O
 * Rica escreve meia mensagem, o dedo esbarra, e o texto morre — sem aviso, sem
 * lugar nenhum onde procurá-lo. É o mesmo defeito de 05/08 (mensagem que evapora
 * calada) por uma porta que ninguém tinha olhado: a do navegador, não a do
 * composer.
 *
 * ## Por que a leitura mora num efeito, e não no `useState` inicial
 *
 * O servidor renderiza esta página e não tem `localStorage`. Semear o estado
 * inicial com ele daria HTML diferente no servidor e no cliente — o mismatch de
 * hidratação que o React trata como erro. Então o campo nasce vazio dos dois
 * lados e o texto salvo entra no primeiro efeito, depois da hidratação.
 *
 * ## Por que a gravação espera o carregamento
 *
 * Sem a trava, a primeira passada do efeito de gravar (com o estado ainda vazio)
 * apagaria o que estava salvo antes de o efeito de leitura rodar. A ordem entre
 * os dois é garantida — efeitos rodam na ordem de declaração —, mas depender
 * disso é frágil: a trava torna a intenção explícita.
 *
 * ## Uma chave por agente e por modo
 *
 * O rascunho da conversa com o Felipe não pode aparecer na do Barsi. Trocar de
 * agente recarrega do zero — por isso `chaveCarregada` guarda a chave que foi
 * carregada. A caixa lateral tem a própria chave.
 */
import { useEffect, useState } from 'react';

export function chaveDoRascunho(agentSlug: string, tipo: 'principal' | 'lateral' = 'principal'): string {
  const prefixo = tipo === 'lateral' ? 'ck:rascunho-lateral:' : 'ck:rascunho:';
  return `${prefixo}${agentSlug}`;
}

/** Teto de segurança: o `localStorage` costuma ter ~5 MB por origem, e um
 *  rascunho gigante ali dentro derrubaria a gravação de todo o resto com
 *  `QuotaExceededError`. O limite de envio já é 65.536 (`porta-de-envio.ts`);
 *  o dobro cobre o texto legítimo com folga e ainda protege a cota. */
const TETO = 131072;

export type OrigemRascunho = 'text' | 'stt';

export type RascunhoPersistido = {
  texto: string;
  origem: OrigemRascunho;
};

export function codificaRascunho(rascunho: RascunhoPersistido): string {
  return JSON.stringify({
    versao: 1,
    texto: rascunho.texto.slice(0, TETO),
    origem: rascunho.origem,
  });
}

export function decodificaRascunho(salvo: string | null): RascunhoPersistido {
  if (!salvo) return { texto: '', origem: 'text' };
  try {
    const valor = JSON.parse(salvo) as Record<string, unknown>;
    if (
      valor.versao === 1 &&
      typeof valor.texto === 'string' &&
      (valor.origem === 'text' || valor.origem === 'stt')
    ) {
      return { texto: valor.texto, origem: valor.origem };
    }
  } catch {
    // Formato anterior: o valor inteiro era o texto.
  }
  return { texto: salvo, origem: 'text' };
}

export function usaRascunho(agentSlug: string, tipo?: 'principal' | 'lateral') {
  const chave = chaveDoRascunho(agentSlug, tipo);
  const [texto, setTexto] = useState('');
  const [origem, setOrigem] = useState<OrigemRascunho>('text');
  const [chaveCarregada, setChaveCarregada] = useState<string | null>(null);

  useEffect(() => {
    let salvo: string | null = null;
    try {
      salvo = window.localStorage.getItem(chave);
    } catch {
      // Modo privativo do Safari e cota estourada lançam aqui. Perder a
      // persistência é aceitável; derrubar o composer não é.
    }
    const rascunho = decodificaRascunho(salvo);
    setTexto((atual) => (chaveCarregada === null && !salvo ? atual : rascunho.texto));
    setOrigem(rascunho.origem);
    setChaveCarregada(chave);
  }, [chave]);

  useEffect(() => {
    if (chaveCarregada !== chave) return;
    try {
      if (texto) {
        window.localStorage.setItem(
          chave,
          codificaRascunho({ texto, origem }),
        );
      } else window.localStorage.removeItem(chave);
    } catch {
      // idem
    }
  }, [texto, origem, chave, chaveCarregada]);

  const trocouDeChave = chaveCarregada !== null && chaveCarregada !== chave;
  return [trocouDeChave ? '' : texto, setTexto, trocouDeChave ? 'text' : origem, setOrigem] as const;
}
