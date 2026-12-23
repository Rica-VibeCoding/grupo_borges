'use client';

/**
 * Trocar motor, momento 1 — Escolher: motor → modelo → esforço numa gaveta
 * só, e nada acontece até o Aplicar. Turno em voo volta como pergunta; o
 * servidor recusando volta com o motivo dele.
 */
import { useState } from 'react';

import type { EscolhaDeMotor, MotorFamilia, ModeloDoCatalogo } from '@grupo_borges/cockpit-core/cockpit-types';

import { rotulaModelo } from '../shell/motor';
import {
  FAMILIAS,
  achaNoCatalogo,
  esforcoCurto,
  esforcoPorExtenso,
  esforcoQueCabe,
  mesmaEscolha,
  modeloAoVoltar,
  nomeDaFamilia,
  previsaoDoAplicar,
} from '../shell/regua-da-troca';
import { pedirTroca } from '../shell/troca-de-motor-cliente';
import { escolhaNaTela } from './escolha-na-tela';
import { ACAO_PRINCIPAL, NOTA } from './estilo-da-troca';
import { Bloco, Cartao, Pilula } from './pecas';

function Segmento<T extends string>({ nome, itens, marcado, escolhe }: {
  nome: string;
  itens: readonly { id: T; nome: string }[];
  marcado: T;
  escolhe: (id: T) => void;
}) {
  return (
    <div role="radiogroup" aria-label={nome} className="ck-gv-segmento flex" style={{ padding: '3px', borderRadius: 'var(--ck-radius-pill)' }}>
      {itens.map((v) => (
        <button
          key={v.id}
          type="button"
          role="radio"
          aria-checked={marcado === v.id}
          onClick={() => escolhe(v.id)}
          className="ck-gv-segmento-opcao flex-1"
          style={{ minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-1)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-sm)', fontWeight: 500, whiteSpace: 'nowrap' }}
        >
          {v.nome}
        </button>
      ))}
    </div>
  );
}

export function Escolher({ agentSlug, nome, catalogos, ultimoPorFamilia, agora, noAr, fresco }: {
  agentSlug: string;
  nome: string;
  catalogos: Partial<Record<MotorFamilia, ModeloDoCatalogo[]>>;
  ultimoPorFamilia?: Partial<Record<MotorFamilia, string>>;
  agora: { familia: MotorFamilia; modelo: string | null; esforco: string | null };
  noAr: boolean;
  /** `false`: o que está na tela é painel guardado — dá para escolher, não aplicar. */
  fresco: boolean;
}) {
  const [tocada, setEscolha] = useState<EscolhaDeMotor | null>(null);
  const escolha = escolhaNaTela(tocada, catalogos, agora, ultimoPorFamilia);
  const [enviando, setEnviando] = useState(false);
  const [pergunta, setPergunta] = useState<'ocupado' | null>(null);
  const [recusa, setRecusa] = useState<string | null>(null);

  const catalogo = catalogos[escolha?.familia ?? agora.familia] ?? [];
  const modelo = escolha ? achaNoCatalogo(catalogo, escolha.modelo) : null;
  const atual = achaNoCatalogo(catalogos[agora.familia], agora.modelo);
  const nomeAtual = atual?.nome ?? (agora.modelo ? rotulaModelo(agora.modelo) : 'modelo não lido');
  const igual = escolha ? mesmaEscolha(escolha, agora, catalogos[agora.familia]) : true;
  const aQuente = escolha?.familia === 'anthropic' && agora.familia === 'anthropic' && noAr;

  function trocaFamilia(familia: MotorFamilia) {
    setRecusa(null);
    setPergunta(null);
    const lista = catalogos[familia] ?? [];
    const atualDaFamilia = familia === agora.familia ? agora.modelo : null;
    const alvo = modeloAoVoltar(lista, atualDaFamilia, ultimoPorFamilia?.[familia]);
    setEscolha(alvo ? { familia, modelo: alvo.modelo, esforco: esforcoQueCabe(alvo, escolha?.esforco) } : null);
  }

  function trocaModelo(m: ModeloDoCatalogo) {
    if (!escolha) return;
    setRecusa(null);
    setPergunta(null);
    setEscolha({ ...escolha, modelo: m.modelo, esforco: esforcoQueCabe(m, escolha.esforco) });
  }

  async function aplicar(force: boolean) {
    if (!escolha || enviando || !fresco) return;
    // A resposta do servidor (a pergunta, a recusa) é sobre ESTA escolha.
    setEscolha(escolha);
    setEnviando(true);
    setRecusa(null);
    const resposta = await pedirTroca(agentSlug, escolha, force);
    setEnviando(false);
    if (resposta.tipo === 'ocupado') setPergunta('ocupado');
    else if (resposta.tipo === 'recusada') setRecusa(resposta.motivo);
    else setPergunta(null);
  }

  const familiaMarcada = escolha?.familia ?? agora.familia;

  return (
    <>
      <p style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)', padding: '0 var(--ck-space-1)' }}>
        Agora: <span style={{ color: 'var(--ck-text-primary)' }}>{nomeAtual}{agora.esforco ? ` · ${esforcoPorExtenso(agora.esforco)}` : ''}</span> via {nomeDaFamilia(agora.familia)}
      </p>

      <Cartao rotulo="Motor">
        <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>Motor</span>
        <Segmento nome="Motor" itens={FAMILIAS.filter((f) => f.id === agora.familia || catalogos[f.id]?.length)} marcado={familiaMarcada} escolhe={trocaFamilia} />
      </Cartao>

      <Cartao rotulo="Modelo">
        <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>Modelo</span>
        {catalogo.length ? (
          <Bloco cru>
            <div role="radiogroup" aria-label="Modelo" className="flex flex-col" style={{ padding: 'var(--ck-space-1)' }}>
              {catalogo.map((m) => {
                const marcado = escolha?.modelo === m.modelo;
                return (
                  <button
                    key={m.modelo}
                    type="button"
                    role="radio"
                    aria-checked={marcado}
                    onClick={() => trocaModelo(m)}
                    className="ck-troca-modelo ck-veil flex items-center text-left"
                    style={{ gap: 'var(--ck-space-2)', minHeight: 'var(--ck-touch-min)', padding: '0 var(--ck-space-3)', borderRadius: 'var(--ck-radius-chip)', fontSize: 'var(--ck-text-base)' }}
                  >
                    <span aria-hidden className="shrink-0" style={{ width: '1rem', color: 'var(--ck-text-primary)' }}>{marcado ? '✓' : ''}</span>
                    <span className="min-w-0 truncate" style={{ color: 'var(--ck-text-primary)' }}>{m.nome}</span>
                    {m.recomendado ? (
                      <span className="ck-gv-pilula-contorno shrink-0" style={{ padding: '1px var(--ck-space-2)', borderRadius: 'var(--ck-radius-pill)', fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>
                        recomendado
                      </span>
                    ) : null}
                  </button>
                );
              })}
            </div>
          </Bloco>
        ) : (
          <Bloco>
            <p role="status" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
              O catálogo de {nomeDaFamilia(familiaMarcada)} não respondeu. Tente abrir a gaveta de novo.
            </p>
          </Bloco>
        )}
      </Cartao>

      {modelo && escolha ? (
        <Cartao rotulo="Esforço">
          <div className="flex items-baseline justify-between" style={{ gap: 'var(--ck-space-2)' }}>
            <span style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>Esforço</span>
            <span className="truncate" style={{ fontSize: 'var(--ck-text-xs)', color: 'var(--ck-text-secondary)' }}>o que o {modelo.nome} aceita</span>
          </div>
          <Segmento
            nome="Esforço"
            itens={modelo.esforcos_aplicaveis.map((e) => ({ id: e, nome: esforcoCurto(e) }))}
            marcado={escolha.esforco}
            escolhe={(e) => { setRecusa(null); setPergunta(null); setEscolha({ ...escolha, esforco: e }); }}
          />
        </Cartao>
      ) : null}

      {pergunta === 'ocupado' ? (
        <Bloco>
          <p role="alert" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-state-attention)' }}>
            ⚠ {nome} está no meio de um turno. Trocar agora interrompe o que ele está fazendo; a conversa fica guardada.
          </p>
          <div className="flex" style={{ gap: 'var(--ck-space-2)' }}>
            <Pilula aoTocar={() => void aplicar(true)} cor="var(--ck-state-attention)" ocupado={enviando}>Trocar agora</Pilula>
            <Pilula aoTocar={() => setPergunta(null)}>Esperar</Pilula>
          </div>
        </Bloco>
      ) : (
        <>
          {recusa ? (
            <p role="alert" style={{ ...NOTA, color: 'var(--ck-state-attention)' }}>⚠ {recusa}</p>
          ) : null}
          <button
            type="button"
            onClick={() => void aplicar(false)}
            disabled={!escolha || !modelo || igual || enviando || !fresco}
            aria-busy={enviando}
            className="ck-veil flex shrink-0 items-center justify-center"
            style={{ ...ACAO_PRINCIPAL, opacity: !escolha || !modelo || igual || !fresco ? 0.45 : 1 }}
          >
            {enviando ? 'Enviando…' : 'Aplicar'}
          </button>
          <p style={NOTA}>
            {igual || !modelo || !escolha
              ? 'Este já é o motor de agora.'
              : previsaoDoAplicar(nome, modelo.nome, escolha.esforco, aQuente, noAr)}
          </p>
        </>
      )}
    </>
  );
}
