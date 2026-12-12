'use client';

import { voaParaBolha } from '../../lib/voo-do-envio';
import {
  confirmaAnexoPendente,
  descartaAnexoPendente,
  devolveLegenda,
  naoConfirmaAnexoPendente,
  registraAnexoPendente,
} from '../../lib/anexo-pendente';
import type { OrigemEnvio } from '../../lib/usa-envio';
import { useId, useRef, type FormEvent } from 'react';
import { perguntar, TETO_DA_PERGUNTA, usaLateral } from '../../lib/lateral';
import { arquivoRetido, usaAnexo } from '../../lib/usa-anexo';
import { usaRascunho } from '../../lib/usa-rascunho';
import { BarraCompact } from './barra-compact';
import { BlocoDeComandos } from './bloco-de-comandos';
import { PainelLateral } from './painel-lateral';
import { BlocoDaFila } from './bloco-da-fila';
import { type Motor } from './motor';
import { BarraPerguntaMotor } from './barra-pergunta-motor';
import { PerguntasDoAgente } from '../feed/cartao-pergunta';
import { usaPesquisaAtiva } from './usa-pesquisa';
import { emCaptura } from './modo-da-fala';
import { MotionConfig } from 'motion/react';
import { usaEnvioDoComposer } from './usa-envio-do-composer';
import { AvisosDoComposer } from './avisos-do-composer';
import { BaseDaCaixa } from './base-da-caixa';
import { CaixaDoComposer } from './caixa-do-composer';
import { CampoDoComposer } from './campo-do-composer';
import { LinhaDaVoz } from './linha-da-voz';
import { usaAlturaDoCampo, usaMiniaturaRecolhida } from './usa-forma-da-caixa';
import { usaTecladoTouch } from './usa-teclado-touch';
import { usaTurnoDoAgente } from './usa-turno-do-agente';

export type ComposerProps = {
  agentSlug: string;
  agentName: string;
  motor: Motor;
};

export function Composer({
  agentSlug,
  agentName,
  motor,
}: ComposerProps) {
  // O campo é PERSISTIDO por agente: recarregar a página (no iPhone, puxar a
  // tela pra baixo) não pode apagar o que ele escreveu e não mandou. Ver
  // `lib/usa-rascunho.ts`.
  const lateral = usaLateral(agentSlug);
  const painelLateralAberto = lateral.aberta && lateral.trocas.length > 0;
  const principal = usaRascunho(agentSlug);
  const rascunhoLateral = usaRascunho(agentSlug, 'lateral');
  const [texto, setTexto, , setOrigemDoRascunho] = lateral.aberta ? rascunhoLateral : principal;
  const [textoPrincipal, setTextoPrincipal, , setOrigemPrincipal] = principal;
  const textoAtualRef = useRef(textoPrincipal);
  textoAtualRef.current = textoPrincipal;
  const vooEmCursoRef = useRef(false);
  const substituicaoIntegralRef = useRef(false);
  // O toggle do `/pesquisa` mora na GAVETA desde 28/09; aqui só se lê.
  const pesquisaAtiva = usaPesquisaAtiva(agentSlug);
  const turno = usaTurnoDoAgente(agentSlug);
  const { daFrota, parando, gerando, interromper } = turno;
  const idAnuncio = useId();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const quadroAnexoRef = useRef<HTMLDivElement>(null);
  const tecladoTouch = usaTecladoTouch();

  const anexo = usaAnexo(agentSlug);
  // O arquivo na mão atravessa três fases (`escolhido`, `enviando` e o `erro`
  // de upload) — por isso a pergunta não se responde por uma fase só.
  const retidoAnexo = arquivoRetido(anexo.estado);
  // HÁ GESTO PARA DESPACHAR? A foto sozinha já é um — sem `retidoAnexo` aqui,
  // anexar sem escrever legenda deixava a imagem na tela e nenhum botão que a
  // mandasse. Vale para os dois slots, e é a única pergunta que ambos fazem.
  const temConteudo = texto.trim() !== '' || retidoAnexo !== null;
  // Campo vazio e nada anexado: a caixa é UMA fileira (28/09). Com qualquer
  // caractere, inclusive quebra de linha, volta às duas. Regra no globals.css.
  const miniaturaRecolhida = usaMiniaturaRecolhida(anexo);
  const umaLinha = texto === '' && retidoAnexo === null && miniaturaRecolhida;
  // O `+` mora dentro da caixa e a gaveta fora dela (o `overflow: hidden` do
  // form recortaria o painel). A ref costura os dois: é por ela que o `Escape`
  // devolve o foco ao botão que abriu.
  const botaoAnexoRef = useRef<HTMLButtonElement>(null);

  async function enviarAnexo(corpo: string, corpoParaEnviar: string, origem: OrigemEnvio): Promise<boolean> {
    // UM GESTO, UMA ENTREGA: o arquivo sobe com o texto como legenda, no mesmo
    // multipart. Não existe mensagem de texto separada — duas requisições dariam
    // duas entregas ao tmux, e o agente veria a legenda antes ou depois do
    // arquivo sem ordem garantida.
    if (retidoAnexo) {
      // O VOO DO ANEXO (28/09): a miniatura decola do composer e pousa na bolha
      // otimista do feed, que mostra o arquivo LOCAL com "enviando…" até o
      // upload voltar. A legenda sai do campo no mesmo quadro — ela está na
      // bolha. Se o upload falhar, a bolha sai, o arquivo volta para a
      // miniatura com o motivo (`usa-anexo.ts`) e a legenda volta para o campo,
      // em cima do que foi escrito depois: nada evapora, nas duas metades. Se
      // ele não CONFIRMAR (`tmux_delivered: false`, rede caindo depois do
      // upload), é o `nao-confirmado` do texto: a bolha fica, o aviso âmbar
      // fala, e nem arquivo nem legenda voltam — reenviar duplicaria.
      //
      // A marca do voo segura o segundo toque no quadro entre o gesto e o
      // callback da View Transition; dali em diante a fase é `enviando` e quem
      // segura é a porta (`anexo-em-voo`) e a trava muda do `usa-anexo.ts`.
      vooEmCursoRef.current = true;
      const retido = retidoAnexo;
      let idAnexo: string | null = null;
      let entrega: Promise<boolean> = Promise.resolve(false);
      await voaParaBolha(
        retido.especie === 'document' ? null : quadroAnexoRef.current,
        () => {
          setTextoPrincipal('');
          setOrigemPrincipal('text');
          // Documento não tem bolha visual: sobe como sempre subiu, sem voo e
          // com a miniatura na caixa até a entrega.
          if (retido.especie === 'image' || retido.especie === 'video') {
            const id = registraAnexoPendente(agentSlug, {
              url: URL.createObjectURL(retido.arquivo),
              especie: retido.especie,
              legenda: corpoParaEnviar,
              nome: retido.arquivo.name,
            });
            idAnexo = id;
            entrega = anexo.enviar(
              corpoParaEnviar,
              (resposta) => confirmaAnexoPendente(agentSlug, id, resposta),
              (resposta) =>
                resposta
                  ? confirmaAnexoPendente(agentSlug, id, resposta)
                  : naoConfirmaAnexoPendente(agentSlug, id),
            );
            return id;
          }
          entrega = anexo.enviar(corpoParaEnviar);
          return null;
        },
        'anexo',
      );
      vooEmCursoRef.current = false;
      if (!(await entrega)) {
        if (idAnexo !== null) descartaAnexoPendente(agentSlug, idAnexo);
        const atual = textoAtualRef.current;
        setTextoPrincipal(devolveLegenda(corpo, atual));
        if (corpo.trim()) {
          setOrigemPrincipal((vigente) =>
            atual.trim() === '' ? origem : vigente === 'stt' || origem === 'stt' ? 'stt' : 'text',
          );
        }
        // A entrega falhou DEPOIS do POST (recusa do tmux, 4xx/5xx, rede). A
        // porta não cobre este caso — ela só vê o gesto ANTES de subir —, então
        // quem responde ao toque é este sinal, a mesma resposta física da
        // recusa de porta. O motivo fica na miniatura, acima do teclado.
        setSinalRecusa(true);
      }
      return true;
    }
    return false;
  }

  const {
    enviar, acionar, aparencia, voz, estadoCompact, cancelarCompact, travaCompact, faseLocal,
    sinalRecusa, setSinalRecusa, avisoDaPorta, bloco,
  } = usaEnvioDoComposer({
    agentSlug, agentName, principal, texto, setTexto, setOrigemDoRascunho, pesquisaAtiva,
    textareaRef, vooEmCursoRef, turno, anexo, enviarAnexo,
  });
  usaAlturaDoCampo(textareaRef, texto);

  const { setFalhaDaFala, gravador, faseVoz, vozAparencia, niveisVoz, avisoDaVoz, modo,
    avisoDoTetoDoStt } = voz;
  const ditadoPendente = faseVoz === 'transcrevendo';
  const despachoEmCena = temConteudo && modo !== 'travada' && !ditadoPendente;
  // O que muda a FORMA da caixa: é só nisso que a Motion mede o layout. Sem a
  // dependência ela mediria a cada render, e a onda da voz renderiza o
  // composer a 60 quadros por segundo. O despacho entra porque tirar o botão
  // de enviar anda os botões — o deslize antigo por CSS saiu em 30/09.
  const formaDaCaixa = `${texto}|${retidoAnexo !== null}|${miniaturaRecolhida}|${despachoEmCena}`;
  const pararEmCena = gerando && !emCaptura(modo);

  // CONVERSA LATERAL aberta: a caixa pergunta ao lado em vez de mandar pro
  // agente. O anexo fica onde está — a lateral é só texto.
  async function perguntarAoLado(corpo: string): Promise<boolean> {
    if (!corpo.trim()) return false;
    // Passou do teto, o texto fica na caixa para ser cortado — o aviso sai no painel.
    if (corpo.trim().length <= TETO_DA_PERGUNTA) {
      setTexto('');
      setOrigemDoRascunho('text');
    }
    void perguntar(agentSlug, corpo);
    return true;
  }
  async function enviarDoCampo(corpo: string): Promise<boolean> {
    if (ditadoPendente) return false;
    return lateral.aberta ? perguntarAoLado(corpo) : enviar(corpo);
  }
  function aoSubmeter(e: FormEvent) {
    e.preventDefault();
    enviarDoCampo(texto);
  }

  return (
    // `user`: com movimento reduzido no aparelho, a Motion não anima layout.
    <MotionConfig reducedMotion="user">
      {/* A borda progressiva fica antes da coluna para pintar atrás do composer. */}
      <div aria-hidden className="ck-borda-progressiva">
        <div />
        <div />
        <div />
        <div />
        <div />
        <div className="ck-borda-tinta" />
      </div>
    <div style={{ display: 'flex', flexDirection: 'column', gap: 'var(--ck-space-1)', position: 'relative' }}>
      {/* O "trocar mesmo?" do Claude Code, se aparecer apesar do chip esperar o
          ocioso e o back responder sozinho — ver `barra-pergunta-motor.tsx`. */}
      <BarraPerguntaMotor agentSlug={agentSlug} />
      <PerguntasDoAgente agentSlug={agentSlug} />
      {/* A FILA DA ESPERA — entre o indicador de trabalho e a caixa, nunca
          dentro dela: o campo é o que está sendo escrito agora, a fila é o que
          já saiu das mãos. */}
      <BlocoDaFila {...bloco} />
      <LinhaDaVoz
        avisoDaVoz={avisoDaVoz}
        setFalhaDaFala={setFalhaDaFala}
        gravador={gravador}
        vozAparencia={vozAparencia}
        faseVoz={faseVoz}
        avisoDoTetoDoStt={avisoDoTetoDoStt}
      />
      {/* A FAIXA RESERVADA (Rica, 05/12): lateral, comandos e, desde 06/12, a Nova conversa. O
          compact toma o lugar dela enquanto corre; a lateral aberta também.
          Colada na caixa, abaixo da fila e da linha da voz: as duas reservam
          espaço mesmo vazias e afastavam a faixa ~35px da caixa (Rica, 05/12). */}
      {/* Aberta e sem pergunta: fica a faixa, com o botão aceso — painel vazio
          era uma caixa de explicação acima da caixa (Rica, 05/12). */}
      {/* Na largura da caixa, como no celular (Rica, 07/12): no desktop a faixa
          e a lateral esticavam até as bordas da coluna. */}
      <div
        hidden={!painelLateralAberto && (estadoCompact.fase !== 'ocioso' || daFrota?.status === 'offline')}
        className="mx-auto w-full"
        style={{ maxWidth: 'var(--ck-w-composer)' }}
      >
      {painelLateralAberto ? (
        <PainelLateral
          agentSlug={agentSlug}
          enviando={faseLocal === 'enviando'}
          mandarPraPrincipal={(corpo, aoConcluirPost) => enviar(corpo, true, 'text', aoConcluirPost)}
        />
      ) : (
        // ESCONDIDO, não desmontado: o `/compact` acende a barra antes do POST,
        // e desmontar aqui jogava fora o aviso de falha que volta depois dele.
        // Agente fora do ar: comando nenhum tem pane para chegar.
        <BlocoDeComandos agentSlug={agentSlug} aoAlternarLateral={() => textareaRef.current?.focus()} />
      )}
      </div>
      {/* A espera do `/compact` no lugar da faixa, colada na caixa (Rica, 05/12) —
          nunca overlay nem modal. */}
      <BarraCompact estado={estadoCompact} onDispensar={cancelarCompact} />
      <CaixaDoComposer
        agentSlug={agentSlug}
        pesquisaAtiva={pesquisaAtiva}
        lateral={lateral.aberta}
        formaDaCaixa={formaDaCaixa}
        umaLinha={umaLinha}
        aparencia={aparencia}
        anexo={anexo}
        miniaturaRecolhida={miniaturaRecolhida}
        textareaRef={textareaRef}
        quadroAnexoRef={quadroAnexoRef}
        botaoAnexoRef={botaoAnexoRef}
        aoSubmeter={aoSubmeter}
      >
        <CampoDoComposer
          agentSlug={agentSlug} agentName={agentName} texto={texto} setTexto={setTexto}
          setOrigemDoRascunho={setOrigemDoRascunho} textareaRef={textareaRef}
          substituicaoIntegralRef={substituicaoIntegralRef} formaDaCaixa={formaDaCaixa}
          modo={modo} anexo={anexo} tecladoTouch={tecladoTouch} retidoAnexo={retidoAnexo}
          enviar={enviarDoCampo} travaCompact={travaCompact} lateral={lateral.aberta}
        />
        <BaseDaCaixa
          agentSlug={agentSlug} agentName={agentName} motor={motor}
          formaDaCaixa={formaDaCaixa} modo={modo}
          gravador={gravador} faseVoz={faseVoz} vozAparencia={vozAparencia}
          niveisVoz={niveisVoz} anexo={anexo} botaoAnexoRef={botaoAnexoRef}
          travaCompact={travaCompact} temConteudo={temConteudo} despachoEmCena={despachoEmCena}
          sinalRecusa={sinalRecusa} setSinalRecusa={setSinalRecusa} pararEmCena={pararEmCena}
          parando={parando} interromper={interromper}
        />
      </CaixaDoComposer>
      <AvisosDoComposer
        anexo={anexo}
        avisoDaPorta={avisoDaPorta}
        aparencia={aparencia}
        idAnuncio={idAnuncio}
        acionar={acionar}
      />
    </div>
    </MotionConfig>
  );
}
