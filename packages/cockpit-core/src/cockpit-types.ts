// V2.4 — 4 estados reduzidos. Backend retorna esses valores no /api/fleet
// e armazena no agent_state.lifecycle_status. Detail rico continua livre.
export type AgentStatus = 'ocioso' | 'trabalhando' | 'aguardando' | 'offline';

export type AgentActivityState = AgentStatus;

export type AgentActivityOverride = {
  state: AgentActivityState;
  visible_until_ms: number;
  detail: string | null;
};

export type AgentLifecycleStatus = AgentStatus;

export type SparklineBucket = {
  bucket: string;
  count: number;
  /** DS-58: SUM(input+output tokens) da hora. Sparkline plota tokens pra altura,
   *  count fica pro tooltip (msgs trocadas). Backend gap-fill com 0 garante valor. */
  tokens: number;
};

export type AgentCli = 'claude_code';

export type AgentModel =
  | 'claude-fable-5'
  | 'claude-opus-5'
  | 'claude-opus-4-8'
  | 'claude-opus-4-7'
  | 'claude-sonnet-5'
  | 'claude-sonnet-4-6'
  | 'claude-haiku-4-5';

export type CheckpointEmCurso = {
  fase: 'guardando' | 'esperando' | 'feito' | 'falhou';
  /** A fase crua do mod: `guardando` junta várias, e o balão conta cada uma. */
  etapa?: string;
  motivo: string | null;
  mudou: number;
};

export type Agent = {
  slug: string;
  name: string;
  role: string;
  emoji: string | null;
  tmux_session: string;
  workspace_path: string;
  cli_default: string;
  model_default: string;
  model_family?: string | null; // família de modelos do agente (null = Anthropic).
  capabilities: string[];
  created_at: number;
  updated_at: number;
  state_cli: string | null;
  state_model: string | null;
  current_task_id: string | null;
  current_task_last_heartbeat: number | null;
  last_seen: number | null;
  pane_excerpt: string | null;
  executor_kind: string | null;
  status_line: string | null;
  active_task_label: string | null;
  context_pct: number | null;
  /** O mesmo contexto em tokens, já normalizado no back. */
  context_tokens: number | null;
  /** Quantas vezes o Checkpoint já rodou nesta conversa. */
  checkpoints?: number;
  /** O Checkpoint em curso; `mudou` identifica a virada de estado. */
  checkpoint?: CheckpointEmCurso | null;
  /** Quando o `context_pct` foi medido, e se a medida já não vale como atual. */
  context_updated_at: number | null;
  context_stale: boolean;
  session_started_at: number | null;
  last_assistant_message: string | null;
  token_usage_json: string | null;
  /** Esforço gravado na config do agente. O Claude não tem equivalente aqui:
   *  o nível dele mora no `cc_status` e só chega pelo `/painel`. */
  codex_reasoning_effort: string | null;
  lifecycle_status: AgentLifecycleStatus | null;
  lifecycle_detail: string | null;
  lifecycle_event: string | null;
  lifecycle_updated_at: number | null;
  pane_session_started_at: number | null;
  /** Posição na sidebar, arrastada pelo Rica. `null` = nunca foi arrastado, e
   *  aí quem decide a posição é a ordem ditada em `lib/ordena-tropa.ts`. */
  ordem: number | null;
  status: AgentStatus;
  sparkline: SparklineBucket[];
  /** A pergunta "trocar mesmo?" do Claude Code aberta na tela agora (27/09).
   *  Ausente/null = tela sem a pergunta. Só o `/api/fleet` traz. */
  pergunta_motor?: PerguntaMotor | null;
};

/** O modal "Switch model?" / "Change effort level?" do CC, lido do pane.
 *  `destino` do modelo vem com nome de exibição ("Haiku 4.5"); do esforço,
 *  cru ("medium"). */
export type PerguntaMotor = {
  tipo: 'modelo' | 'esforco';
  destino: string;
  opcao_em_foco: 'sim' | 'nao' | null;
};

export type FleetKpis = {
  total: number;
  trabalhando: number;
  aguardando: number;
  ocioso: number;
  offline: number;
  tasks_active: number;
  tasks_running: number;
  tasks_blocked: number;
  tasks_done: number;
};

export type FleetHealth = {
  last_sync: number | null;
  server_now: number;
  offline_threshold_seconds: number;
  stale_threshold_seconds: number;
};

export type FleetResponse = {
  agents: Agent[];
  kpis: FleetKpis;
  health: FleetHealth;
};

export type TaskStatus = 'backlog' | 'ready' | 'running' | 'review' | 'blocked' | 'done' | 'archived';

export type ActiveTaskStatus = 'backlog' | 'ready' | 'running';

export type Task = {
  id: string;
  human_id: string;
  title: string;
  body: string | null;
  assignee: string | null;
  instance_id: string | null;
  origin_agent: string | null;
  skill_hint: string | null;
  status: TaskStatus;
  priority: number;
  created_at: number;
  started_at: number | null;
  completed_at: number | null;
  idempotency_key: string | null;
  current_run_id: number | null;
  current_run_status: string | null;
  current_run_last_heartbeat: number | null;
  current_run_started_at: number | null;
  current_run_ended_at: number | null;
  current_run_outcome: string | null;
  review_mode?: ReviewMode;
  reviewer_assignee?: string | null;
  tags?: string[] | null;
  image_urls?: string[] | null;
};

export type ReviewMode = 'human' | 'agent_advisory' | 'agent_autonomous';

export const REVIEW_MODE_OPTIONS: Array<{ value: ReviewMode; label: string; desc: string }> = [
  { value: 'human',            label: 'HUMANA',     desc: 'default — Rica revisa manualmente' },
  { value: 'agent_advisory',   label: 'ADVISORY',   desc: 'agente dá parecer, Rica confirma' },
  { value: 'agent_autonomous', label: 'AUTONOMOUS', desc: 'agente decide e segue (exige Success Criteria + evidence_refs)' },
];

export type ReviewAction = 'accept' | 'reject' | 'requeue';

export type ReviewActionPayload = {
  action: ReviewAction;
  note?: string | null;
  criteria_results?: Record<string, unknown> | null;
  evidence_refs?: string[] | null;
  content_hash?: string | null;
};

export type ReviewActionResponse = {
  event_id: number;
  new_status: TaskStatus;
  content_hash: string | null;
};

export type ReviewEvent = {
  id: number;
  task_id: string;
  agent_slug: string | null;
  instance_id: string | null;
  kind: 'review.accepted' | 'review.rejected' | 'review.requeued';
  payload: Record<string, unknown> | null;
  created_at: number;
  human_id: string | null;
  title: string | null;
  status: TaskStatus | null;
  assignee: string | null;
  reviewer_assignee: string | null;
  review_mode: ReviewMode | null;
  tags: string[] | null;
};

export type ReviewEventsResponse = {
  events: ReviewEvent[];
  next_since_id: number | null;
};

export type KanbanColumnId = 'queue' | 'running' | 'blocked' | 'review' | 'done';

export type KanbanColumn = {
  id: KanbanColumnId;
  name: string;
  tasks: Task[];
};

export type TaskEvent = {
  id: number;
  task_id: string | null;
  agent_slug: string | null;
  instance_id: string | null;
  kind: string;
  payload: Record<string, unknown> | null;
  created_at: number;
};

export type TaskHandoffResponse = {
  parent_id: string;
  child_id: string;
  tmux_delivered: boolean;
};

// ----- Agent modal (Fase 3): skills / docs / tables ------------------------

export type AgentSkill = {
  name: string;
  description: string;
  path: string;
  is_symlink: boolean;
  shared_from: string | null;
  size_bytes: number;
  updated_at: number;
};

export type AgentSkillsResponse = {
  slug: string;
  skills: AgentSkill[];
  count: number;
};

export type AgentDocMeta = {
  filename: string;
  title: string | null;
  size_bytes: number;
  updated_at: number;
};

export type AgentDocsResponse = {
  slug: string;
  docs: AgentDocMeta[];
  count: number;
};

export type AgentDocResolved = {
  slug: string;
  filename: string;
  content_md: string;
  truncated: boolean;
};

export type AgentTable = {
  name: string;
  db: string;
  description?: string;
};

export type AgentTablesResponse = {
  slug: string;
  tables: AgentTable[];
  count: number;
};

export type PainelTokens = {
  input: number;
  output: number;
  cache_creation: number;
  cache_read: number;
  total: number;
};

export type PainelContexto = {
  model: string | null;
  model_family: string | null;
  context_window: number | null;
  tokens: PainelTokens;
  pct: number | null;
  source: string;
  updated_at: number | null;
  available: boolean;
  stale: boolean;
  /** Nome dado com `/rename`. Ausente até alguém nomear a sessão. */
  session_name?: string | null;
  /** `null` = a statusline daquele agente ainda não reporta o campo — não é `false`. */
  exceeds_200k?: boolean | null;
};

export type PainelEffort = {
  value: string | null;
  allowed: string[];
  source: string;
  session_may_diverge: boolean;
  // O que o painel pediu, preenchido só quando `value` veio de fonte viva e só
  // nos motores cujo back separa pedido de efetivo (a Tara — no Claude o campo
  // é sempre null). A UI compara os dois: iguais não dizem nada,
  // diferentes significam que a troca não pegou, e `requested=null` com fonte
  // viva significa que ninguém escolheu — é o default do motor.
  requested?: string | null;
};

export type PainelPermissionMode = 'ask' | 'bypassPermissions' | 'plan' | 'acceptEdits';

export type PainelPermission = {
  mode: PainelPermissionMode;
  source: string;
  session_may_diverge: boolean;
};

export type PainelQuotaWindow = {
  resets_at?: number | null;
  remaining_seconds?: number | null;
  used_percentage?: number | null;
};

export type PainelConta = {
  email?: string | null;
  display_name?: string | null;
};

export type PainelQuotas = {
  status: 'available' | 'missing' | 'stale' | 'unknown';
  source?: string | null;
  session_id?: string | null;
  updated_at?: number | null;
  stale_after_seconds: number;
  five_hour?: PainelQuotaWindow | null;
  seven_day?: PainelQuotaWindow | null;
  /** Terceira janela, só de plano com teto mensal (OpenCode Go). Ausente =
   *  a família não tem essa janela, e o painel não desenha a linha. */
  monthly?: PainelQuotaWindow | null;
  /** Quem paga esta cota. Só no Claude — o OpenCode tem login próprio. */
  conta?: PainelConta | null;
};

export type PainelSubagentEntry = {
  id: string | null;
  name: string | null;
  state: string | null;
  sessionId: string | null;
  cwd: string | null;
  model: string | null;
  context_pct: number | null;
  context_tokens: number | null;
  context_window_size: number | null;
  started_at: number | null;
  sender?: string | null;
};

export type PainelSubagents = {
  count: number;
  active_count: number;
  items: PainelSubagentEntry[];
};

// O que o driver do tmux sabe sobre a ÚLTIMA tentativa de entrega — não sobre a
// mensagem que você está mandando agora. `bloqueado` é a única leitura que
// autoriza afirmar "não entrou": nos outros dois o canal não prova nada, e a UI
// tem que continuar honesta sobre a dúvida.
//
// `mensagem` e `acao_recomendada` já chegam em prosa de operação em pt-BR, do
// `_DELIVERY_FAILURE_MESSAGES` do driver. O front NÃO traduz motivo em texto:
// quem nomeia a falha é quem a observou.
export type PainelCanalEntrega = {
  estado: 'entregando' | 'bloqueado' | 'sem_dados';
  entregando: boolean | null;
  outcome?: 'delivered' | 'refused' | 'uncertain' | null;
  safe_to_resend?: boolean;
  motivo?: string | null;
  mensagem: string;
  recusas_consecutivas: number;
  bloqueado_desde?: number | null;
  bloqueado_ha_segundos: number;
  ultima_tentativa_em?: number | null;
  acao_recomendada: string;
};

export type PainelModel = {
  labels?: Record<string, string>;
  context_length?: number | null;
  value: string | null;
  allowed: string[];
  source: string;
  session_may_diverge: boolean;
  runtime_switch: boolean;
};

/**
 * Se o agente está de pé — as DUAS metades, porque elas divergem e o
 * `AgentStatus` (`offline` pra tudo) não as separa.
 *
 * - `sessao=false` — DESLIGADO. Não há o que destravar nem o que retomar.
 * - `sessao=true, processo=false` — CASCA MORTA: sessão tmux viva com o pane em
 *   bash cru (o core dump que matou lucas, barsi e felipe em 09/08). Medido em
 *   10/08: o destrava responde `pane_incompativel` e o relançar devolve
 *   `attempted:false` — o Rica clicava e não acontecia nada, sem erro na tela.
 * - `sessao=true, processo=true` — VIVO.
 *
 * Os dois primeiros mostram Ligar; só o terceiro mostra as ações do agente vivo.
 */
export type PainelVida = {
  sessao: boolean;
  processo: boolean;
};

/** As quatro famílias de motor da matriz cheia (troca de motor, Fase 2).
 *  O `agents.yaml` representa o padrão Anthropic como AUSÊNCIA de campo; o
 *  contrato do painel e do `motor_familia` usa a palavra `anthropic` no lugar
 *  desse vazio. Não existe quinto valor — nenhuma preferência mora no código,
 *  quem escolhe é o operador na hora. */
export type MotorFamilia = 'anthropic' | 'opencode' | 'codex-proxy';

/** A família de motor do agente, como o painel a enxerga (Fase 2).
 *  `familia` é a efetiva (o `agent_state.motor_familia` escolhido, senão o
 *  `agents.model_family` do yaml). `override` é só a escolha persistida:
 *  `null` = ninguém escolheu, o agente herda o yaml. Quando `override` difere
 *  do que a sessão roda hoje, a troca só entra no próximo boot — `source`
 *  conta de onde veio o valor. */
export type PainelMotor = {
  familia: MotorFamilia;
  override: MotorFamilia | null;
  source: string;
  session_may_diverge?: boolean;
  ultimo_por_familia?: Partial<Record<MotorFamilia, string>>;
};

/** Um modelo que o cockpit oferece numa família (`services/motor_catalog.py`).
 *  `esforcos_aplicaveis` é o que a troca aceita de fato — o proxy do Codex
 *  ainda não leva todos os degraus que o modelo conhece. */
export type ModeloDoCatalogo = {
  modelo: string;
  nome: string;
  modelo_resolvido: string;
  esforcos: string[];
  esforcos_aplicaveis: string[];
  recomendado: boolean;
};

export type NomeDoPassoDaTroca = 'conferida' | 'turno_livre' | 'gravada' | 'desligado' | 'subindo' | 'confirmada';
export type EstadoDoPassoDaTroca = 'pendente' | 'andando' | 'ok' | 'falhou';

/** Um passo da troca de motor. `timestamp` (ms) é a última vez que ele mudou;
 *  `detalhe` já vem em pt-BR do servidor. */
export type PassoDaTroca = {
  nome: NomeDoPassoDaTroca;
  estado: EstadoDoPassoDaTroca;
  detalhe: string;
  timestamp: number;
};

export type EscolhaDeMotor = { familia: MotorFamilia; modelo: string; esforco: string };

/** A troca de motor conduzida pelo servidor (`/troca-de-motor`). A aba que
 *  recarrega lê a mesma, por `GET …/troca-de-motor/atual`. */
export type TrocaDeMotor = {
  id: string;
  slug: string;
  escolha: EscolhaDeMotor & { force: boolean };
  estado: 'andando' | 'ok' | 'falhou';
  tipo?: 'quente' | 'boot' | null;
  passos: PassoDaTroca[];
  modelo_confirmado: string | null;
  criada_em: number;
  encerrada_em: number | null;
};

export type AgentPainelResponse = {
  slug: string;
  generated_at: number;
  vida: PainelVida;
  contexto: PainelContexto;
  /** Presente quando o back é novo (Fase 2). Ausente = API antiga, e o controle
   *  de motor some em vez de nascer fingido. */
  motor?: PainelMotor;
  /** O que cada família oferece. Ausente = API antiga, sem troca de motor. */
  catalogo?: Partial<Record<MotorFamilia, ModeloDoCatalogo[]>>;
  model?: PainelModel | null;
  effort: PainelEffort;
  permission: PainelPermission;
  quotas: PainelQuotas;
  subagents: PainelSubagents;
  canal_entrega: PainelCanalEntrega;
  // false = o `POST /relaunch` recusa este agente; o botão Relançar não entra.
  // Ausente vale como `true`: é o que o painel fazia antes do campo existir.
  relaunch_suportado?: boolean | null;
};

export type SubagentEntry = {
  parent_uuid: string;
  agent_slug: string;
  task_id: string | null;
  visibility: boolean;
  status: string;
  session_name: string;
  started_at: number;
  spawned_by_tool: boolean;
};

export function deriveInitials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '??';
  if (parts.length === 1) return parts[0]!.slice(0, 2).toUpperCase();
  return (parts[0]![0]! + parts[parts.length - 1]![0]!).toUpperCase();
}

export function formatLastSeen(lastSeen: number | null, serverNow: number): string {
  if (lastSeen === null) return '—';
  const deltaSec = Math.max(0, serverNow - lastSeen);
  if (deltaSec < 60) return `há ${deltaSec}s`;
  const m = Math.floor(deltaSec / 60);
  if (m < 60) return `há ${m}min`;
  const h = Math.floor(m / 60);
  const rem = m % 60;
  return rem === 0 ? `há ${h}h` : `há ${h}h${String(rem).padStart(2, '0')}`;
}

export function formatDuration(seconds: number, withSeconds = true): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (!withSeconds) {
    return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
  }
  const s = seconds % 60;
  return `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}`;
}

export function shortModelName(model: string): string {
  const map: Record<string, string> = {
    'claude-fable-5':     'Fable 5',
    'claude-opus-5':      'Opus 5',
    'claude-opus-4-8':    'Opus 4.8',
    'claude-opus-4-7':    'Opus 4.7',
    'claude-opus-4-5':    'Opus 4.5',
    'claude-sonnet-5':    'Sonnet 5',
    'claude-sonnet-4-6':  'Sonnet 4.6',
    'claude-haiku-4-5':   'Haiku 4.5',
  };
  return map[model] ?? model;
}

export function parseContextPct(excerpt: string | null): number | null {
  if (!excerpt) return null;
  // A statusline do CC mostra o contexto como "[██░░░░░░░░] 21%" no fim do pane.
  // Banners promocionais do CC (ex.: "weekly rate limits 50% higher") também têm
  // "%", então NÃO pegar o primeiro match: ancorar na barra "]" e pegar o ÚLTIMO
  // (statusline vive no fim do pane, igual parseModelFromPane). Sem barra = sem
  // contexto confiável → null (não exibe o banner como se fosse contexto).
  const re = /]\s*(\d+)\s*%/g;
  let last: RegExpExecArray | null = null;
  for (let m = re.exec(excerpt); m !== null; m = re.exec(excerpt)) {
    last = m;
  }
  return last ? parseInt(last[1]!, 10) : null;
}

/** O pane era a fonte de primeira até 10/08, e escondia um defeito: o texto do
 *  terminal não diz de QUAL sessão ele é. Depois de um `/clear` a statusline
 *  desenhada continua sendo a da conversa apagada até o CC redesenhar, e o card
 *  publicava aquele percentual como se fosse de agora — o Rica viu 16% no
 *  Canário com o contexto já zerado. O número da API vem amarrado ao
 *  `sessionId` que está no ar e carimbado com a hora da medida, então é ele que
 *  manda; o pane fica de reserva pra quem a API ainda não sabe responder. */
export function resolveContextPct(
  agent: Pick<Agent, 'pane_excerpt' | 'context_pct'>,
): number | null {
  return agent.context_pct ?? parseContextPct(agent.pane_excerpt);
}

export function parseModelFromPane(excerpt: string | null): string | null {
  if (!excerpt) return null;
  // CC statusline aparece em dois formatos:
  //   "Sonnet 4.6 - 40:26:47 - [███░] 32%"
  //   "Sonnet 4.6 (200k context) - [███░] 81%"
  //   "claude-opus-5 - 02:50:23 - [███░] 61%"
  // Fable não tem decimal na versão ("Fable 5") — \d+(?:\.\d+)?
  //
  // A busca é na LINHA da statusline (a última com a barra de contexto), não no
  // pane inteiro: quem não é família Claude não casa aqui, e aí qualquer modelo
  // citado na tela virava o rótulo. Foi o "Sonnet 5" que o Rica viu no card da
  // Tara em 07/09, com ela em `gpt-5.6-terra[1m]` — a frase veio da ajuda do
  // `/effort`, que lista onde o nível existe. Sem statusline reconhecível o
  // certo é devolver null e deixar o card cair no `state_model`.
  const statusline = excerpt
    .split('\n')
    .filter((linha) => /]\s*\d+\s*%/.test(linha))
    .at(-1);
  if (statusline === undefined) return null;
  const re =
    /\b(?:(Fable|Opus|Sonnet|Haiku)\s+(\d+(?:\.\d+)?)|claude-(fable|opus|sonnet|haiku)-(\d+(?:-\d+)*))\b/g;
  let last: RegExpExecArray | null = null;
  for (let m = re.exec(statusline); m !== null; m = re.exec(statusline)) {
    last = m;
  }
  if (!last) return null;
  if (last[1] && last[2]) return `${last[1]} ${last[2]}`;
  const family = last[3]!;
  return `${family[0]!.toUpperCase()}${family.slice(1)} ${last[4]!.replaceAll('-', '.')}`;
}
