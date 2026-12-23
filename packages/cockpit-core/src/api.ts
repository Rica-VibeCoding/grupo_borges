import type {
  ItemDaFilaDoServidor,
  RespostaDaFilaDoServidor,
} from './fila-types.ts';
import type {
  ActiveTaskStatus,
  Agent,
  AgentDocResolved,
  AgentDocsResponse,
  AgentPainelResponse,
  EscolhaDeMotor,
  PerguntaMotor,
  AgentSkillsResponse,
  AgentTablesResponse,
  FleetResponse,
  ReviewAction,
  ReviewActionPayload,
  ReviewActionResponse,
  ReviewEventsResponse,
  ReviewMode,
  SubagentEntry,
  Task,
  TaskHandoffResponse,
  TaskEvent,
  TaskStatus,
  TrocaDeMotor,
} from './cockpit-types';
import { safeUUID } from './ids.ts';

// 8002, não 8000: a 8000 desta VPS é do Coolify. Porquê completo no
// `apps/cockpit/next.config.ts`.
const SERVER_API_BASE = process.env.API_BACKEND_URL ?? 'http://127.0.0.1:8002';

export type TaskPatchStatus = Exclude<TaskStatus, 'archived'>;

export type TaskCreatePayload = {
  title: string;
  assignee: string;
  body?: string | null;
  status?: TaskPatchStatus;
  priority?: number;
  idempotency_key?: string | null;
  review_mode?: ReviewMode;
  reviewer_assignee?: string | null;
  tags?: string[] | null;
};

export type TaskDispatchResponse = {
  task: Task;
  run_id: number;
  event_id: number;
  tmux_delivered: boolean;
};

async function errorDetail(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') return body.detail;
  } catch {
    // Keep the original fallback when the backend did not return JSON.
  }
  return fallback;
}

export async function fetchFleet(): Promise<FleetResponse> {
  const res = await fetch(`${SERVER_API_BASE}/api/fleet`, { cache: 'no-store' });
  if (!res.ok) throw new Error(`fetchFleet failed: ${res.status}`);
  return res.json();
}

export async function fetchAgent(slug: string): Promise<Agent | null> {
  const res = await fetch(`${SERVER_API_BASE}/api/agents/${encodeURIComponent(slug)}`, {
    cache: 'no-store',
  });
  // 404 = agente inexistente, caso normal de URL velha: vira notFound() na rota.
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`fetchAgent failed: ${res.status}`);
  const agent = (await res.json()) as Omit<Agent, 'status' | 'sparkline'>;
  // O endpoint não deriva `status` nem `sparkline` (só o fleet.py os calcula).
  // Defaults neutros são seguros aqui: nada na rota do agente lê esses dois
  // campos do retrato do servidor — o `StatuslineAoVivo` troca pelo agente vivo
  // da frota (`usaFrota()`) no primeiro tick do cliente.
  return { ...agent, status: 'offline', sparkline: [] };
}

export async function fetchTasks(): Promise<Task[]> {
  const res = await fetch(`${SERVER_API_BASE}/api/tasks`, { cache: 'no-store' });
  if (!res.ok) throw new Error(`fetchTasks failed: ${res.status}`);
  return res.json();
}

export async function fetchTask(taskId: string, signal?: AbortSignal): Promise<Task> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchTask failed: ${res.status}`);
  return res.json();
}

export async function patchTaskStatus(taskId: string, status: TaskPatchStatus): Promise<Task> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ status }),
  });
  if (!res.ok) throw new Error(`patchTaskStatus failed: ${res.status}`);
  return res.json();
}

export type TaskPatchPayload = {
  title?: string;
  body?: string | null;
  assignee?: string;
  status?: TaskPatchStatus;
  priority?: number;
  review_mode?: ReviewMode;
  reviewer_assignee?: string | null;
  tags?: string[] | null;
  instance_id?: string | null;
  skill_hint?: string | null;
};

export async function patchTask(taskId: string, fields: TaskPatchPayload): Promise<Task> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(fields),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `patchTask failed: ${res.status}`));
  return res.json();
}

export async function createTask(payload: TaskCreatePayload): Promise<Task> {
  const res = await fetch('/api/tasks', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`createTask failed: ${res.status}`);
  return res.json();
}

export async function dispatchTask(taskId: string, note?: string | null): Promise<TaskDispatchResponse> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/dispatch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note: note?.trim() || null }),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `dispatchTask failed: ${res.status}`));
  return res.json();
}

export async function fetchEvents(limit = 50): Promise<TaskEvent[]> {
  const res = await fetch(`${SERVER_API_BASE}/api/events?limit=${limit}`, { cache: 'no-store' });
  if (!res.ok) throw new Error(`fetchEvents failed: ${res.status}`);
  return res.json();
}

// Client-side (modal): usa rewrite do next.config.ts pra /api/* → backend.
/**
 * A FILA DO SERVIDOR — rota própria por sessão, não campo do snapshot da frota.
 *
 * O snapshot é lido pela frota inteira a cada poll; pendurar nele uma lista que
 * só interessa a quem está com a sessão aberta engorda o payload de todo mundo
 * para servir um. A fila muda por gesto de UMA pessoa numa sessão, e é lida
 * exatamente ali.
 *
 * Contrato completo (incluindo o lado que ainda não existe) em
 * `fixtures/cockpit-v2/fila/CONTRATO.md`.
 */
export async function fetchFilaDaSessao(
  slug: string,
  signal?: AbortSignal,
): Promise<RespostaDaFilaDoServidor> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/fila`, {
    cache: 'no-store',
    signal,
  });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchFilaDaSessao failed: ${res.status}`));
  return res.json();
}

/**
 * Tira um item da fila. Não existe descarte: quem chama devolve o texto ao
 * campo, como `BlocoDaFila` já faz na fila local — cancelar e editar são o
 * mesmo gesto, e o que sai da fila volta para as mãos dele.
 *
 * 409 quando o item já saiu de `pendente`: entre o desenho da tela e o toque, o
 * servidor pode ter começado a drenar. Cancelar o que já está a caminho seria
 * prometer o que não dá para cumprir.
 */
export async function deleteItemDaFila(
  slug: string,
  itemId: string,
): Promise<{ cancelada: boolean; item: ItemDaFilaDoServidor }> {
  const url = `/api/agents/${encodeURIComponent(slug)}/fila/${encodeURIComponent(itemId)}`;
  const res = await fetch(url, { method: 'DELETE' });
  if (!res.ok) throw new Error(await errorDetail(res, `deleteItemDaFila failed: ${res.status}`));
  return res.json();
}

export async function fetchAgentSkills(slug: string, signal?: AbortSignal): Promise<AgentSkillsResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/skills`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchAgentSkills failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentDocs(slug: string, signal?: AbortSignal): Promise<AgentDocsResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/docs`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchAgentDocs failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentDoc(slug: string, filename: string, signal?: AbortSignal): Promise<AgentDocResolved> {
  const url = `/api/agents/${encodeURIComponent(slug)}/docs?filename=${encodeURIComponent(filename)}`;
  const res = await fetch(url, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchAgentDoc failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentTables(slug: string, signal?: AbortSignal): Promise<AgentTablesResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/tables`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchAgentTables failed: ${res.status}`);
  return res.json();
}

export async function fetchAgentPainel(slug: string, signal?: AbortSignal): Promise<AgentPainelResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/painel`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchAgentPainel failed: ${res.status}`));
  return res.json();
}

/** `em_andamento` e `na_fila` vêm do pane do agente; `null` = o servidor não conseguiu ler. */
export async function fetchAgentCompact(
  slug: string,
  signal?: AbortSignal,
): Promise<{ em_andamento: boolean | null; na_fila?: boolean | null }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/compact`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchAgentCompact failed: ${res.status}`));
  return res.json();
}

/** Eventos por minuto, do mais velho pro mais novo. Instantes em unix (s). */
export type AgentPulsoResponse = {
  agora: number;
  ultimo_evento: number | null;
  baldes: number[];
};

export async function fetchAgentPulso(slug: string, signal?: AbortSignal): Promise<AgentPulsoResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/pulso`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchAgentPulso failed: ${res.status}`));
  return res.json();
}

export type AgentEffortChangeResponse = {
  slug: string;
  effort: string;
  source: string;
  session_may_diverge: boolean;
  written: boolean;
  // Presentes só no caminho Claude Code (runtime via /effort na sessão tmux,
  // igual a AgentModelChangeResponse); null/ausentes no caminho persist-only
  // diferido — espelha AgentPainelEffortPatchResponse do back.
  tmux_delivered?: boolean | null;
  confirmed?: boolean | null;
  runtime_switch?: boolean | null;
} & CamposDaPerguntaMotor;

export async function patchAgentEffort(
  slug: string,
  effort: string,
  options?: { force?: boolean },
): Promise<AgentEffortChangeResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/effort`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ effort, force: options?.force ?? false }),
  });
  if (!res.ok) throw await erroDaTrocaDeMotor(res, `patchAgentEffort failed: ${res.status}`);
  return res.json();
}

/** O desfecho da troca que o back conta junto com o 200 (27/09). */
export type CamposDaPerguntaMotor = {
  /** O valor pedido já era o da sessão: nada foi mandado — sucesso silencioso. */
  ja_estava?: boolean | null;
  /** O cockpit respondeu "sim" sozinho ao "trocar mesmo?" do CC. */
  pergunta_respondida?: boolean | null;
  /** A pergunta ficou aberta na tela — a barra do chat responde. */
  pergunta_aberta?: PerguntaMotor | null;
};

export type ConfirmacaoMotorResponse = {
  pergunta: PerguntaMotor;
  resposta: 'sim' | 'nao';
  respondida: boolean;
  confirmed: boolean;
};

/** A barra "Trocar para X? Sim / Não" do chat. Vai junto a pergunta que a
 *  barra MOSTRA (`tipo` + `destino`): o back só aperta a tecla se a tela ainda
 *  tiver essa mesma. 409 `sem_pergunta_motor` = ela já saiu da tela;
 *  409 `pergunta_mudou` = há outra no lugar, e ela volta em `pergunta`. */
export async function postAgentConfirmacaoMotor(
  slug: string,
  resposta: 'sim' | 'nao',
  pergunta: Pick<PerguntaMotor, 'tipo' | 'destino'>,
): Promise<ConfirmacaoMotorResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/confirmacao-motor`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ resposta, tipo: pergunta.tipo, destino: pergunta.destino }),
  });
  if (!res.ok) throw await erroDaTrocaDeMotor(res, `postAgentConfirmacaoMotor failed: ${res.status}`);
  return res.json();
}

/** A tropa inteira na ordem nova — posição é o índice. Ver o porquê de mandar
 *  a lista completa em `routers/fleet.py`, `patch_ordem_da_tropa`. */
export async function patchOrdemDaTropa(
  slugs: string[],
): Promise<{ slugs: string[]; source: string; written: boolean }> {
  const res = await fetch('/api/fleet/ordem', {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ slugs }),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `patchOrdemDaTropa failed: ${res.status}`));
  return res.json();
}

/** Pede a troca de motor; quem conduz é o servidor (202 com a operação).
 *  Erros chegam como `AgentInputError` com o código em `detail`:
 *  409 `agent_busy_confirm_required` (turno em voo — reenviar com `force`),
 *  409 `troca_de_motor_em_curso`, 422 com o motivo em pt-BR. */
export async function postTrocaDeMotor(
  slug: string,
  escolha: EscolhaDeMotor,
  force = false,
): Promise<TrocaDeMotor> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/troca-de-motor`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...escolha, force }),
  });
  if (!res.ok) {
    const detail = await errorDetail(res, `postTrocaDeMotor failed: ${res.status}`);
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

/** A troca mais recente do agente (andando primeiro), ou `null`. */
export async function fetchTrocaDeMotorAtual(slug: string, signal?: AbortSignal): Promise<TrocaDeMotor | null> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/troca-de-motor/atual`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchTrocaDeMotorAtual failed: ${res.status}`));
  return res.json();
}

// ----- DS-2: chat / model endpoints --------------------------------------

export type ChatModelSlug = 'fable' | 'opus' | 'sonnet' | 'haiku';

export type AgentInputResponse = {
  tmux_delivered: boolean;
  sent_at: number;
  delivery_id?: string;
  /**
   * `true` no 202: o servidor guardou o texto na fila dele em vez de entregar
   * agora, porque o motor do outro lado não enfileira sozinho. O
   * `event_boundary_id` vem junto — é ele que deixa o eco da drenagem, minutos
   * depois, ser reconhecido pela máquina de envio.
   *
   * Ausente no 200 de sempre. Quem consome tem de olhar ESTE campo antes de
   * `tmux_delivered`, que vem `false` no caminho da fila e seria lido como
   * ausência de prova — ver `lib/usa-envio.ts`.
   */
  enfileirada?: boolean;
  /** Só com `enfileirada: true`. */
  item_da_fila?: ItemDaFilaDoServidor;
};

export type AgentModelChangeResponse = {
  tmux_delivered: boolean;
  state_persisted: boolean;
  confirmed: boolean;
  model: string;
  // DS-69 — false quando a troca só vale na próxima execução.
  runtime_switch: boolean;
} & CamposDaPerguntaMotor;

export class AgentInputError extends Error {
  readonly status: number;
  readonly detail: string | null;
  readonly deliveryOutcome: 'refused' | 'uncertain' | null;
  readonly reason: string | null;
  readonly safeToResend: boolean | null;
  readonly deliveryId: string | null;
  readonly eventBoundaryId: number | null;

  constructor(
    message: string,
    status: number,
    detail: string | null,
    delivery?: {
      outcome: 'refused' | 'uncertain';
      reason: string | null;
      safeToResend: boolean;
      deliveryId?: string;
      eventBoundaryId?: number;
    },
  ) {
    super(message);
    this.name = 'AgentInputError';
    this.status = status;
    this.detail = detail;
    this.deliveryOutcome = delivery?.outcome ?? null;
    this.reason = delivery?.reason ?? null;
    this.safeToResend = delivery?.safeToResend ?? null;
    this.deliveryId = delivery?.deliveryId ?? null;
    this.eventBoundaryId = delivery?.eventBoundaryId ?? null;
  }
}

export class ErroDaTrocaDeMotor extends AgentInputError {
  /** A pergunta que o back viu na tela — vem com `pergunta_motor_aberta` e
   *  `pergunta_mudou`. */
  readonly pergunta: PerguntaMotor | null;

  constructor(detail: string, status: number, pergunta: PerguntaMotor | null) {
    super(detail, status, detail);
    this.name = 'ErroDaTrocaDeMotor';
    this.pergunta = pergunta;
  }
}

/** 409 da troca de modelo/esforço com o código preservado: `detail` é string
 *  (`agent_busy_wait`) ou objeto (`{code: 'pergunta_motor_aberta', pergunta}`),
 *  e quem decide esperar ou apontar a barra lê o código, não a mensagem. */
async function erroDaTrocaDeMotor(res: Response, fallback: string): Promise<AgentInputError> {
  try {
    const body = await res.json();
    const detail = body?.detail;
    if (typeof detail === 'string') return new ErroDaTrocaDeMotor(detail, res.status, null);
    if (typeof detail?.code === 'string') {
      const pergunta = typeof detail.pergunta?.destino === 'string' ? (detail.pergunta as PerguntaMotor) : null;
      return new ErroDaTrocaDeMotor(detail.code, res.status, pergunta);
    }
  } catch {
    // Corpo sem JSON: fica o fallback.
  }
  return new AgentInputError(fallback, res.status, fallback);
}

async function agentInputError(res: Response): Promise<AgentInputError> {
  const fallback = `postAgentInput failed: ${res.status}`;
  try {
    const body = await res.json();
    const detail = body?.detail;
    if (typeof detail === 'string') {
      return new AgentInputError(detail, res.status, detail);
    }
    if (
      typeof detail?.code === 'string' &&
      (detail.delivery_outcome === 'refused' || detail.delivery_outcome === 'uncertain') &&
      (typeof detail.reason === 'string' || detail.reason === null) &&
      typeof detail.safe_to_resend === 'boolean'
    ) {
      return new AgentInputError(detail.code, res.status, detail.code, {
        outcome: detail.delivery_outcome,
        reason: detail.reason,
        safeToResend: detail.safe_to_resend,
        deliveryId: typeof detail.delivery_id === 'string' ? detail.delivery_id : undefined,
        eventBoundaryId: Number.isSafeInteger(detail.event_boundary_id) && detail.event_boundary_id >= 0
          ? detail.event_boundary_id : undefined,
      });
    }
  } catch {
    return new AgentInputError(fallback, res.status, fallback);
  }
  return new AgentInputError(fallback, res.status, fallback);
}

export async function postAgentInput(
  slug: string,
  text: string,
  options?: {
    fresh?: boolean;
    origin?: 'text' | 'stt' | 'voz';
    idempotencyKey?: string;
    clientRequestId?: string;
    limpar_campo?: boolean;
  },
): Promise<AgentInputResponse> {
  const idempotency_key = options?.idempotencyKey ?? safeUUID();
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/input`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      text,
      idempotency_key,
      fresh: options?.fresh ?? false,
      origin: options?.origin ?? 'text',
      limpar_campo: options?.limpar_campo,
      // Serve para dedupe de retentativa e para o painel saber qual item da
      // fila é qual. NÃO serve para casar com o feed: nenhum id atravessa o
      // tmux, e quem casa fila com feed é o servidor, por conteúdo.
      ...(options?.clientRequestId ? { client_request_id: options.clientRequestId } : {}),
    }),
  });
  if (!res.ok) {
    throw await agentInputError(res);
  }
  return res.json();
}

export async function postAgentTranscription(
  slug: string,
  audioBlob: Blob,
): Promise<{ text: string; duration_ms: number }> {
  const fd = new FormData();
  const ext = audioBlob.type.includes('mp4')
    ? 'mp4'
    : audioBlob.type.includes('ogg')
      ? 'ogg'
      : 'webm';
  fd.append('audio', audioBlob, `voice.${ext}`);
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/transcription`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(`postAgentTranscription ${res.status}: ${txt}`);
  }
  return res.json();
}

/** Cunha o bilhete curto da fala ao vivo. Quem falha aqui NÃO perde a voz: o
 *  composer cai no `postAgentTranscription` acima, que é o caminho de sempre. */
export async function postAgentLiveToken(
  slug: string,
): Promise<{ token: string; expires_at: number; model: string; rate: number }> {
  const res = await fetch(
    `/api/agents/${encodeURIComponent(slug)}/transcription/live-token`,
    { method: 'POST' },
  );
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(`postAgentLiveToken ${res.status}: ${txt}`);
  }
  return res.json();
}

export async function postAgentImage(
  slug: string,
  file: File,
  caption?: string,
): Promise<{ tmux_delivered: boolean }> {
  const fd = new FormData();
  fd.append('file', file, file.name);
  if (caption?.trim()) fd.append('caption', caption.trim());
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/image`, {
    method: 'POST',
    body: fd,
  });
  if (!res.ok) {
    const detail = await errorDetail(
      res,
      res.status === 404 || res.status === 501
        ? 'endpoint de imagem não disponível ainda (back-end pendente)'
        : `postAgentImage failed: ${res.status}`,
    );
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

export async function postAgentDestrava(
  slug: string,
): Promise<{ tmux_delivered: boolean; sent_at: number }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/destrava`, {
    method: 'POST',
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(`postAgentDestrava ${res.status}: ${txt}`);
  }
  return res.json();
}

/**
 * Para a geração em curso — o `■` do composer. Não é destrutivo: a sessão e a
 * conversa continuam de pé, e mandar de novo recomeça. Por baixo é `Escape` no
 * pane; o front não precisa saber disso.
 */
export async function postAgentInterromper(
  slug: string,
): Promise<{ motor: string; parado: boolean; pedido_limpo: boolean }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/interromper`, {
    method: 'POST',
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(`postAgentInterromper ${res.status}: ${txt}`);
  }
  return res.json();
}

export type DesligarResponse = {
  /** `false` só quando um scope resistiu ao `stop` — já desligado é sucesso. */
  tmux_delivered: boolean;
  /** `false` quando não havia sessão: o botão é idempotente. */
  attempted: boolean;
  sessao_encerrada: boolean;
  /** Os cgroups da cerca da frota que foram parados — claude, MCPs e o `bun`
   *  do plugin de uma vez. É o que `tmux kill-session` sozinho nunca alcançou. */
  scopes_parados: string[];
  scopes_resistiram: string[];
  /** `true` quando o desligar pegou um boot ainda em curso e o cancelou. */
  boot_cancelado: boolean;
  sent_at: number;
};

/**
 * Desliga o agente e tudo que ele consome. Destrutivo: `confirm` obrigatório no
 * corpo, mesma régua do relançar.
 */
export async function postAgentDesligar(slug: string): Promise<DesligarResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/desligar`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ confirm: true }),
  });
  if (!res.ok) {
    const detail = await errorDetail(res, `postAgentDesligar failed: ${res.status}`);
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

/**
 * Liga o agente pelo boot canônico da frota, com `--continue`. Sem `confirm`:
 * ligar não destrói nada, então é toque simples como o destrava.
 */
export async function postAgentLigar(
  slug: string,
): Promise<{ tmux_delivered: boolean; attempted: boolean; sent_at: number }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/ligar`, {
    method: 'POST',
  });
  if (!res.ok) {
    const detail = await errorDetail(res, `postAgentLigar failed: ${res.status}`);
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

export async function postAgentClear(
  slug: string,
): Promise<{ tmux_delivered: boolean; sent_at: number }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/clear`, {
    method: 'POST',
  });
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(`postAgentClear ${res.status}: ${txt}`);
  }
  return res.json();
}

export type QuotaRefreshResponse = {
  refreshed: boolean;
  reason: string | null;
};

/**
 * Força o CC a reconsultar `rate_limits` — `/usage` + `r`, o retry
 * documentado em code.claude.com/docs/en/costs.md — em vez de esperar o
 * próximo `/clear`. A cota não se atualiza sozinha durante a sessão (ver
 * shared_rate_limits_congela_ate_clear.md).
 *
 * `refreshed: false` com 200 é falha "normal" (canal indisponível, tela não
 * abriu) — só 409 (`agent_busy`) vira `AgentInputError`, porque só esse caso
 * tem uma causa acionável ("espera o agente ficar livre") pro chamador
 * traduzir na tela.
 */
export async function postAgentQuotaRefresh(slug: string): Promise<QuotaRefreshResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/quotas/refresh`, {
    method: 'POST',
  });
  if (!res.ok) {
    const detail = await errorDetail(res, `postAgentQuotaRefresh failed: ${res.status}`);
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

// ----- Troca de conta Claude da MÁQUINA (frota inteira) -------------------

export type ContaDaMaquina = {
  id: string;
  email: string;
  rotulo: string;
  /** Fração 0..1 da janela já gasta, ou null quando o back não tem leitura
   *  daquela conta (a inativa pode nunca ter sido consultada). */
  cota_5h: number | null;
  cota_7d: number | null;
  /** Quando cada janela volta, em epoch segundos. Ausente = back anterior. */
  reset_5h?: number | null;
  reset_7d?: number | null;
  /** A semana do Fable: só vem na conta com acesso a ele. Ausente = sem Fable ou back anterior. */
  cota_fable?: number | null;
  reset_fable?: number | null;
};

export type ContasResponse = {
  ativa: { email: string; display_name: string | null } | null;
  contas: ContaDaMaquina[];
  /** Alguma cota saiu do cache vencido e a sonda dela segue em voo no back:
   *  reler daqui a pouco traz o número novo. Ausente = back anterior. */
  revalidando?: boolean;
};

export type ContaTrocadaResponse = {
  ok: true;
  ativa: { email: string; display_name: string | null };
};

/**
 * As contas Claude da máquina e qual está ativa. A conta é UMA por máquina —
 * o `.credentials.json` é do usuário, não da sessão — então esta lista não é
 * por agente, e a cota das duas vem junto porque é com esse número que o Rica
 * escolhe pra qual trocar.
 */
export async function fetchContas(signal?: AbortSignal): Promise<ContasResponse> {
  const res = await fetch('/api/contas', { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchContas failed: ${res.status}`));
  return res.json();
}

/**
 * Troca a conta ativa da MÁQUINA inteira, não de um agente. Ação sensível:
 * a confirmação de verdade é o segundo toque na tela do seletor. O 409 traz
 * `detail` legível e ele vai inteiro pra tela, mesma régua do relançar.
 *
 * Quem já está rodando não é mexido — o Rica reinicia os agentes na mão,
 * escalonado, quando quiser. Nem o back nem o front orquestram restart.
 */
export async function postContaAtiva(contaId: string): Promise<ContaTrocadaResponse> {
  const res = await fetch('/api/contas/ativa', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ conta_id: contaId }),
  });
  if (!res.ok) {
    const detail = await errorDetail(res, `postContaAtiva failed: ${res.status}`);
    throw new AgentInputError(detail, res.status, detail);
  }
  return res.json();
}

export async function postAgentModel(
  slug: string,
  // `ChatModelSlug | (string & {})` mantém o autocompletar dos slugs conhecidos
  // sem fechar a porta: um Literal fechado aqui recusaria em compilação o
  // modelo que o back acabou de oferecer em `painel.model.allowed`.
  model: ChatModelSlug | (string & {}),
  options?: { force?: boolean },
): Promise<AgentModelChangeResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/model`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ model, force: options?.force ?? false }),
  });
  if (!res.ok) throw await erroDaTrocaDeMotor(res, `postAgentModel failed: ${res.status}`);
  return res.json();
}

// Mapeia state_model/model_default longo (claude-opus-4-7, etc) pro slug curto
// aceito pelo POST /model (whitelist fable|opus|sonnet|haiku). Fora dela, null —
// o caller decide se renderiza dropdown.
export function toShortModelSlug(model: string | null | undefined): ChatModelSlug | null {
  if (!model) return null;
  if (model.includes('fable')) return 'fable';
  if (model.includes('opus')) return 'opus';
  if (model.includes('sonnet')) return 'sonnet';
  if (model.includes('haiku')) return 'haiku';
  return null;
}

export async function listAgentTasks(
  slug: string,
  statuses: ActiveTaskStatus[] = ['running', 'ready', 'backlog'],
  signal?: AbortSignal,
): Promise<Task[]> {
  const qs = new URLSearchParams({
    assignee: slug,
    status: statuses.join(','),
  });
  const res = await fetch(`/api/tasks?${qs.toString()}`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`listAgentTasks failed: ${res.status}`);
  return res.json();
}

export async function postTaskHandoff(
  taskId: string,
  payload: { to_agent: string; note?: string | null; idempotency_key: string },
): Promise<TaskHandoffResponse> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/handoff`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`postTaskHandoff failed: ${res.status}`);
  return res.json();
}

export async function reviewTask(
  taskId: string,
  payload: ReviewActionPayload,
  reviewerSlug?: string | null,
): Promise<ReviewActionResponse>;
export async function reviewTask(
  taskId: string,
  action: ReviewAction,
  body?: Omit<ReviewActionPayload, 'action'>,
  reviewerSlug?: string | null,
): Promise<ReviewActionResponse>;
export async function reviewTask(
  taskId: string,
  actionOrPayload: ReviewAction | ReviewActionPayload,
  bodyOrReviewer?: Omit<ReviewActionPayload, 'action'> | string | null,
  reviewerMaybe?: string | null,
): Promise<ReviewActionResponse> {
  const payload: ReviewActionPayload =
    typeof actionOrPayload === 'string'
      ? {
          action: actionOrPayload,
          ...((bodyOrReviewer as Omit<ReviewActionPayload, 'action'> | undefined) ?? {}),
        }
      : actionOrPayload;
  const reviewerSlug =
    typeof actionOrPayload === 'string'
      ? reviewerMaybe
      : (bodyOrReviewer as string | null | undefined);
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (reviewerSlug) headers['X-Reviewer-Slug'] = reviewerSlug;
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}/review`, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `reviewTask failed: ${res.status}`));
  return res.json();
}

export async function fetchReviews(
  filters: { reviewer?: string | null; since_id?: number | null; limit?: number } = {},
  signal?: AbortSignal,
): Promise<ReviewEventsResponse> {
  const qs = new URLSearchParams();
  if (filters.reviewer) qs.set('reviewer', filters.reviewer);
  if (filters.since_id !== null && filters.since_id !== undefined) {
    qs.set('since_id', String(filters.since_id));
  }
  qs.set('limit', String(filters.limit ?? 50));
  const res = await fetch(`/api/reviews?${qs.toString()}`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchReviews failed: ${res.status}`));
  return res.json();
}

export async function deleteTask(taskId: string): Promise<void> {
  const res = await fetch(`/api/tasks/${encodeURIComponent(taskId)}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(await errorDetail(res, `deleteTask failed: ${res.status}`));
}

export type SubsessionSpawnPayload = {
  task_id: string;
  prompt: string;
  visibility: boolean;
  skill?: string;
};

export type SubsessionSpawnResult = {
  subsession_id: string;
  session_name: string;
  status: string;
};

export async function spawnSubsession(
  agentSlug: string,
  payload: SubsessionSpawnPayload,
): Promise<SubsessionSpawnResult> {
  const body = { ...payload, agent_slug: agentSlug };
  const res = await fetch(`/api/agents/${encodeURIComponent(agentSlug)}/subagents/spawn`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `spawnSubsession failed: ${res.status}`));
  return res.json();
}

// ----- JP-25: MCP painel inline -----------------------------------------

export type McpServerKind = 'plugin' | 'mcp_json' | 'remote' | 'user_scope' | 'agent_user' | 'mcp_config' | 'local_scope';

export type McpProvides = 'skill' | 'mcp' | 'subagent' | 'hook' | 'lsp';

export type McpServer = {
  kind: McpServerKind;
  id: string;
  name: string;
  enabled: boolean;
  origin?: string;
  toggleable?: boolean | 'enable_only';
  transport?: string | null;
  description?: string | null;
  command_redacted?: string | null;
  provides?: McpProvides[] | null;
};

export type AgentMcpResponse = { servers: McpServer[] };

export type AgentMcpPatchResponse = { applied: boolean; requires_reload: boolean };

export type McpReloadFase = 'enviando' | 'recarregando' | 'reconectando' | 'concluida' | 'falhou';
export type McpReloadEstado = 'aguardando' | 'voltou' | 'ligado' | 'falhou' | 'sem_confirmacao';

export type AgentMcpReloadResponse = {
  tmux_delivered: boolean;
  detail: string;
  id: string;
  fase: McpReloadFase;
  iniciada_em: number;
  encerrada_em: number | null;
  /** O POST achou outra recarga andando e devolveu essa. */
  ja_em_curso: boolean;
  pergunta: PerguntaMotor | null;
  servidores: { kind: McpServerKind; id: string; nome: string; estado: McpReloadEstado }[];
};

export type AgentCommand = {
  comando: string;
  descricao: string | null;
  origem: 'native' | 'project' | 'user' | 'plugin';
  cockpit: boolean;
};

export async function getAgentCommands(slug: string, signal?: AbortSignal): Promise<AgentCommand[]> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/commands`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `getAgentCommands failed: ${res.status}`));
  return res.json();
}

export async function getAgentMcp(slug: string, signal?: AbortSignal): Promise<AgentMcpResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/mcp`, {
    cache: 'no-store',
    signal,
  });
  if (!res.ok) throw new Error(await errorDetail(res, `getAgentMcp failed: ${res.status}`));
  return res.json();
}

export async function patchAgentMcp(
  slug: string,
  kind: McpServerKind,
  id: string,
  enabled: boolean,
): Promise<AgentMcpPatchResponse> {
  const res = await fetch(
    `/api/agents/${encodeURIComponent(slug)}/mcp/${encodeURIComponent(kind)}/${encodeURIComponent(id)}`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    },
  );
  if (!res.ok) throw new Error(await errorDetail(res, `patchAgentMcp failed: ${res.status}`));
  return res.json();
}

export async function postAgentMcpReload(slug: string): Promise<AgentMcpReloadResponse> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/mcp/reload`, {
    method: 'POST',
  });
  if (res.status === 409) throw await erroDaTrocaDeMotor(res, `postAgentMcpReload failed: ${res.status}`);
  if (!res.ok) throw new Error(await errorDetail(res, `postAgentMcpReload failed: ${res.status}`));
  return res.json();
}

/** A recarga mais recente do agente, ou `null`. */
export async function getAgentMcpReload(slug: string, signal?: AbortSignal): Promise<AgentMcpReloadResponse | null> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/mcp/reload/atual`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `getAgentMcpReload failed: ${res.status}`));
  return res.json();
}

export async function fetchTaskSubsessions(
  agentSlug: string,
  taskId: string,
  signal?: AbortSignal,
): Promise<SubagentEntry[]> {
  const url = `/api/agents/${encodeURIComponent(agentSlug)}/subagents?task_id=${encodeURIComponent(taskId)}`;
  const res = await fetch(url, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(`fetchTaskSubsessions failed: ${res.status}`);
  const data = await res.json();
  return Array.isArray(data) ? data : (data.subagents ?? []);
}

// Conversas do Claude Code de um agente (docs/conversas/PLANO.md, "Contrato da
// API"). `atualizada_em` é epoch em ms; `pendencia` vem `null` até a F7.
export type ConversaTituloOrigem = 'renomeada' | 'estacionada' | 'custom' | 'ai' | 'prompt' | 'primeira';

export type Conversa = {
  id: string;
  titulo: string;
  titulo_origem: ConversaTituloOrigem;
  nota: string | null;
  atualizada_em: number;
  iniciada_em: number | null;
  turnos: number;
  bytes: number;
  estrela: boolean;
  /** Marca manual (F14): sai de *Todas* e só aparece no filtro `concluidas`. */
  concluida: boolean;
  atual: boolean;
  bloqueada: boolean;
  bloqueada_por: string | null;
  pendencia: number | null;
};

export type ConversasResponse = {
  suportado: boolean;
  conversas: Conversa[];
  escondidas_curtas: number;
  /** A conversa que a linha deixou na última troca (F14), para o "Voltar pra anterior". */
  anterior?: string | null;
  /** Paginação (lotes de 20): cursor opaco da próxima página; `null` é o fim.
   *  Ausente = API antiga, que manda a lista inteira numa ida. */
  proximo_cursor?: string | null;
  /** O servidor ainda está montando o índice inicial: a página pode vir incompleta. */
  indexando?: boolean;
  /** A conversa em uso agora, à parte da página (não conta no limite nem no
   *  cursor): vem mesmo fora da 1ª página ou durante a indexação. Ausente = API antiga. */
  conversa_atual?: Conversa | null;
};

/** Para quem lê a lista inteira e procura `atual` nela (o "Em uso" do chat, a
 *  conferência da troca): põe a `conversa_atual` na lista quando ela não está,
 *  sem duplicar e na ordem de `atualizada_em`. */
export function mesclaConversaAtual(r: ConversasResponse): ConversasResponse {
  const atual = r.conversa_atual;
  if (!atual) return r;
  const marcada = { ...atual, atual: true };
  if (r.conversas.some((c) => c.id === atual.id)) return { ...r, conversas: r.conversas.map((c) => (c.id === atual.id ? { ...c, atual: true } : c)) };
  const depois = r.conversas.findIndex((c) => c.atualizada_em < atual.atualizada_em);
  const conversas = depois < 0 ? [...r.conversas, marcada] : [...r.conversas.slice(0, depois), marcada, ...r.conversas.slice(depois)];
  return { ...r, conversas };
}

/** `todas` não traz as concluídas; elas vêm só em `concluidas` (F14). */
export type FiltroDaApi = 'todas' | 'estrela' | 'concluidas' | 'pendencia';

/** Tamanho do lote do histórico, na lista e nas mensagens da leitura. */
export const PAGINA_DO_HISTORICO = 20;

/** O cursor mandado não vale mais: a leitura tem de recomeçar do início.
 *  Nas rotas paginadas: 409 (lista ou conversa mudou: "A lista mudou; reinicie a
 *  paginação", "Conversa indisponível; reinicie a leitura"), 410, ou 400/422
 *  num pedido que levou cursor (cursor inválido ou expirado). */
export class ErroDeCursor extends Error {
  constructor(mensagem: string) {
    super(mensagem);
    this.name = 'ErroDeCursor';
  }
}

async function erroDaPagina(res: Response, fallback: string, comCursor: boolean): Promise<Error> {
  const detalhe = await errorDetail(res, fallback);
  const recusou = res.status === 409 || res.status === 410 || ((res.status === 400 || res.status === 422) && (comCursor || /cursor/i.test(detalhe)));
  return recusou ? new ErroDeCursor(detalhe) : new Error(detalhe);
}

function consulta(campos: Record<string, string | number | null | undefined>): string {
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(campos)) if (v !== undefined && v !== null && v !== '') params.set(k, String(v));
  const texto = params.toString();
  return texto ? `?${texto}` : '';
}

export type PedidoDePagina = { limite?: number; cursor?: string | null };
export type PedidoDeConversas = PedidoDePagina & { filtro?: FiltroDaApi; q?: string };

/** Uma página da lista; busca e filtro rodam no servidor. Cursor inicial omitido. */
export async function fetchConversasPagina(slug: string, pedido: PedidoDeConversas, signal?: AbortSignal): Promise<ConversasResponse> {
  const params = consulta({
    limite: pedido.limite ?? PAGINA_DO_HISTORICO,
    cursor: pedido.cursor,
    filtro: pedido.filtro ?? 'todas',
    q: pedido.q?.trim(),
  });
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/conversas${params}`, { cache: 'no-store', signal });
  if (!res.ok) throw await erroDaPagina(res, `fetchConversasPagina failed: ${res.status}`, Boolean(pedido.cursor));
  return res.json();
}

export async function fetchConversas(
  slug: string,
  signal?: AbortSignal,
  filtro: FiltroDaApi = 'todas',
): Promise<ConversasResponse> {
  const busca = filtro === 'todas' ? '' : `?filtro=${filtro}`;
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/conversas${busca}`, { cache: 'no-store', signal });
  if (!res.ok) throw new Error(await errorDetail(res, `fetchConversas failed: ${res.status}`));
  return mesclaConversaAtual(await res.json());
}

export async function postConversaEstrela(
  slug: string,
  id: string,
  valor: boolean,
): Promise<{ id: string; estrela: boolean }> {
  const res = await fetch(
    `/api/agents/${encodeURIComponent(slug)}/conversas/${encodeURIComponent(id)}/estrela`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ valor }),
    },
  );
  if (!res.ok) throw new Error(await errorDetail(res, `postConversaEstrela failed: ${res.status}`));
  return res.json();
}

// A leitura da conversa (F14): olhar não é trocar — lê o JSONL, não toca na linha.
export type MensagemDaLeitura = {
  papel: 'rica' | 'agente';
  texto: string;
  em: number | null;
  /** Identidade estável (uuid da linha do JSONL), quando a API manda: junta páginas sem repetir. */
  id?: string;
};

export type LeituraDaConversa = {
  id: string;
  titulo: string;
  titulo_origem: ConversaTituloOrigem;
  nota: string | null;
  estrela: boolean;
  concluida: boolean;
  turnos: number;
  atualizada_em: number;
  iniciada_em: number | null;
  /** Da mais antiga para a mais nova. */
  mensagens: MensagemDaLeitura[];
  /** Ficou conversa antes das mensagens devolvidas. */
  mais_antigas: boolean;
  /** Cursor da página de mensagens ANTERIORES a estas; `null` chegou ao começo.
   *  Ausente = API antiga, sem como pedir as anteriores. */
  proximo_cursor?: string | null;
};

/** Sem `pagina`, o pedido antigo (sem limite). Com ela, o lote das mais novas
 *  (cursor omitido) ou o das anteriores ao cursor, sempre em ordem cronológica. */
export async function fetchConversaLeitura(slug: string, id: string, signal?: AbortSignal, pagina?: PedidoDePagina): Promise<LeituraDaConversa> {
  const params = pagina ? consulta({ limite: pagina.limite ?? PAGINA_DO_HISTORICO, cursor: pagina.cursor }) : '';
  const res = await fetch(
    `/api/agents/${encodeURIComponent(slug)}/conversas/${encodeURIComponent(id)}/leitura${params}`,
    { cache: 'no-store', signal },
  );
  if (!res.ok) throw await erroDaPagina(res, `fetchConversaLeitura failed: ${res.status}`, Boolean(pagina?.cursor));
  return res.json();
}

async function postDeConversa<T>(slug: string, id: string, rota: string, corpo: unknown): Promise<T> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/conversas/${encodeURIComponent(id)}/${rota}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(corpo),
  });
  if (!res.ok) throw new Error(await errorDetail(res, `${rota} failed: ${res.status}`));
  return res.json();
}

export function postConversaConcluida(slug: string, id: string, valor: boolean): Promise<{ id: string; concluida: boolean }> {
  return postDeConversa(slug, id, 'concluida', { valor });
}

/** Vazio apaga o nome dado; a resposta traz o título que a lista passa a mostrar. */
export function postConversaTitulo(
  slug: string,
  id: string,
  titulo: string,
): Promise<{ id: string; titulo: string; titulo_origem: ConversaTituloOrigem }> {
  return postDeConversa(slug, id, 'titulo', { titulo });
}

// Ações das conversas (F10). Nova e Retomar respondem 200 `pronta`, 202 quando
// passam de 90 s (a operação segue no servidor) e 502 `{fase: erro, detalhe}`
// — os três com o mesmo corpo, por isso voltam como dado e não como exceção.
// 409 e o resto viram `ErroDeConversa`, com o `detail` cru da API em `codigo`.
export type FaseDaOperacao = 'estacionando' | 'religando' | 'pronta' | 'erro';

export type OperacaoDeConversa = {
  id: string | null;
  session_id: string | null;
  fase: FaseDaOperacao | null;
  desde: number | null;
  detalhe: string | null;
};

export type RespostaDaTroca = OperacaoDeConversa & { titulo: string | null; nota: boolean };

export class ErroDeConversa extends Error {
  readonly status: number;
  readonly codigo: string;

  constructor(status: number, codigo: string) {
    super(codigo);
    this.status = status;
    this.codigo = codigo;
    this.name = 'ErroDeConversa';
  }
}

async function trocaDeConversa(url: string, forcar: boolean, operacaoId?: string): Promise<RespostaDaTroca> {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ forcar, operacao_id: operacaoId }),
  });
  if (res.ok || res.status === 502) return res.json();
  throw new ErroDeConversa(res.status, await errorDetail(res, `HTTP ${res.status}`));
}

export function postConversaNova(slug: string, forcar: boolean, operacaoId?: string): Promise<RespostaDaTroca> {
  return trocaDeConversa(`/api/agents/${encodeURIComponent(slug)}/conversas/nova`, forcar, operacaoId);
}

export function postConversaRetomar(slug: string, id: string, forcar: boolean, operacaoId?: string): Promise<RespostaDaTroca> {
  return trocaDeConversa(
    `/api/agents/${encodeURIComponent(slug)}/conversas/${encodeURIComponent(id)}/retomar`,
    forcar,
    operacaoId,
  );
}

export async function fetchConversaOperacao(slug: string, signal?: AbortSignal): Promise<OperacaoDeConversa> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/conversas/operacao`, { cache: 'no-store', signal });
  if (!res.ok) throw new ErroDeConversa(res.status, await errorDetail(res, `HTTP ${res.status}`));
  return res.json();
}

export async function deleteConversa(slug: string, id: string): Promise<{ id: string; pasta_irma: string }> {
  const res = await fetch(`/api/agents/${encodeURIComponent(slug)}/conversas/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new ErroDeConversa(res.status, await errorDetail(res, `HTTP ${res.status}`));
  return res.json();
}
