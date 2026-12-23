/**
 * O miolo da tela Abertos para uma máquina: o cartão de desempenho (o mesmo
 * desenho do cartão da VPS, mais a temperatura), a linha "Tela" e a lista do
 * que está aberto.
 *
 * Ciclo próprio de 10 s, só com a tela aberta e a aba visível — o mesmo
 * `setInterval` + `visibilitychange` do `usa-recursos-locais`. Não usa o resumo
 * compartilhado de 30 s (`usa-resumo-da-maquina`): aqui o Rica está olhando e
 * acabou de fechar alguma coisa, 30 s seria velho. A ponte guarda só 3 s.
 *
 * Leitura que falha DEPOIS da primeira mantém a última na tela, como no cartão
 * da VPS. Máquina fora do ar não inventa número: barras vazias e o motivo.
 *
 * Dono: Daniel (pele).
 */
'use client';

import { useCallback, useEffect, useState } from 'react';

import { BarraDeMedida } from '@/components/shell/barra-de-medida';
import { IconeCursor } from '@/components/shell/icones';
import { emAlerta, formataTamanho, fracaoDaBarra } from '@/components/shell/recursos-da-vps';
import {
  fetchAbertos,
  fetchContaDaMaquina,
  fetchResumo,
  postContaDaMaquina,
  FalhaDaMaquina,
  temperaturaEmAlerta,
  textoDaTela,
  type Abertos,
  type ItemAberto,
  type Resumo,
  type ResumoOnline,
} from '@/lib/maquinas';
import {
  esquecerAbertos,
  guardaAbertos,
  guardaResumo,
  marcaDosAbertos,
  ultimoResumo,
  ultimosAbertos,
} from '@/lib/ultima-leitura-da-maquina';

import { CartaoDaConta } from './cartao-da-conta';
import { ListaDeAbertos } from './lista-de-abertos';

const INTERVALO_MS = 10_000;
/** Quanto o "Liberou" fica: menos que um ciclo, então a linha sai no seguinte. */
const MOSTRA_LIBEROU_MS = 8_000;

export type Liberados = Record<string, { item: ItemAberto; mb: number | null; ate: number }>;

export type LeituraDosAbertos = { abertos: Abertos } | { falha: string; status?: number } | null;

export function PainelDaMaquina({
  id,
  nome,
  nomeNoCartao,
}: {
  id: string;
  nome: string;
  /** Uma máquina só: sem trilho de abas, o nome vira o cabeçalho do cartão. */
  nomeNoCartao: boolean;
}) {
  // Nasce com a última leitura desta máquina; a primeira rodada já revalida.
  const [resumo, setResumo] = useState<Resumo | null>(() => ultimoResumo(id) ?? null);
  const [abertos, setAbertos] = useState<LeituraDosAbertos>(() => {
    const guardados = ultimosAbertos(id);
    return guardados ? { abertos: guardados } : null;
  });
  // Fechar só libera com a lista lida nesta montagem: a guardada serve para olhar.
  const [fresco, setFresco] = useState(false);
  // O que acabou de fechar fica na lista com o "Liberou" por um tempo fixo: a
  // releitura que chega logo depois (a do ciclo, ou a da aba voltando a ficar
  // visível) já não traz o item, e sem isto o recado sumiria no mesmo instante.
  const [liberados, setLiberados] = useState<Liberados>({});

  useEffect(() => {
    let vivo = true;
    let emVoo = false;
    const le = () => {
      if (document.hidden || emVoo) return;
      emVoo = true;
      const marca = marcaDosAbertos(id);
      Promise.allSettled([
        fetchResumo(id).then((novo) => {
          guardaResumo(id, novo);
          if (vivo) setResumo(novo);
        }),
        fetchAbertos(id).then(
          (novo) => {
            guardaAbertos(id, novo, marca);
            if (!vivo) return;
            setAbertos({ abertos: novo });
            setFresco(true);
          },
          (erro: Error) => {
            esquecerAbertos(id);
            if (vivo) setAbertos({ falha: erro.message, status: erro instanceof FalhaDaMaquina ? erro.status : undefined });
          },
        ),
      ]).finally(() => {
        emVoo = false;
      });
    };
    le();
    const ronda = window.setInterval(le, INTERVALO_MS);
    document.addEventListener('visibilitychange', le);
    return () => {
      vivo = false;
      window.clearInterval(ronda);
      document.removeEventListener('visibilitychange', le);
    };
  }, [id]);

  const lerConta = useCallback((signal: AbortSignal) => fetchContaDaMaquina(id, signal), [id]);
  const trocarConta = useCallback((contaId: string) => postContaDaMaquina(id, contaId), [id]);

  const online = resumo?.online ? resumo : null;
  const fora = resumo && !resumo.online ? resumo : null;

  return (
    <>
      <section
        aria-label={`Desempenho: ${nome}`}
        className="ck-vps ck-vps-tom flex flex-col"
        style={{ gap: 'var(--ck-space-3)', padding: 'var(--ck-space-3) var(--ck-space-4)' }}
      >
        {nomeNoCartao ? (
          <div className="flex items-baseline" style={{ gap: 'var(--ck-space-2)', minHeight: '24px' }}>
            <h2 style={{ fontSize: 'var(--ck-text-base)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>{nome}</h2>
            <span
              className="ck-tabular ml-auto min-w-0 truncate"
              style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}
            >
              {online ? `${formataTamanho(online.ram.livre_mb)} de RAM livres` : '\u00a0'}
            </span>
          </div>
        ) : null}

        {/* Três por linha: Swap e GPU entram sem o cartão crescer (Rica, 07/12). */}
        <div
          className="grid"
          style={{ gridTemplateColumns: 'repeat(3, minmax(0, 1fr))', gap: 'var(--ck-space-3)' }}
        >
          <Medidas dados={online} />
        </div>

        <p
          role="status"
          className="flex items-center"
          style={{
            gap: 'var(--ck-space-2)',
            minHeight: '24px',
            fontSize: 'var(--ck-text-sm)',
            color: online?.tela.em_uso ? 'var(--ck-text-primary)' : 'var(--ck-text-secondary)',
          }}
        >
          {fora ? (
            `${nomeNoCartao ? 'Fora do ar' : `${nome} fora do ar`}: ${fora.motivo}. Tento de novo sozinho.`
          ) : online ? (
            <>
              <IconeCursor tamanho={16} className="shrink-0" />
              {textoDaTela(online.tela)}
            </>
          ) : (
            ' '
          )}
        </p>
      </section>

      {/* A máquina fora do ar não tem conta para ler: o cartão some com ela. */}
      {fora ? null : <CartaoDaConta nomeDaMaquina={nome} ler={lerConta} trocar={trocarConta} />}

      <ListaDeAbertos
        maquina={id}
        leitura={abertos}
        liberados={liberados}
        fresco={fresco}
        aoFechar={(item, mb) => {
          // O item fechado não pode voltar na próxima abertura da tela.
          esquecerAbertos(id);
          setLiberados((antes) => ({ ...antes, [item.id]: { item, mb, ate: Date.now() + MOSTRA_LIBEROU_MS } }));
        }}
      />
    </>
  );
}

function Medidas({ dados }: { dados: ResumoOnline | null }) {
  const temperatura = dados?.temperatura_c ?? null;
  const swap = dados?.swap ?? null;
  const gpu = dados?.gpu ?? null;
  const pct = (valor: number | null) => (valor === null ? null : `${Math.round(valor)}%`);
  const graus = (valor: number | null) => (valor === null ? null : `${Math.round(valor)} °C`);
  return (
    <>
      <BarraDeMedida
        medida="cpu"
        rotulo="CPU"
        valor={pct(dados?.cpu_pct ?? null)}
        pct={dados?.cpu_pct ?? null}
        fracao={fracaoDaBarra(dados?.cpu_pct ?? null)}
        alerta={emAlerta('cpu', dados?.cpu_pct ?? null)}
        detalhe={dados ? 'uso do processador' : 'sem leitura ainda'}
      />
      <BarraDeMedida
        medida="ram"
        rotulo="RAM"
        valor={pct(dados?.ram.pct ?? null)}
        pct={dados?.ram.pct ?? null}
        fracao={fracaoDaBarra(dados?.ram.pct ?? null)}
        alerta={emAlerta('ram', dados?.ram.pct ?? null)}
        detalhe={
          dados ? `${formataTamanho(dados.ram.usado_mb)} de ${formataTamanho(dados.ram.total_mb)}` : 'sem leitura ainda'
        }
      />
      {/* Ocupação de swap não é alarme (a troca é que é, e o painel não a mede):
          a barra fica sem cor. */}
      <BarraDeMedida
        medida="swap"
        rotulo="Swap"
        valor={pct(swap?.pct ?? null)}
        pct={swap?.pct ?? null}
        fracao={fracaoDaBarra(swap?.pct ?? null)}
        alerta={false}
        detalhe={
          swap
            ? `${formataTamanho(swap.usado_mb)} de ${formataTamanho(swap.total_mb)}`
            : dados
              ? 'sem swap'
              : 'sem leitura ainda'
        }
      />
      <BarraDeMedida
        medida="disco"
        rotulo="Disco"
        valor={pct(dados?.disco.pct ?? null)}
        pct={dados?.disco.pct ?? null}
        fracao={fracaoDaBarra(dados?.disco.pct ?? null)}
        alerta={emAlerta('disco', dados?.disco.pct ?? null)}
        detalhe={
          dados
            ? `${formataTamanho(dados.disco.livre_mb)} livres de ${formataTamanho(dados.disco.total_mb)}`
            : 'sem leitura ainda'
        }
      />
      {/* Barra de 0 a 100 °C: o pacote do processador desliga perto disso.
          "Temp." porque a coluna é um terço do cartão no iPhone. */}
      <BarraDeMedida
        medida="temperatura"
        rotulo="Temp."
        valor={graus(temperatura)}
        textoAcessivel={graus(temperatura) ?? undefined}
        pct={temperatura}
        fracao={fracaoDaBarra(temperatura)}
        alerta={temperaturaEmAlerta(temperatura)}
        detalhe={dados ? (temperatura === null ? 'sem sensor' : 'temperatura do processador') : 'sem leitura ainda'}
      />
      {/* Só quem tem placa de vídeo (PC e notebook): sem ela, a casa fica vazia. */}
      {gpu ? (
        <BarraDeMedida
          medida="gpu"
          rotulo="GPU"
          valor={pct(gpu.pct)}
          pct={gpu.pct}
          fracao={fracaoDaBarra(gpu.pct)}
          alerta={emAlerta('cpu', gpu.pct) || temperaturaEmAlerta(gpu.temperatura_c)}
          detalhe={[
            gpu.vram_usado_mb !== null && gpu.vram_total_mb !== null
              ? `memória de vídeo ${formataTamanho(gpu.vram_usado_mb)} de ${formataTamanho(gpu.vram_total_mb)}`
              : null,
            graus(gpu.temperatura_c),
          ]
            .filter(Boolean)
            .join(', ') || 'uso da placa de vídeo'}
        />
      ) : null}
    </>
  );
}
