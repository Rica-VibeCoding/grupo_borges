'use client';

/**
 * A recarga de MCPs: o servidor conduz (202) e esta tela só acompanha. A
 * pendência sobrevive a sair do painel: o 409 da pergunta aberta manda responder
 * pela barra do chat, e fechar a gaveta desmonta o componente.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { ErroDaTrocaDeMotor, getAgentMcpReload, postAgentMcpReload } from '@grupo_borges/cockpit-core/api';
import type { AgentMcpReloadResponse } from '@grupo_borges/cockpit-core/api';
import { comecaMudancaDoMcp } from './mcp-guardado';
import { textoDaPergunta } from './pergunta-motor';
import { FALTA_RECARREGAR, leRecarga, recargaAndando } from './regua-da-recarga';

const INTERVALO_MS = 700;

const RECUSAS: Record<string, string> = {
  operacao_em_curso: 'Há uma troca de conversa em andamento. Recarregue quando ela terminar.',
  troca_de_motor_em_curso: 'Há uma troca de motor em andamento. Recarregue quando ela terminar.',
};

export function usaRecargaDoMcp(agentSlug: string, rele: () => void) {
  const [requerReload, setRequerReload] = useState(false);
  const [recarga, setRecarga] = useState<AgentMcpReloadResponse | null>(null);
  const [enviando, setEnviando] = useState(false);
  const [falha, setFalha] = useState<string | null>(null);
  const seguida = useRef<string | null>(null);
  const chave = `mcp-reload-pendente:${agentSlug}`;

  const lePendencia = useCallback(() => {
    try {
      return sessionStorage.getItem(chave);
    } catch {
      return null;
    }
  }, [chave]);
  const guardaPendencia = useCallback(
    (valor: string | null) => {
      setRequerReload(valor !== null);
      try {
        if (valor !== null) sessionStorage.setItem(chave, valor);
        else sessionStorage.removeItem(chave);
      } catch {}
    },
    [chave],
  );

  const desiste = useCallback(() => {
    seguida.current = null;
    setRecarga(null);
    setFalha('Perdi o andamento da recarga. Recarregue de novo.');
  }, []);

  const aplica = useCallback(
    (nova: AgentMcpReloadResponse | null) => {
      if (!nova) {
        // A API reiniciou no meio: a pendência fica, para mandar de novo.
        if (seguida.current) desiste();
        return;
      }
      const antes = lePendencia();
      const { mostra, pendencia, perdeu } = leRecarga(nova, antes, seguida.current);
      if (pendencia !== antes) guardaPendencia(pendencia);
      if (perdeu) {
        desiste();
        rele();
      }
      if (!mostra) return;
      setRecarga(nova);
      if (recargaAndando(nova.fase)) {
        seguida.current = nova.id;
        return;
      }
      seguida.current = null;
      if (nova.fase === 'falhou') {
        setFalha(nova.pergunta
          ? `Tem uma pergunta aberta na tela do agente (${textoDaPergunta(nova.pergunta)}). Responda pela barra do chat e recarregue de novo.`
          : nova.detail);
      }
      rele();
    },
    [desiste, guardaPendencia, lePendencia, rele],
  );

  useEffect(() => {
    if (lePendencia() !== null) setRequerReload(true);
    const controlador = new AbortController();
    getAgentMcpReload(agentSlug, controlador.signal).then(aplica).catch(() => {});
    return () => controlador.abort();
  }, [agentSlug, aplica, lePendencia]);

  const andando = recarga !== null && recargaAndando(recarga.fase);
  useEffect(() => {
    if (!andando) return;
    const controlador = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const le = () => {
      timer = setTimeout(() => {
        getAgentMcpReload(agentSlug, controlador.signal)
          .then(aplica)
          .catch(() => {})
          .finally(() => {
            if (!controlador.signal.aborted && seguida.current) le();
          });
      }, INTERVALO_MS);
    };
    le();
    return () => {
      controlador.abort();
      clearTimeout(timer);
    };
  }, [agentSlug, andando, aplica]);

  async function recarregar() {
    if (enviando || andando) return;
    setEnviando(true);
    setFalha(null);
    setRecarga(null);
    const terminaMudanca = comecaMudancaDoMcp(agentSlug);
    try {
      const resposta = await postAgentMcpReload(agentSlug);
      if (!resposta.tmux_delivered) {
        setFalha('O reload não chegou à sessão do agente.');
        return;
      }
      // Recarga que já andava pode ser anterior ao último toque: não quita.
      if (!resposta.ja_em_curso) guardaPendencia(resposta.id);
      seguida.current = resposta.id;
      aplica(resposta);
    } catch (erro) {
      if (erro instanceof ErroDaTrocaDeMotor && erro.detail === 'pergunta_motor_aberta' && erro.pergunta) {
        setFalha(`Tem uma pergunta aberta na tela do agente (${textoDaPergunta(erro.pergunta)}). Responda pela barra do chat e recarregue de novo.`);
      } else {
        setFalha((erro instanceof ErroDaTrocaDeMotor && RECUSAS[erro.detail ?? '']) || 'Falha ao mandar o reload.');
      }
    } finally {
      terminaMudanca();
      setEnviando(false);
      // A recarga descarta a revalidação que cruzou com ela: relê.
      rele();
    }
  }

  /** Um toque mudou a configuração: o resultado anterior deixa de valer. */
  function marcaPendente() {
    if (!andando) setRecarga(null);
    guardaPendencia(FALTA_RECARREGAR);
  }

  return { requerReload, recarga, enviando, andando, falha, setFalha, recarregar, marcaPendente };
}
