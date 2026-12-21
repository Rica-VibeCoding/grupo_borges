'use client';

/**
 * O HISTÓRICO — terceira visão da gaveta (`?painel=conversas`; F9, F10 e a
 * rodada 2 das conversas, protótipo aprovado pelo Rica em 01/10).
 *
 * Duas camadas no mesmo lugar: a LISTA (só título e tempo) e a LEITURA de uma
 * conversa, que abre por cima com o `.ck-surge` e cujo título é o da linha
 * tocada (`layoutId`). Olhar não é trocar: quem troca é o Continuar esta, no
 * rodapé da leitura. As duas ficam montadas e alternam `data-aberto` (§5:
 * elemento removido não anima a saída).
 *
 * A lista vem em lotes de 20 do servidor, com filtro e busca lá
 * (`usa-lista-do-historico.ts`); o que já foi lido e a posição ficam no cache
 * de cliente por agente + filtro + busca, então reabrir não volta ao esqueleto.
 *
 * Enquanto a leitura está aberta, a lista fica CONGELADA nas linhas que tinha:
 * o que muda lá dentro (Concluída, 🗑, ⭐ tirada no filtro ⭐) só tira a linha
 * depois da volta, para a saída dela ser vista.
 *
 * Ocupado vem da frota ao vivo; desligado e motor religando, do `usaVidaDoAgente`.
 * A API é a palavra final: um 409 `ocupado` deixa o botão âmbar.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { MotionConfig, motion } from 'motion/react';

import { postConversaConcluida, postConversaEstrela, postConversaTitulo, type Conversa } from '@grupo_borges/cockpit-core/api';

import { usaFrota } from '../shell/frota-provider';
import { LinkFechaPainel } from '../shell/superficie-otimista';
import { LinkDaGaveta } from '../shell/vista-da-gaveta';
import { AvisoDeFalha, BarraDeEspera } from './acao-de-conversa';
import { ATUAL, ondeMostra, textoDaEspera, trocaEmCurso } from './acoes-de-conversa';
import { CartaoEmUso } from './cartao-em-uso';
import { mostraEmUso } from './conversas';
import { LeituraDoHistorico } from './leitura-do-historico';
import { ListaDoHistorico } from './lista-do-historico';
import { atualDaBase } from './paginas-do-historico';
import { Bloco } from './pecas';
import { ESPERA_DA_VOLTA_MS } from './ritmo-do-historico';
import { RodapeDaLeitura } from './rodape-da-leitura';
import { usaAcoesDeConversa } from './usa-acoes-de-conversa';
import { usaEscolhaDoHistorico, usaListaDoHistorico } from './usa-lista-do-historico';
import { usaPosicaoDaLista } from './usa-rolagem-do-historico';
import { usaVidaDoAgente } from './usa-vida-do-agente';

const ALVO_DO_CABECALHO = { minWidth: 'var(--ck-touch-min)', minHeight: 'var(--ck-touch-min)', borderRadius: 'var(--ck-radius-chip)', fontSize: 'var(--ck-text-lg)', color: 'var(--ck-text-secondary)' } as const;
const VOLTAR_AO_CHAT = { minHeight: '48px', borderRadius: 'var(--ck-gv-raio-bloco)', fontSize: 'var(--ck-text-sm)', fontWeight: 600, background: 'var(--ck-gv-ativo)', color: 'var(--ck-text-primary)' } as const;
const CAMADA = { gridArea: '1 / 1', gap: 'var(--ck-space-2)' } as const;
const erroDe = (e: unknown) => (e instanceof Error ? e.message : String(e));

export function PainelDeConversas({ agentSlug, fecharHref }: { agentSlug: string; fecharHref: string }) {
  const { agents } = usaFrota();
  const nomeDoAgente = useCallback((slug: string) => agents.find((a) => a.slug === slug)?.name ?? slug, [agents]);
  const nome = nomeDoAgente(agentSlug);
  const ocupado = agents.find((a) => a.slug === agentSlug)?.status === 'trabalhando';
  const vida = usaVidaDoAgente(agentSlug, false);
  const { filtro, escolheFiltro, busca, buscaPedida, digitando, mudaBusca } = usaEscolhaDoHistorico(agentSlug);
  const historico = usaListaDoHistorico(agentSlug, filtro, buscaPedida);
  const { base, vista: entrada, rele, muda, tira } = historico;
  const [aberta, setAberta] = useState<string | null>(null);
  const [congelada, setCongelada] = useState<string[] | null>(null);
  const [falha, setFalha] = useState<{ id: string; texto: string } | null>(null);

  // A conversa de agora sai da BASE (Todas, sem busca), lida sempre: o
  // cartão "Em uso agora" não depende do filtro escolhido.
  const lidaBase = base?.lida === true;
  const atual = useMemo(() => atualDaBase(base), [base]);

  // Toda conversa já vista fica guardada: a lista congelada e a leitura que
  // está saindo seguem desenhando uma conversa que acabou de ser excluída.
  const vistas = useRef(new Map<string, Conversa>());
  for (const c of base?.itens ?? []) vistas.current.set(c.id, c);
  for (const c of entrada?.itens ?? []) vistas.current.set(c.id, c);
  if (atual) vistas.current.set(atual.id, atual);
  const [exibida, setExibida] = useState<string | null>(null);
  const vista = exibida ? (vistas.current.get(exibida) ?? null) : null;
  const linhas = congelada ? congelada.flatMap((id) => vistas.current.get(id) ?? []).filter((c) => !c.atual && c.id !== atual?.id) : historico.linhas;

  // A área que rola é a do painel; a posição volta por agente + filtro + busca.
  const rolagem = useRef<HTMLDivElement>(null);
  usaPosicaoDaLista(rolagem, historico.loja, historico.chave, entrada?.lida === true);

  // Abrir outra leitura antes da volta terminar cancela o descongelar pendente.
  const volta = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(() => () => {
    if (volta.current) clearTimeout(volta.current);
  }, []);
  const fechaLeitura = useCallback(() => {
    setAberta(null);
    setFalha(null);
    if (volta.current) clearTimeout(volta.current);
    volta.current = setTimeout(() => setCongelada(null), ESPERA_DA_VOLTA_MS);
  }, []);

  const { buscar: relePainel } = vida;
  const acoes = usaAcoesDeConversa({
    agentSlug,
    nome,
    atual: lidaBase ? (atual?.id ?? null) : undefined,
    aoMudarLinha: () => {
      rele();
      relePainel();
    },
    tituloDe: (id) => vistas.current.get(id)?.titulo ?? null,
    aoExcluir: (id) => {
      tira(id);
      fechaLeitura();
    },
  });

  // A troca deu certo: a conversa virou a de agora e sai da lista; a leitura
  // fecha e o cartão de cima diz "Retomada agora" com o caminho do chat.
  const { trocouAgora } = acoes;
  useEffect(() => {
    if (trocouAgora) fechaLeitura();
  }, [trocouAgora, fechaLeitura]);

  const onde = ondeMostra(acoes.estado);
  const noTopo = onde !== null && (onde === ATUAL || onde !== aberta);
  const emTroca = trocaEmCurso(acoes.estado);
  const podeTrocar = !emTroca && !vida.aplicandoMotor && acoes.estado.fase !== 'excluindo';
  const porQueNao = vida.aplicandoMotor ? 'O motor está sendo trocado. Continuar volta quando ele religar.' : emTroca ? 'Há uma troca de conversa em andamento.' : null;
  const dePe = vida.carga === 'pronto' ? vida.dePe : true;
  const recusou = (tipo: 'retomar' | 'nova', id: string | null) =>
    acoes.estado.fase === 'ocupado' && acoes.estado.troca.tipo === tipo && acoes.estado.troca.alvo === id;
  const suportado = lidaBase && base?.suportado === true;
  const semSuporte = (lidaBase && base?.suportado === false) || (entrada?.lida === true && !entrada.suportado);
  const agora = Math.max(base?.lidaEm ?? 0, entrada?.lidaEm ?? 0);

  const estado = acoes.estado;
  const acaoNoTopo = !noTopo ? null : estado.fase === 'esperando' || estado.fase === 'conferindo' ? (
    <BarraDeEspera texto={textoDaEspera(estado.troca, nome)} />
  ) : estado.fase === 'falhou' ? (
    <AvisoDeFalha texto={estado.texto} aoFechar={acoes.larga} />
  ) : null;

  function abre(c: Conversa) {
    acoes.larga();
    setFalha(null);
    if (volta.current) clearTimeout(volta.current);
    setCongelada(linhas.map((x) => x.id));
    setExibida(c.id);
    setAberta(c.id);
  }

  /** ⭐ e Concluída são otimistas: viram na hora e desviram se a API recusar. */
  function marca(c: Conversa, campos: Partial<Conversa>, envia: () => Promise<unknown>, rotulo: string) {
    const antes = Object.fromEntries(Object.keys(campos).map((k) => [k, c[k as keyof Conversa]])) as Partial<Conversa>;
    muda(c, campos);
    setFalha(null);
    return envia().catch((e: unknown) => {
      muda({ ...c, ...campos }, antes);
      setFalha({ id: c.id, texto: `${rotulo}: ${erroDe(e)}` });
      throw e;
    });
  }

  const leituraInterrompe = vista ? dePe && (ocupado || recusou('retomar', vista.id)) : false;

  return (
    <MotionConfig reducedMotion="user">
      <div className="ck-gv flex min-h-0 flex-auto flex-col" style={{ gap: 'var(--ck-space-2)', padding: 'var(--ck-space-3)' }}>
        <header className="flex shrink-0 items-center" style={{ gap: 'var(--ck-space-1)', minHeight: '48px' }}>
          {aberta ? (
            <button type="button" onClick={fechaLeitura} aria-label="Voltar para a lista" className="ck-veil flex items-center justify-center" style={ALVO_DO_CABECALHO}>
              ‹
            </button>
          ) : (
            <LinkDaGaveta href={`${fecharHref}?painel=detalhes`} aria-label="Voltar para a gaveta do agente" className="ck-veil flex items-center justify-center" style={ALVO_DO_CABECALHO}>
              ‹
            </LinkDaGaveta>
          )}
          <h2 className="min-w-0 flex-1 truncate" style={{ fontSize: 'var(--ck-text-md)', fontWeight: 600, color: 'var(--ck-text-primary)' }}>
            Conversas
          </h2>
          <LinkFechaPainel href={fecharHref} rotulo="detalhes do agente" className="ck-veil flex items-center justify-center" style={ALVO_DO_CABECALHO}>
            ×
          </LinkFechaPainel>
        </header>

        <div className="grid min-h-0 flex-auto" style={{ gridTemplateRows: 'minmax(0, 1fr)' }}>
          <motion.div ref={rolagem} layoutScroll data-aberto={String(!aberta)} className="ck-surge flex min-h-0 flex-col overflow-y-auto" style={CAMADA}>
            {semSuporte ? (
              <Bloco>
                <p role="status" style={{ fontSize: 'var(--ck-text-sm)', color: 'var(--ck-text-secondary)' }}>
                  O motor deste agente não guarda conversas que o cockpit saiba ler.
                </p>
              </Bloco>
            ) : null}

            {/* A troca que voltou de um recarregar aparece mesmo antes da lista chegar. */}
            {(suportado || acaoNoTopo) && mostraEmUso(atual, acaoNoTopo !== null || trocouAgora !== null) ? (
              <CartaoEmUso
                atual={atual}
                dePe={dePe}
                acao={acaoNoTopo}
                trocouAgora={estado.fase === 'livre' ? trocouAgora : null}
                voltar={
                  <LinkFechaPainel href={fecharHref} rotulo="Conversas e voltar ao chat" className="ck-veil flex items-center justify-center" style={VOLTAR_AO_CHAT}>
                    Voltar ao chat
                  </LinkFechaPainel>
                }
              />
            ) : null}

            {semSuporte ? null : (
              <ListaDoHistorico
                raiz={rolagem}
                entrada={entrada}
                linhas={linhas}
                congelada={congelada !== null}
                provisoria={historico.provisoria}
                falhaDaBase={base?.falha && !base.lida && base.chave !== historico.chave ? base.falha.motivo : null}
                tentaBase={historico.tentaBase}
                agora={agora}
                filtro={filtro}
                escolheFiltro={escolheFiltro}
                busca={busca}
                buscando={digitando || (buscaPedida.trim() !== '' && (entrada?.ida === 'primeira' || entrada?.ida === 'revalida'))}
                mudaBusca={mudaBusca}
                aoAbrir={abre}
                carregaMais={historico.carregaMais}
                tentaDeNovo={historico.tentaDeNovo}
              />
            )}
          </motion.div>

          <div data-aberto={String(aberta !== null)} aria-hidden={aberta === null} className="ck-surge flex min-h-0 flex-col" style={CAMADA}>
            {vista ? (
              <LeituraDoHistorico
                key={vista.id}
                agentSlug={agentSlug}
                conversa={vista}
                agora={agora}
                lider={aberta === vista.id}
                nomeDoAgente={nomeDoAgente}
                rodape={
                  <RodapeDaLeitura
                    conversa={vista}
                    estado={estado}
                    nome={nome}
                    interrompe={leituraInterrompe}
                    podeTrocar={podeTrocar}
                    porQueNao={porQueNao}
                    falha={falha?.id === vista.id ? falha.texto : null}
                    aoContinuar={() => acoes.pedeRetomar(vista.id, { ocupado: leituraInterrompe, desligado: !dePe })}
                    aoEstrela={() => void marca(vista, { estrela: !vista.estrela }, () => postConversaEstrela(agentSlug, vista.id, !vista.estrela), 'A estrela não ficou').catch(() => {})}
                    aoConcluida={() =>
                      void marca(vista, { concluida: !vista.concluida }, () => postConversaConcluida(agentSlug, vista.id, !vista.concluida), 'A marca não ficou')
                        .then(fechaLeitura)
                        .catch(() => {})
                    }
                    aoRenomear={async (titulo) => {
                      const r = await postConversaTitulo(agentSlug, vista.id, titulo);
                      muda(vista, { titulo: r.titulo, titulo_origem: r.titulo_origem });
                    }}
                    aoExcluir={() => acoes.pedeExclusao(vista.id)}
                    aoConfirmar={acoes.confirma}
                    aoLargar={acoes.larga}
                    aoFecharFalha={() => setFalha(null)}
                  />
                }
              />
            ) : null}
          </div>
        </div>
      </div>
    </MotionConfig>
  );
}
