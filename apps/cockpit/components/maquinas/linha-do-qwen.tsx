/**
 * A linha do Qwen dentro da faixa do PC (Rica, 08/12): liga e desliga o
 * servidor do Qwen (tarefa `QwenServidor`, ~36 GB de RAM, não sobe com o PC).
 * O mesmo ponto e a mesma pílula da faixa; o Desligar também pede o segundo
 * toque, em linha. Só existe com o PC ligado — PC caindo ou desligado, a linha
 * some e para de ler.
 *
 * Dono: Daniel (pele).
 */
'use client';

import { useEffect, useState } from 'react';

import { faixaDoQwen, fetchQwen, intervaloDoQwen, postQwen, type EstadoQwen } from '@/lib/energia';

import { Ponto } from './faixa-de-energia';
import { PilulaDaMaquina } from './linha-aberta';

/** Lê o Qwen enquanto a linha existe: 15 s parado, 5 s subindo ou descendo; aba escondida não lê. */
function usaQwen(): [EstadoQwen | null, string | null, () => void] {
  const [qwen, setQwen] = useState<EstadoQwen | null>(null);
  const [falha, setFalha] = useState<string | null>(null);
  const [rodada, setRodada] = useState(0);
  useEffect(() => {
    let vivo = true;
    let relogio: number | undefined;
    let ultimo: EstadoQwen | null = null;
    const le = () => {
      if (document.hidden) {
        relogio = window.setTimeout(le, intervaloDoQwen(ultimo));
        return;
      }
      fetchQwen()
        .then((q) => {
          if (!vivo) return;
          ultimo = q;
          setQwen(q);
          setFalha(null);
        })
        .catch((erro) => {
          if (vivo) setFalha((erro as Error).message);
        })
        .finally(() => {
          if (vivo) relogio = window.setTimeout(le, intervaloDoQwen(ultimo));
        });
    };
    le();
    return () => {
      vivo = false;
      window.clearTimeout(relogio);
    };
  }, [rodada]);
  return [qwen, falha, () => setRodada((n) => n + 1)];
}

export function LinhaDoQwen() {
  const [qwen, falhaDaLeitura, releQwen] = usaQwen();
  const [confirmando, setConfirmando] = useState(false);
  const [pedindo, setPedindo] = useState(false);
  const [falha, setFalha] = useState<string | null>(null);
  // Pedido aceito e a leitura ainda sem andamento: já mostra o que vem, sem botão.
  const [pedido, setPedido] = useState<'desligar' | 'ligar' | null>(null);
  useEffect(() => setPedido(null), [qwen?.estado, qwen?.em_andamento]);

  const linha = qwen
    ? faixaDoQwen(pedido ? { ...qwen, em_andamento: pedido === 'desligar' ? 'desligando' : 'ligando' } : qwen)
    : null;

  async function age(acao: 'desligar' | 'ligar') {
    setPedindo(true);
    setFalha(null);
    try {
      await postQwen(acao);
      setConfirmando(false);
      setPedido(acao);
      releQwen();
    } catch (erro) {
      setFalha(`${acao === 'desligar' ? 'Não desligou o Qwen' : 'Não ligou o Qwen'}: ${(erro as Error).message}`);
    } finally {
      setPedindo(false);
    }
  }

  const aviso = falha ?? (falhaDaLeitura ? `Não consegui ler o Qwen: ${falhaDaLeitura}` : null);

  return (
    <div className="flex flex-col" style={{ borderTop: '1px solid var(--ck-edge-hairline)' }}>
      <div className="flex items-center" style={{ gap: 'var(--ck-space-2)', minHeight: 'var(--ck-touch-min)' }}>
        {linha ? <Ponto estado={linha.estado} /> : <span aria-hidden style={{ width: '8px' }} />}
        <span role="status" className="min-w-0 truncate" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-primary)' }}>
          Qwen{' '}
          <span style={{ color: 'var(--ck-text-secondary)' }}>{linha ? linha.estado.toLocaleLowerCase('pt-BR') : 'lendo…'}</span>
        </span>
        <span className="ml-auto flex items-center" style={{ gap: 'var(--ck-space-1)' }}>
          {linha?.acao === 'ligar' ? (
            <PilulaDaMaquina aria-label="Ligar o Qwen" disabled={pedindo} aria-busy={pedindo} aoTocar={() => void age('ligar')}>
              {pedindo ? 'Ligando…' : 'Ligar'}
            </PilulaDaMaquina>
          ) : linha?.acao === 'desligar' && !confirmando ? (
            <PilulaDaMaquina aria-label="Desligar o Qwen" aoTocar={() => setConfirmando(true)}>
              Desligar
            </PilulaDaMaquina>
          ) : linha?.acao === 'desligar' ? (
            <>
              <button
                type="button"
                autoFocus
                onClick={() => setConfirmando(false)}
                className="ck-veil"
                style={{
                  minHeight: 'var(--ck-touch-min)',
                  padding: '0 var(--ck-space-3)',
                  borderRadius: 'var(--ck-radius-pill)',
                  fontSize: 'var(--ck-text-sm)',
                  color: 'var(--ck-text-secondary)',
                }}
              >
                Cancelar
              </button>
              <PilulaDaMaquina perigo disabled={pedindo} aria-busy={pedindo} aoTocar={() => void age('desligar')}>
                {pedindo ? 'Desligando…' : 'Desligar Qwen'}
              </PilulaDaMaquina>
            </>
          ) : null}
        </span>
      </div>
      {aviso ? (
        <p role="alert" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-state-fail)', paddingBottom: 'var(--ck-space-2)' }}>
          {aviso}
        </p>
      ) : null}
    </div>
  );
}
