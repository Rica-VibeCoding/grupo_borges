/**
 * O motor — como o modelo e o esforço aparecem DENTRO do composer (estética §8).
 *
 * Por que isto existe como módulo puro: a referência do Rica mostra `5.6 Sol
 * Extra alto` embaixo, à direita, a um toque de onde se escreve. Nós já temos
 * famílias de modelo com escalas de esforço DIFERENTES, e o nome cru que o
 * back guarda (`claude-opus-5`, `gpt-5.6-sol[1m]`) não é o que se põe
 * numa linha de 390px. A tradução mora aqui, testada, e não espalhada em JSX.
 *
 * Duas regras que vieram do próprio back e que a pele não pode desobedecer:
 *
 * 1. **`session_may_diverge`** — o back diz, com todas as letras, que o valor
 *    que ele leu do arquivo pode não ser o que a sessão está usando agora. Um
 *    controle que exibe isso como fato é mentira de UI (§9). Então há dois
 *    graus de certeza, e eles são visíveis: valor lido da sessão vem em texto
 *    primário; valor que pode ter divergido vem em secundário, com a ressalva
 *    escrita no `title`/`aria-label`, não escondida.
 *
 * 2. **Escala de esforço é por família.** Oferecer no seletor um degrau que o
 *    back vai recusar com 400 é pior do que não oferecer — a lista vem do back
 *    (`effort.allowed`) e a pele só a traduz.
 *
 * Módulo neutro de propósito: sem `'use client'`. É consumido por Server
 * Component (o cabeçalho lê o fleet no servidor) e por Client Component (o
 * composer). Marcar como cliente aqui contaminaria o servidor.
 */
import { shortModelName } from '@grupo_borges/cockpit-core/cockpit-types';

export type GrauDeCerteza = 'lido' | 'pode-divergir';

export type Motor = {
  /** `Opus 5`, `5.6 Sol`, `DeepSeek V4-Flash`. Nunca o slug cru. */
  modelo: string;
  /** `alto`, `extra alto`. `null` quando o back não sabe. */
  esforco: string | null;
  certeza: GrauDeCerteza;
};

/** `state_model` às vezes chega como ALIAS CURTO — vi isto ao rodar a página
 *  real: o Daniel tinha `state_model: 'opus'`, sem versão nenhuma. Nem a
 *  tabela canônica cobre esse formato (ela só tem os slugs completos,
 *  `claude-opus-5` etc.), e sem versão não dá pra inventar uma — dizer
 *  "Opus 5" quando a sessão pode estar em 4.8 é mentira de UI. Por isso o
 *  alias cru vira só a FAMÍLIA, sem número. */
const ALIAS_CURTO: Record<string, string> = {
  opus: 'Opus',
  sonnet: 'Sonnet',
  haiku: 'Haiku',
  fable: 'Fable',
};

/** `gpt-5.6-sol[1m]` -> `5.6 Sol`; `gpt-5.6-luna-fast[1m]` -> `5.6 Luna rápido`; `gpt-6-astra[1m]` -> `6 Astra`.
 *
 *  Derivado, não tabelado, e de propósito: o catálogo que o back oferece é lido
 *  do binário do proxy e anda com o provedor. Uma tabela aqui nasceria velha na
 *  primeira geração nova — o mesmo envelhecimento calado que tirou a allowlist
 *  de modelos do código em 10/08. O sufixo `[1m]` não é nome: é a declaração de
 *  janela que viaja junto do id até o `ANTHROPIC_MODEL` do boot. */
const GPT_RE = /^gpt-(\d+(?:\.\d+)?)-([a-z]+)(-fast)?(?:\[1m\])?$/;

function rotulaGpt(modelo: string): string | null {
  const achado = GPT_RE.exec(modelo);
  if (!achado) return null;
  const [, versao, nome, rapido] = achado;
  return `${versao} ${nome!.charAt(0).toUpperCase()}${nome!.slice(1)}${rapido ? ' rápido' : ''}`;
}

/** `deepseek-v4-flash[1m]` -> `DeepSeek V4-Flash`. Derivada, e não tabelada,
 *  pelo mesmo motivo do GPT acima: a família tem um modelo hoje e o provedor
 *  publica outros. O `[1m]` é declaração de janela, não parte do nome. */
const DEEPSEEK_RE = /^deepseek-v(\d+(?:\.\d+)?)-([a-z]+)(?:\[1m\])?$/;

function rotulaDeepSeek(modelo: string): string | null {
  const achado = DEEPSEEK_RE.exec(modelo);
  if (!achado) return null;
  const [, versao, nome] = achado;
  return `DeepSeek V${versao}-${nome!.charAt(0).toUpperCase()}${nome!.slice(1)}`;
}

export function rotulaModelo(modelo: string | null | undefined, labels?: Record<string, string>): string {
  if (!modelo) return 'sem modelo';
  if (labels?.[modelo]) return labels[modelo];

  const gpt = rotulaGpt(modelo);
  if (gpt) return gpt;

  const deepseek = rotulaDeepSeek(modelo);
  if (deepseek) return deepseek;

  const alias = ALIAS_CURTO[modelo];
  if (alias) return alias;

  // Vem da MESMA tabela que a tropa/statusline já usa (`shortModelName`,
  // `cockpit-core/cockpit-types.ts`). Eu tinha desenhado uma tabela própria
  // aqui e ela divergiu da canônica sem eu perceber, mostrando um nome nesta
  // peça e outro em todo o resto do cockpit. Reusar a fonte única é a mesma
  // lição da `estado.ts`: duas cópias da mesma tradução divergem em silêncio.
  return shortModelName(modelo);
}

const ESFORCO: Record<string, string> = {
  low: 'baixo',
  medium: 'médio',
  high: 'alto',
  xhigh: 'extra alto',
  max: 'máximo',
  // Fora da escala crescente: `auto` não é um degrau, é o Claude Code
  // escolhendo o nível conforme a tarefa. Quem decide se ele entra no menu é
  // o back (`effort.allowed`) — aqui mora só a tradução, não a oferta.
  auto: 'automático',
};

export function rotulaEsforco(esforco: string | null | undefined): string | null {
  if (!esforco) return null;
  return ESFORCO[esforco] ?? esforco;
}

export function leMotor(entrada: {
  modeloSessao?: string | null;
  modeloPadrao?: string | null;
  esforco?: string | null;
  podeDivergir?: boolean;
}): Motor {
  // `state_model` é o que a sessão respondeu; `model_default` é o que está
  // escrito na config. Preferir o primeiro não é otimização: é a diferença
  // entre mostrar o motor que está rodando e o que deveria estar.
  const daSessao = entrada.modeloSessao ?? null;
  const modelo = daSessao ?? entrada.modeloPadrao ?? null;

  return {
    modelo: rotulaModelo(modelo),
    esforco: rotulaEsforco(entrada.esforco),
    // Sem valor de sessão, o que sobrou foi a config — e config é justamente o
    // caso em que o back avisa que a sessão pode ter divergido.
    certeza: entrada.podeDivergir === false && daSessao ? 'lido' : 'pode-divergir',
  };
}

/** O texto do controle. Ponto médio separa os dois porque eles são a mesma
 *  decisão em dois eixos — vírgula sugeriria lista, barra sugeriria alternativa. */
export function textoDoMotor(motor: Motor): string {
  return motor.esforco ? `${motor.modelo} · ${motor.esforco}` : motor.modelo;
}

/** O que o leitor de tela e o toque-e-segura dizem. Aqui a ressalva do back
 *  aparece por extenso: o resumo visual não tem espaço para ela, mas ela não
 *  pode sumir — é a diferença entre um controle honesto e um enfeite. */
export function descreveMotor(motor: Motor): string {
  const base = motor.esforco
    ? `Motor: ${motor.modelo}, esforço ${motor.esforco}`
    : `Motor: ${motor.modelo}`;
  return motor.certeza === 'pode-divergir'
    ? `${base}. Lido da configuração — a sessão em execução pode estar em outro valor.`
    : base;
}

/** O motor do chip enquanto o `/painel` não responde. O da página pode ter
 *  minutos (ela chega pré-carregada): a frota viva vence no modelo, e o esforço
 *  da página só aparece se o modelo bate e não houve troca nesta aba. */
export function motorAntesDoPainel(
  daPagina: Motor,
  daFrota: { state_model: string | null; model_default: string } | undefined,
  houveTroca: boolean,
): Motor {
  if (!daFrota) return daPagina;
  const vivo = leMotor({ modeloSessao: daFrota.state_model, modeloPadrao: daFrota.model_default, esforco: null });
  if (vivo.modelo !== daPagina.modelo) return vivo;
  return houveTroca ? { ...daPagina, esforco: null } : daPagina;
}
