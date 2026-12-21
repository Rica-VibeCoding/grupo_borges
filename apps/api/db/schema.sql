-- grupo_borges/apps/api/db/schema.sql
-- Schema SQLite do cockpit. Aplicar via store.GrupoBorgesDB.startup() (idempotente — CREATE TABLE IF NOT EXISTS).
-- Executar manualmente em dev: sqlite3 grupo_borges.db < schema.sql

PRAGMA journal_mode  = WAL;
PRAGMA synchronous   = NORMAL;
PRAGMA busy_timeout  = 5000;
PRAGMA foreign_keys  = ON;
PRAGMA temp_store    = MEMORY;

CREATE TABLE IF NOT EXISTS faxina_item (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    caminho TEXT NOT NULL,
    workspace TEXT NOT NULL,
    tipo TEXT NOT NULL CHECK (tipo IN ('doc', 'skill', 'plano')),
    ultima_leitura INTEGER,
    ultimo_commit INTEGER,
    dias_parado INTEGER NOT NULL CHECK (dias_parado >= 0),
    citado_em TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(citado_em) AND json_type(citado_em) = 'array'),
    jev_veredito TEXT CHECK (jev_veredito IN ('manter', 'arquivar', 'duplica')),
    jev_motivo TEXT,
    jev_probabilidade REAL CHECK (jev_probabilidade BETWEEN 0 AND 1),
    jev_duplica_de TEXT,
    status TEXT NOT NULL DEFAULT 'pendente' CHECK (status IN (
        'pendente', 'mantido', 'arquivar_pedido', 'arquivado', 'desfazer_pedido', 'erro'
    )),
    erro TEXT,
    arquivado_para TEXT,
    commit_sha TEXT,
    decidido_em INTEGER,
    criado_em INTEGER NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_faxina_caminho_ativo ON faxina_item(caminho)
    WHERE status IN ('pendente', 'arquivar_pedido', 'arquivado', 'desfazer_pedido', 'erro');
CREATE INDEX IF NOT EXISTS idx_faxina_status ON faxina_item(status);

CREATE TABLE IF NOT EXISTS faxina_estado (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    ultima_varredura INTEGER
);
INSERT OR IGNORE INTO faxina_estado(id) VALUES (1);

-- ============================================================
-- agents — 6 agentes da frota. Source of truth = agents.yaml.
-- Sincronizado em cada startup (UPSERT). Usado pra lookups rápidos.
-- ============================================================
CREATE TABLE IF NOT EXISTS agents (
    slug            TEXT PRIMARY KEY,                       -- pavan, daniel, lucas, vinicius, felipe, barsi
    name            TEXT NOT NULL,                          -- "José Pavan", "Daniel Singh", ...
    role            TEXT,
    emoji           TEXT,
    tmux_session    TEXT NOT NULL,
    workspace_path  TEXT NOT NULL,
    cli_default     TEXT NOT NULL DEFAULT 'claude_code',
    model_default   TEXT NOT NULL,
    capabilities    TEXT,                                   -- JSON array
    can_review      TEXT,                                   -- JSON array de slugs que este agente pode revisar
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

-- ============================================================
-- agent_state — snapshot vivo (atualizado por hooks HTTP / heartbeats)
-- ============================================================
CREATE TABLE IF NOT EXISTS agent_state (
    slug              TEXT PRIMARY KEY REFERENCES agents(slug) ON DELETE CASCADE,
    cli               TEXT,                                 -- claude_code | codex | idle
    model             TEXT,                                 -- modelo em uso
    current_task_id   TEXT,                                 -- task ativa (NULL se idle)
    last_seen         INTEGER,                              -- unix timestamp do último heartbeat
    jsonl_path        TEXT,                                 -- arquivo JSONL ativo
    pane_excerpt      TEXT,                                 -- últimos N chars do tmux capture-pane
    executor_kind     TEXT,                                 -- NULL=Claude Code, "codex"=Tara/Codex
    status_line       TEXT,                                 -- linha curta de status Codex
    active_task_label TEXT,                                 -- descrição curta da tarefa Codex atual
    context_pct       REAL,                                 -- input_tokens / janela do modelo * 100
    session_started_at INTEGER,                             -- epoch da última execução/sessão Codex
    last_assistant_message TEXT,                            -- snippet do último agent_message Codex
    token_usage_json  TEXT,                                 -- usage JSON do último turn.completed
    lifecycle_status  TEXT,                                 -- microestado: session | prompt | tool | subagent | idle | error | event
    lifecycle_detail  TEXT,                                 -- detalhe curto pra UI (tool, subagent, outcome)
    lifecycle_event   TEXT,                                 -- último evento bruto que alimentou lifecycle
    lifecycle_updated_at INTEGER,                           -- unix timestamp do último microestado
    instance_count    INTEGER NOT NULL DEFAULT 0,           -- nº de instâncias ativas (subagents incluídos)
    ordem             INTEGER,                              -- posição na sidebar, arrastada pelo Rica; NULL = nunca arrastou, o front usa a ordem ditada
    motor_esforco     TEXT                                  -- esforço de boot para Anthropic e OpenCode
);

CREATE TABLE IF NOT EXISTS troca_motor (
    id                  TEXT PRIMARY KEY,
    slug                TEXT NOT NULL REFERENCES agents(slug) ON DELETE CASCADE,
    familia             TEXT NOT NULL,
    modelo              TEXT NOT NULL,
    esforco             TEXT NOT NULL,
    force               INTEGER NOT NULL,
    passos              TEXT NOT NULL,
    criada_em           INTEGER NOT NULL,
    encerrada_em        INTEGER,
    tipo_confirmacao    TEXT,
    prazo_confirmacao   REAL,
    sessao_esperada     TEXT,
    modelo_confirmado   TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_troca_motor_ativa ON troca_motor(slug)
    WHERE encerrada_em IS NULL;
CREATE INDEX IF NOT EXISTS idx_troca_motor_recente ON troca_motor(slug, criada_em DESC);

CREATE TABLE IF NOT EXISTS agent_motor_ultimo_modelo (
    slug          TEXT NOT NULL REFERENCES agents(slug) ON DELETE CASCADE,
    familia       TEXT NOT NULL,
    modelo        TEXT NOT NULL,
    em            INTEGER NOT NULL,
    PRIMARY KEY (slug, familia)
);

CREATE TABLE IF NOT EXISTS agent_motor_relato (
    slug          TEXT PRIMARY KEY REFERENCES agents(slug) ON DELETE CASCADE,
    session_id    TEXT NOT NULL,
    modelo        TEXT NOT NULL
);

-- ============================================================
-- agent_instances — paralelismo (3 Daniels = 3 rows; cada subagent é uma)
-- ============================================================
CREATE TABLE IF NOT EXISTS agent_instances (
    id                TEXT PRIMARY KEY,                     -- uuid
    agent_slug        TEXT NOT NULL REFERENCES agents(slug) ON DELETE CASCADE,
    instance_num      INTEGER NOT NULL,                     -- 1, 2, 3...
    tmux_session      TEXT,                                 -- daniel-1 | daniel-2 | NULL (subagent)
    cli               TEXT NOT NULL,                        -- claude_code | codex
    model             TEXT NOT NULL,
    is_subagent       INTEGER NOT NULL DEFAULT 0,           -- 0=sessão CC própria, 1=subagent
    parent_session_id TEXT,                                 -- session do agente pai (se subagent)
    status            TEXT NOT NULL,                        -- idle | running | blocked | done
    started_at        INTEGER NOT NULL,
    ended_at          INTEGER,
    UNIQUE (agent_slug, instance_num)
);

-- ============================================================
-- tasks — missões plantadas (1 missão pode virar várias tasks via decomposição)
-- ============================================================
CREATE TABLE IF NOT EXISTS tasks (
    id              TEXT PRIMARY KEY,                       -- uuid
    human_id        TEXT UNIQUE,                            -- "DS-12" — legível, gerado por agente (NULL em rows antigos)
    title           TEXT NOT NULL,
    body            TEXT,
    assignee        TEXT NOT NULL REFERENCES agents(slug),
    instance_id     TEXT REFERENCES agent_instances(id),
    origin_agent    TEXT REFERENCES agents(slug),           -- quem plantou (NULL = Rica direto)
    skill_hint      TEXT,                                   -- skill recomendada pelo originador
    status          TEXT NOT NULL,                          -- backlog | ready | running | review | blocked | done
    reviewer_assignee TEXT REFERENCES agents(slug),
    review_mode     TEXT NOT NULL DEFAULT 'human' CHECK (review_mode IN ('human', 'agent_advisory', 'agent_autonomous')),
    tags            TEXT,                                   -- JSON array
    priority        INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    started_at      INTEGER,
    completed_at    INTEGER,
    idempotency_key TEXT UNIQUE                             -- evita duplicação cross-handoff
);

-- ============================================================
-- human_id_counters — sequência por agente pra gerar IDs humanos legíveis
-- prefix: 2 letras (iniciais do nome). next_seq: próximo número a usar.
-- ============================================================
CREATE TABLE IF NOT EXISTS human_id_counters (
    agent_slug TEXT PRIMARY KEY REFERENCES agents(slug) ON DELETE CASCADE,
    prefix     TEXT NOT NULL,                               -- "DS" pro Daniel, "JP" pro Pavan, etc
    next_seq   INTEGER NOT NULL DEFAULT 1
);

-- ============================================================
-- task_links — handoffs / decomposição (Lucas pingou Daniel = link)
-- ============================================================
CREATE TABLE IF NOT EXISTS task_links (
    parent_id  TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    child_id   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    link_kind  TEXT NOT NULL,                               -- handoff | subtask | reply
    created_at INTEGER NOT NULL,
    PRIMARY KEY (parent_id, child_id)
);

-- ============================================================
-- task_runs — cada execução com heartbeat (múltiplas se retry/crash/resume)
-- ============================================================
CREATE TABLE IF NOT EXISTS task_runs (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id           TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    instance_id       TEXT REFERENCES agent_instances(id),
    status            TEXT NOT NULL,                        -- running | done | blocked | crashed | timed_out
    last_heartbeat    INTEGER,
    started_at        INTEGER NOT NULL,
    ended_at          INTEGER,
    outcome           TEXT,
    output_excerpt    TEXT
);

-- ============================================================
-- task_commits — amarra commits git aos cards do cockpit (DS-51)
--
-- Convenção: agente cita o human_id na mensagem do commit (DS-51,
-- JP-11, etc) e um hook git post-commit faz POST /api/task-commits.
-- O cockpit lookup task_id via human_id, persiste e mostra na timeline.
-- diff fica no git, não duplicamos aqui — só sha+msg+autor+ts+repo.
-- ============================================================
CREATE TABLE IF NOT EXISTS task_commits (
    task_id    TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    sha        TEXT NOT NULL,                             -- git rev-parse HEAD
    repo       TEXT NOT NULL,                             -- "grupo_borges", "fluyt", etc
    message    TEXT NOT NULL,                             -- primeira linha do commit
    author     TEXT NOT NULL,                             -- "Nome <email>"
    committed_at INTEGER NOT NULL,                        -- unix ts do commit
    created_at INTEGER NOT NULL,                          -- quando o hook reportou
    PRIMARY KEY (task_id, sha)
);

-- ============================================================
CREATE TABLE IF NOT EXISTS jsonl_offsets (
    path    TEXT PRIMARY KEY,
    inode   INTEGER NOT NULL,
    offset  INTEGER NOT NULL
);

-- ============================================================
-- task_events — log estruturado (1 hook event = 1 row + JSONL eventos selecionados)
-- ============================================================
CREATE TABLE IF NOT EXISTS task_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id     TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    agent_slug  TEXT REFERENCES agents(slug),
    instance_id TEXT REFERENCES agent_instances(id),
    kind        TEXT NOT NULL,                              -- PostToolUse | UserPromptSubmit | SubagentStart | ...
    payload     TEXT,                                       -- JSON
    raw_jsonl   TEXT,                                       -- linha JSONL crua quando aplicável
    created_at  INTEGER NOT NULL
);

-- ============================================================
-- message_origins — proveniência explícita de entradas enviadas ao executor
-- ============================================================
CREATE TABLE IF NOT EXISTS message_origins (
    id              TEXT PRIMARY KEY,
    agent_slug      TEXT NOT NULL REFERENCES agents(slug) ON DELETE CASCADE,
    executor_kind   TEXT NOT NULL,
    expected_text   TEXT NOT NULL,
    meta_json       TEXT NOT NULL,
    message_key     TEXT,
    created_at_ms   INTEGER NOT NULL
);

-- ============================================================
-- ask_user_pending — perguntas MCP ask-user aguardando resposta humana
-- ============================================================
CREATE TABLE IF NOT EXISTS ask_user_pending (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id     TEXT UNIQUE NOT NULL,
    agent_slug     TEXT NOT NULL,
    questions_json TEXT NOT NULL,
    answers_json   TEXT,
    status         TEXT NOT NULL DEFAULT 'pending',
    created_at     INTEGER NOT NULL,
    answered_at    INTEGER
);

-- ============================================================
-- Indexes pra queries rápidas (kanban, dashboard, debug)
-- ============================================================
CREATE INDEX IF NOT EXISTS idx_tasks_assignee_status ON tasks(assignee, status);
CREATE INDEX IF NOT EXISTS idx_tasks_status          ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_origin          ON tasks(origin_agent);
CREATE INDEX IF NOT EXISTS idx_links_child           ON task_links(child_id);
CREATE INDEX IF NOT EXISTS idx_task_commits_repo_sha ON task_commits(repo, sha);
CREATE INDEX IF NOT EXISTS idx_task_commits_task     ON task_commits(task_id, committed_at);
CREATE INDEX IF NOT EXISTS idx_runs_heartbeat        ON task_runs(last_heartbeat);
CREATE INDEX IF NOT EXISTS idx_runs_task             ON task_runs(task_id);
CREATE INDEX IF NOT EXISTS idx_events_task           ON task_events(task_id);
CREATE INDEX IF NOT EXISTS idx_events_agent          ON task_events(agent_slug, created_at);
CREATE INDEX IF NOT EXISTS idx_events_kind           ON task_events(kind, created_at);
CREATE INDEX IF NOT EXISTS idx_instances_agent       ON agent_instances(agent_slug, status);
CREATE INDEX IF NOT EXISTS idx_message_origins_pending
    ON message_origins(agent_slug, executor_kind, expected_text, created_at_ms)
    WHERE message_key IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_message_origins_message
    ON message_origins(agent_slug, executor_kind, message_key)
    WHERE message_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_ask_user_request      ON ask_user_pending(request_id);
CREATE INDEX IF NOT EXISTS idx_ask_user_agent        ON ask_user_pending(agent_slug, created_at);

-- Indexes JSON1 pro replay do chat (/api/agents/{slug}/messages/stream).
-- WHERE textual precisa BATER exato com a expressão do índice (sqlite.org/expridx.html).
-- Medido em Daniel/70k eventos: 754ms→2ms (list) e 890ms→<1ms (latest).
CREATE INDEX IF NOT EXISTS idx_events_agent_session_id
    ON task_events (agent_slug, json_extract(payload, '$.sessionId'), id);
CREATE INDEX IF NOT EXISTS idx_events_latest_session
    ON task_events (agent_slug, id)
    WHERE json_extract(payload, '$.sessionId') IS NOT NULL
      AND json_extract(payload, '$.uuid') IS NOT NULL
      AND (
        json_extract(payload, '$.isSidechain') IS NULL
        OR json_extract(payload, '$.isSidechain') != 1
      );

-- ============================================================
-- delivery_attempts — uma linha por tentativa de entrega no pane
--
-- Existe porque a taxa de falha de entrega era IMPOSSIVEL de medir (15/08):
-- o registro do canal vivia so em memoria do processo e sumia em todo restart
-- da API (quatro num dia), e o access log do uvicorn nao tem timestamp, entao
-- nao dava pra ligar um envio a um residuo no pane. Sem denominador nao existe
-- antes/depois, e sem antes/depois nao se conserta nada com regua.
--
-- ADITIVA: ninguem le daqui pra decidir. E' so o denominador.
-- Teto em REGISTROS, nao em tempo — painel aberto o dia todo cresce sem fim.
-- ============================================================
CREATE TABLE IF NOT EXISTS delivery_attempts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_name  TEXT NOT NULL,
    outcome       TEXT NOT NULL,
    reason        TEXT,
    at_ms         INTEGER NOT NULL,
    text_hash     TEXT,
    text_length   INTEGER,
    is_multiline  INTEGER,
    enter_attempts INTEGER,
    last_snapshot_state TEXT,
    last_snapshot_excerpt TEXT
);
CREATE INDEX IF NOT EXISTS idx_delivery_attempts_at ON delivery_attempts (at_ms);

-- ============================================================
-- conversa_meta — o que o cockpit sabe de uma conversa do CC que o JSONL não
-- guarda: título e nota de quando foi estacionada, a estrela, a hora da
-- retomada. Sem linha = conversa sem nada disso (a lista lê o JSONL).
-- Chave inclui o slug porque o arquivo mora na pasta do cwd do agente.
-- ============================================================
CREATE TABLE IF NOT EXISTS conversa_meta (
    slug            TEXT NOT NULL,
    session_id      TEXT NOT NULL,
    titulo          TEXT,
    nota            TEXT,
    estrela         INTEGER NOT NULL DEFAULT 0,
    estacionada_em  INTEGER,                                -- epoch ms
    retomada_em     INTEGER,                                -- epoch ms
    atividade_em    INTEGER,  -- epoch ms: mtime do JSONL antes do --resume (F7)
    briefing_em     INTEGER,  -- epoch ms: briefing entregue; consome a retomada
    renomeada       TEXT,     -- título dado pelo Rica (F14); vence o estacionado
    concluida       INTEGER NOT NULL DEFAULT 0,  -- F14: sai de *Todas*
    PRIMARY KEY (slug, session_id)
);

-- conversa_anterior — a última conversa que a linha deixou numa troca do
-- cockpit (Nova ou Retomar), para o atalho "Voltar pra anterior" (F14). Uma
-- linha por agente; a exclusão da conversa apaga a linha.
CREATE TABLE IF NOT EXISTS conversa_anterior (
    slug        TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    deixada_em  INTEGER NOT NULL                        -- epoch ms
);

-- Resumo derivado do JSONL. Offset e resumo avançam na mesma transação.
CREATE TABLE IF NOT EXISTS conversa_catalogo (
    slug TEXT NOT NULL,
    session_id TEXT NOT NULL,
    pasta TEXT NOT NULL,
    device INTEGER NOT NULL,
    inode INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    ctime_ns INTEGER NOT NULL,
    atualizada_em INTEGER NOT NULL,
    tamanho INTEGER NOT NULL,
    lido_ate INTEGER NOT NULL,
    marca TEXT NOT NULL,
    resumo TEXT NOT NULL,
    pronto INTEGER NOT NULL,
    PRIMARY KEY (slug, session_id)
);
CREATE INDEX IF NOT EXISTS idx_conversa_catalogo_ordem
    ON conversa_catalogo(slug, pasta, atualizada_em DESC, session_id DESC);
