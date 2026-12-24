"""
GrupoBorgesDB — wrapper sqlite3 async-friendly com connection-per-call.

Concorrência:
  - connection-per-call: cada operação abre/fecha sua própria connection.
    Custo ~0.1-1ms; trivial em comparação à I/O do disco. Evita o problema
    documentado da stdlib: "Threads may share the module, but not connections."
  - WAL permite múltiplos leitores concorrentes com 1 escritor; o próprio
    sqlite serializa escritas via lock interno (busy_timeout cobre wait).
  - Não há `_write_lock` aplicacional — sqlite faz o trabalho.

Pragmas:
  - journal_mode=WAL é persistente (gravado no header do DB, schema.sql aplica).
  - synchronous=NORMAL, busy_timeout, foreign_keys são per-connection — re-
    aplicados em cada `_connect()`.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sqlite3
import threading
import time
import unicodedata
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from orchestrator.lifecycle_ruido import eh_interrupcao, eh_ruido_de_lifecycle
from services import proxy_catalog
from services.atividade_frota import projeta_atividade

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
logger = logging.getLogger(__name__)

# Formato canônico do bucket horário usado pela sparkline. Compartilhado entre
# a SQL agregada (strftime) e o gap fill no router — single source of truth.
HOUR_BUCKET_FMT = "%Y-%m-%dT%H:00:00Z"

# DS-58: SUM(input+output tokens) por bucket. Cobre `jsonl:assistant` (Claude,
# $.message.usage.*). Outros kinds não somam. Constante única usada em 2 queries
# (fleet_snapshot + event_tokens_per_hour) pra evitar divergência silenciosa se
# o payload mudar.
_TOKEN_SUM_SQL = """SUM(
    CASE
        WHEN kind = 'jsonl:assistant' THEN
            COALESCE(json_extract(payload, '$.message.usage.input_tokens'), 0)
            + COALESCE(json_extract(payload, '$.message.usage.output_tokens'), 0)
        ELSE 0
    END
)"""

# Validade da sparkline do painel. Ver `GrupoBorgesDB._sparkline`.
SPARKLINE_TTL_SECONDS = 30.0

# Janela de frescor do lifecycle. Para Claude, presença online exige sessão tmux
# e um CLI de agente vivo no foreground; lifecycle velho então significa ocioso.
LIFECYCLE_FRESH_THRESHOLD_SECONDS = 300
# Compatibilidade do payload health consumido pelo apps/web congelado. O nome
# público é legado; não determina mais o status offline.
OFFLINE_THRESHOLD_SECONDS = LIFECYCLE_FRESH_THRESHOLD_SECONDS

# Uma task em execução sem hook/jsonl por 10 minutos deixa de ser "verde".
# A margem é maior que o offline do agente para evitar falso positivo em ações longas.
RUN_STALE_THRESHOLD_SECONDS = 600

REVIEW_MODES = {"human", "agent_advisory", "agent_autonomous"}
REVIEW_ACTIONS = {
    "accept": ("review.accepted", "done"),
    "accepted": ("review.accepted", "done"),
    "reject": ("review.rejected", "running"),
    "rejected": ("review.rejected", "running"),
    "requeue": ("review.requeued", "ready"),
    "requeued": ("review.requeued", "ready"),
}
_UNSET = object()
_JSONL_MESSAGE_KINDS = ("jsonl:user", "jsonl:assistant", "jsonl:attachment", "jsonl:summary")
_JSONL_QUEUE_OPERATION_KIND = "jsonl:queue-operation"

# Quantos eventos recentes `_recent_jsonl_session_ids` varre antes de agrupar.
# Sem esse teto o GROUP BY passa por todo o histórico do agente (150k linhas no
# Daniel), e o custo aparecia inteiro no `/api/fleet` — 1,75s pros 8 agentes
# contra 0,29s com a janela. As últimas 4k mensagens cobrem folgado as 8
# sessões que o caller pede.
_RECENT_SESSION_SCAN_WINDOW = 4000

# Claude Code enfileira uma entrada enquanto a sessão está ocupada; o `user`
# que o watcher consome só aparece depois do `dequeue`. Dez minutos cobrem a
# maior espera medida (366,788 s) com margem, sem deixar a correlação aberta.
# Depois disso, perder a proveniência é mais seguro que atribuí-la ao texto errado.
MESSAGE_ORIGIN_MATCH_WINDOW_MS = 600_000


def _normalize_origin_text(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text.replace("\r\n", "\n")).split())


def _parse_csv_statuses(raw: str | None) -> list[str]:
    if not raw:
        return []
    return [s.strip() for s in raw.split(",") if s.strip()]


def hour_window(hours: int) -> tuple[datetime, int]:
    """Janela de `hours` buckets alinhada à hora corrente UTC.

    Retorna `(start_dt, hours)` onde start_dt = hora-corrente-UTC menos (hours-1).
    A série cobre `[start_dt, hora_corrente]` inclusive, totalizando `hours` itens.
    Compartilhado entre `/api/agents/{slug}/sparkline` e `/api/fleet` pra evitar
    janela deslocada quando UI consome os dois lado a lado.
    """
    now = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    return now - timedelta(hours=hours - 1), hours


def build_hour_series(
    counts: dict[str, int],
    start_dt: datetime,
    hours: int,
    *,
    token_sums: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Preenche horas vazias com 0 — UI recebe array contíguo de `hours` itens.

    Quando `token_sums` é fornecido, cada bucket ganha `tokens` (soma input+output
    da hora). Sparkline DS-58 plota tokens; count fica pro tooltip.
    """
    out: list[dict[str, Any]] = []
    for i in range(hours):
        key = (start_dt + timedelta(hours=i)).strftime(HOUR_BUCKET_FMT)
        bucket: dict[str, Any] = {"bucket": key, "count": counts.get(key, 0)}
        if token_sums is not None:
            bucket["tokens"] = token_sums.get(key, 0)
        out.append(bucket)
    return out


def derive_prefix(name: str) -> str:
    """Iniciais do primeiro nome + sobrenome ('Daniel Singh' → 'DS')."""
    parts = [p for p in name.split() if p]
    if len(parts) >= 2:
        return (parts[0][0] + parts[1][0]).upper()
    if parts:
        return parts[0][:2].upper()
    return "??"


def _normalize_task_row(task: dict[str, Any]) -> dict[str, Any]:
    """Parseia campos JSON-TEXT da row de `tasks` pra forma utilizável.

    `tags` e `image_urls` são TEXT que armazenam JSON list[str].
    Falhas silenciosas preservam o valor bruto; o frontend tem fallback defensivo.
    """
    for field in ("tags", "image_urls"):
        raw = task.get(field)
        if raw and isinstance(raw, str):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    task[field] = parsed
            except (json.JSONDecodeError, TypeError):
                pass
        elif raw is None:
            task[field] = []
    return task


def _json_array_or_none(value: list[Any] | tuple[Any, ...] | None) -> str | None:
    if value is None:
        return None
    return json.dumps(list(value), ensure_ascii=False)


def derive_agent_status(
    last_seen: int | None,
    *,
    session_present: bool,
    agent_process_present: bool,
    lifecycle_status: str | None = None,
    lifecycle_updated_at: int | None = None,
    current_task_id: str | None = None,
    now: int | None = None,
) -> str:
    """Deriva status do agente a partir da presença tmux + lifecycle.

    Contrato: ``offline`` significa ausência de sinal fresco — sessão tmux + CLI
    de agente no foreground são pré-requisitos.

    ``last_seen`` e ``current_task_id`` permanecem na assinatura por
    compatibilidade do contrato de derivação, mas não definem presença online.
    """
    now = now if now is not None else int(time.time())
    lifecycle_is_fresh = (
        lifecycle_updated_at is not None
        and now - lifecycle_updated_at <= LIFECYCLE_FRESH_THRESHOLD_SECONDS
    )
    if lifecycle_status == "offline" and lifecycle_is_fresh:
        return "offline"
    if not session_present or not agent_process_present:
        return "offline"
    if lifecycle_is_fresh and lifecycle_status in {"ocioso", "trabalhando", "aguardando"}:
        return lifecycle_status
    return "ocioso"


def _short_text(value: Any, *, limit: int = 80) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text:
        return None
    return text if len(text) <= limit else f"{text[: limit - 3]}..."


def derive_lifecycle_from_event(
    kind: str | None,
    payload: dict[str, Any] | None,
) -> tuple[str | None, str | None]:
    """Lifecycle defensivo a partir do último evento salvo.

    Usado como fallback para bancos já populados antes das colunas lifecycle.
    Os routers continuam gravando o estado explícito para eventos novos.
    """
    if not kind:
        return None, None
    clean_kind = kind.removeprefix("hook:")
    data = payload or {}

    if kind.startswith("hook:") and clean_kind in {
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "SubagentStart",
        "SubagentStop",
        "Stop",
        "StopFailure",
    }:
        from routers.hooks import _hook_lifecycle

        return _hook_lifecycle(clean_kind, data)

    if kind == "jsonl:user":
        message = data.get("message")
        if isinstance(message, dict):
            content = message.get("content")
            texto = None
            if isinstance(content, str) and content.strip():
                texto = content
            elif isinstance(content, list):
                juntado = "".join(
                    block.get("text", "")
                    for block in content
                    if isinstance(block, dict)
                    and block.get("type") == "text"
                    and isinstance(block.get("text"), str)
                )
                if juntado.strip():
                    texto = juntado
            # Mesma guarda de `_jsonl_lifecycle` (jsonl_watcher.py) — este
            # ramo é fallback pra banco sem a coluna gravada, mas a régua de
            # "isso não é turno" tem que ser a mesma dos dois lados.
            if texto is not None and eh_interrupcao(texto):
                return "ocioso", "interrompido"
            if texto is not None and not eh_ruido_de_lifecycle(texto):
                return "trabalhando", "mensagem do usuário"
        return None, None
    if kind == "jsonl:assistant":
        message = data.get("message")
        if isinstance(message, dict):
            if message.get("stop_reason") == "end_turn":
                return "ocioso", "passou a bola"
            content = message.get("content")
            if isinstance(content, list) and any(
                isinstance(block, dict) and block.get("type") == "tool_use"
                for block in content
            ):
                return "trabalhando", "tool_use"
        return "event", "assistant"
    if kind == "jsonl:result":
        return "ocioso", "sessão finalizada"

    return None, None


# Espera por lock antes de desistir. Casado com o `timeout` da poda, que é quem
# mais segura o banco (`scripts/prune_task_events.py`).
_BUSY_TIMEOUT_SEGUNDOS = 30.0


def raw_se_identidade(payload: dict[str, Any] | None, raw: str) -> str | None:
    """A linha crua repete o payload; só fica guardada quando é ela que identifica o evento (sem uuid)."""
    return None if payload and payload.get("uuid") else raw


class GrupoBorgesDB:
    def __init__(self, db_path: str, *, jsonl_backfill_current: bool = False):
        self.db_path = db_path
        self.jsonl_backfill_current = jsonl_backfill_current
        # (since_unix, contagem, tokens, vence_em) — ver `_sparkline`.
        self._sparkline_cache: (
            tuple[int, dict[str, dict[str, int]], dict[str, dict[str, int]], float] | None
        ) = None
        # (since_unix, hora_corrente_unix, contagem, tokens) das horas FECHADAS
        # da janela — ver `_sparkline_horas_fechadas`.
        self._sparkline_fechadas: (
            tuple[int, int, dict[str, dict[str, int]], dict[str, dict[str, int]]] | None
        ) = None
        # `_fleet_snapshot` roda em `asyncio.to_thread`: duas atualizações do
        # painel podem entrar juntas.
        self._sparkline_guard = threading.Lock()

    @contextlib.contextmanager
    def _connect(self):
        # isolation_level default (deferred) → `with conn:` faz BEGIN/COMMIT
        #
        # `timeout=` é o busy_timeout, e vale desde a abertura — o `PRAGMA
        # busy_timeout` que estava aqui era no-op: o default do módulo já é 5s,
        # e o PRAGMA só chegava DEPOIS da instrução que carrega o schema, que é
        # justamente onde o lock estoura. Os 5s é que eram curtos: a poda segura
        # lock exclusivo pra `VACUUM` e usa 30s do outro lado (scripts/
        # prune_task_events.py) — este lado esperava menos que o escritor demora.
        conn = sqlite3.connect(self.db_path, timeout=_BUSY_TIMEOUT_SEGUNDOS)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
        finally:
            conn.close()

    # ---------- lifecycle ----------

    async def startup(self) -> None:
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._apply_schema)

    def _apply_schema(self) -> None:
        with self._connect() as conn:
            with SCHEMA_PATH.open("r", encoding="utf-8") as f:
                conn.executescript(f.read())
            if self.jsonl_backfill_current:
                conn.execute("""CREATE TABLE IF NOT EXISTS jsonl_imports (
                    agent_slug TEXT NOT NULL, event_key TEXT NOT NULL,
                    event_id INTEGER NOT NULL REFERENCES task_events(id) ON DELETE CASCADE,
                    PRIMARY KEY (agent_slug, event_key))""")
            # Migrações idempotentes: `executescript` fez commit implícito → ALTERs abaixo
            # rodam em autocommit. `_add_column_if_missing` engole "duplicate column" caso
            # dois startups concorrentes (ex: dev reload) racem na mesma coluna.
            for col, definition in (
                ("text_hash", "TEXT"),
                ("text_length", "INTEGER"),
                ("is_multiline", "INTEGER"),
                ("enter_attempts", "INTEGER"),
                ("last_snapshot_state", "TEXT"),
                ("last_snapshot_excerpt", "TEXT"),
            ):
                self._add_column_if_missing(conn, "delivery_attempts", col, definition)
            self._add_column_if_missing(
                conn, "faxina_item", "jev_probabilidade", "REAL CHECK (jev_probabilidade BETWEEN 0 AND 1)",
            )
            if self._add_column_if_missing(conn, "tasks", "human_id", "TEXT"):
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_tasks_human_id "
                    "ON tasks(human_id) WHERE human_id IS NOT NULL"
                )
            for col, definition in (
                ("lifecycle_status", "TEXT"),
                ("lifecycle_detail", "TEXT"),
                ("lifecycle_event", "TEXT"),
                ("lifecycle_updated_at", "INTEGER"),
                ("executor_kind", "TEXT"),
                ("status_line", "TEXT"),
                ("active_task_label", "TEXT"),
                ("context_pct", "REAL"),
                ("session_started_at", "INTEGER"),
                ("last_assistant_message", "TEXT"),
                ("token_usage_json", "TEXT"),
                # Sobreviveu ao `a60da52`, que tirou o Codex CLI do cockpit: o
                # banco vivo ainda tem a coluna, mas um banco novo nascia sem
                # ela e o SELECT quebrava. Quem lê é o boot da Tara.
                ("codex_reasoning_effort", "TEXT"),
                # Fase 2 (troca de motor): família escolhida no card. O `agents.model_family`
                # é reescrito a cada boot a partir do agents.yaml; esta coluna é o override
                # que o Rica grava e que o boot seguinte aplica — vazia/ausente = herda o yaml.
                ("motor_familia", "TEXT"),
                ("motor_esforco", "TEXT"),
                ("ordem", "INTEGER"),
            ):
                self._add_column_if_missing(conn, "agent_state", col, definition)

            # S2: colunas de watchdog/checkpoint/review
            for col, definition in (
                ("heartbeat_timeout_seconds", "INTEGER DEFAULT 900"),
                ("max_hops", "INTEGER DEFAULT 5"),
                ("reviewer_assignee", "TEXT"),
                ("review_mode", "TEXT NOT NULL DEFAULT 'human'"),
                ("tags", "TEXT"),
                ("image_urls", "TEXT"),
            ):
                self._add_column_if_missing(conn, "tasks", col, definition)

            self._add_column_if_missing(conn, "agents", "can_review", "TEXT")
            # F7 das conversas: briefing de retorno.
            self._add_column_if_missing(conn, "conversa_meta", "atividade_em", "INTEGER")
            self._add_column_if_missing(conn, "conversa_meta", "briefing_em", "INTEGER")
            # F14 das conversas: renomear e concluída.
            self._add_column_if_missing(conn, "conversa_meta", "renomeada", "TEXT")
            self._add_column_if_missing(
                conn, "conversa_meta", "concluida", "INTEGER NOT NULL DEFAULT 0"
            )
            self._add_column_if_missing(conn, "agents", "model_family", "TEXT")

            if self._add_column_if_missing(conn, "task_events", "content_hash", "TEXT"):
                conn.execute(
                    "CREATE UNIQUE INDEX IF NOT EXISTS idx_events_idempotency "
                    "ON task_events(task_id, content_hash) WHERE content_hash IS NOT NULL"
                )

    @staticmethod
    def _add_column_if_missing(
        conn: sqlite3.Connection, table: str, column: str, definition: str
    ) -> bool:
        """ALTER TABLE idempotente. Retorna True se a coluna foi adicionada agora."""
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column in existing:
            return False
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        except sqlite3.OperationalError as exc:
            if "duplicate column" not in str(exc).lower():
                raise
            return False
        return True

    async def shutdown(self) -> None:
        # No-op: connection-per-call não mantém estado pra fechar
        return

    # ---------- faxina ----------

    @staticmethod
    def _faxina_row(row) -> dict[str, Any] | None:
        if row is None:
            return None
        item = dict(row)
        item["citado_em"] = json.loads(item["citado_em"])
        return item

    async def create_faxina_item(
        self, *, caminho: str, workspace: str, tipo: str,
        ultima_leitura: int | None = None, ultimo_commit: int | None = None,
        citado_em: list[str] | None = None, jev_veredito: str | None = None,
        jev_motivo: str | None = None, jev_duplica_de: str | None = None,
        jev_probabilidade: float | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._create_faxina_item, caminho, workspace, tipo, ultima_leitura,
            ultimo_commit, citado_em or [], jev_veredito, jev_motivo, jev_duplica_de, jev_probabilidade,
        )

    async def request_skill_archive(
        self, *, caminho: str, workspace: str, ultimo_commit: int, original_exists: bool = False,
    ) -> dict[str, Any]:
        """Pedido humano explícito: dispensa idade/cooldown, mantém o executor único."""
        return await asyncio.to_thread(
            self._create_faxina_item, caminho, workspace, "skill", None,
            ultimo_commit, [], None, None, None, None, True, original_exists,
        )

    def _create_faxina_item(
        self, caminho, workspace, tipo, ultima_leitura, ultimo_commit,
        citado_em, jev_veredito, jev_motivo, jev_duplica_de, jev_probabilidade,
        manual_archive=False,
        original_exists=False,
    ) -> dict[str, Any] | None:
        from services.faxina import validate_relative_path

        relative = validate_relative_path(caminho)
        if relative.parts[0] != workspace:
            raise ValueError("workspace diferente do caminho")
        if not all(isinstance(index, str) for index in citado_em):
            raise ValueError("citado_em deve conter caminhos")
        now = int(time.time())
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                "SELECT * FROM faxina_item WHERE caminho = ? AND status != 'mantido'",
                (caminho,),
            ).fetchone()
            if existing:
                if manual_archive and existing["tipo"] != "skill":
                    raise ValueError("item existente não é de skill")
                if manual_archive and original_exists and existing["status"] == "arquivado":
                    # A rota revalidou a skill no caminho original. Encerra o ciclo
                    # antigo sem perder seu commit/destino e libera o índice único.
                    conn.execute(
                        "UPDATE faxina_item SET status = 'mantido', decidido_em = ? WHERE id = ?",
                        (now, existing["id"]),
                    )
                    existing = None
            if existing:
                if manual_archive and existing["status"] == "pendente":
                    existing = conn.execute(
                        "UPDATE faxina_item SET status = 'arquivar_pedido', decidido_em = ?, erro = NULL "
                        "WHERE id = ? RETURNING *", (now, existing["id"]),
                    ).fetchone()
                return self._faxina_row(existing)
            kept = conn.execute(
                "SELECT MAX(decidido_em) FROM faxina_item WHERE caminho = ? AND status = 'mantido'",
                (caminho,),
            ).fetchone()[0]
            reference = max(ultima_leitura or 0, ultimo_commit or 0, kept or 0) or now
            days = max(0, (now - reference) // 86400)
            if days < 20 and not manual_archive:
                return None
            row = conn.execute(
                """
                INSERT INTO faxina_item (
                    caminho, workspace, tipo, ultima_leitura, ultimo_commit, dias_parado,
                    citado_em, jev_veredito, jev_motivo, jev_duplica_de, jev_probabilidade, criado_em,
                    status, decidido_em
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) RETURNING *
                """,
                (caminho, workspace, tipo, ultima_leitura, ultimo_commit, days,
                 json.dumps(citado_em, ensure_ascii=False), jev_veredito, jev_motivo,
                 jev_duplica_de, jev_probabilidade, now,
                 "arquivar_pedido" if manual_archive else "pendente",
                 now if manual_archive else None),
            ).fetchone()
            return self._faxina_row(row)

    async def get_faxina_item(self, item_id: int) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_faxina_item, item_id)

    def _get_faxina_item(self, item_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._faxina_row(conn.execute(
                "SELECT * FROM faxina_item WHERE id = ?", (item_id,),
            ).fetchone())

    async def list_faxina(self, status: str = "pendente") -> dict[str, Any]:
        return await asyncio.to_thread(self._list_faxina, status)

    def _list_faxina(self, status: str) -> dict[str, Any]:
        with self._connect() as conn, conn:
            conn.execute("BEGIN")
            rows = conn.execute(
                "SELECT * FROM faxina_item WHERE (? = 'todos' OR status = ?) "
                "ORDER BY criado_em DESC, id DESC", (status, status),
            ).fetchall()
            counts = dict(conn.execute(
                "SELECT status, COUNT(*) FROM faxina_item GROUP BY status",
            ).fetchall())
            last_scan = conn.execute(
                "SELECT ultima_varredura FROM faxina_estado WHERE id = 1",
            ).fetchone()[0]
            return {
                "itens": [self._faxina_row(row) for row in rows],
                "resumo": {"pendentes": counts.get("pendente", 0),
                           "arquivados": counts.get("arquivado", 0),
                           "ultima_varredura": last_scan},
            }

    async def record_faxina_scan(self, scanned_at: int) -> None:
        await asyncio.to_thread(self._record_faxina_scan, scanned_at)

    def _record_faxina_scan(self, scanned_at: int) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE faxina_estado SET ultima_varredura = ? WHERE id = 1", (scanned_at,),
            )

    async def decide_faxina(self, item_id: int, action: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._decide_faxina, item_id, action)

    def _decide_faxina(self, item_id: int, action: str) -> dict[str, Any] | None:
        expected, target = {
            "manter": ("pendente", "mantido"),
            "arquivar": ("pendente", "arquivar_pedido"),
            "desfazer": ("arquivado", "desfazer_pedido"),
        }[action]
        now = int(time.time())
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM faxina_item WHERE id = ?", (item_id,)).fetchone()
            if row is None:
                return None
            if row["status"] == target:
                return self._faxina_row(row)
            if row["status"] != expected:
                raise ValueError(f"não é possível {action} um item com status {row['status']}")
            row = conn.execute(
                "UPDATE faxina_item SET status = ?, decidido_em = ?, erro = NULL, "
                "dias_parado = CASE WHEN ? = 'mantido' THEN 0 ELSE dias_parado END "
                "WHERE id = ? RETURNING *", (target, now, target, item_id),
            ).fetchone()
            return self._faxina_row(row)

    async def finish_faxina(
        self, item_id: int, expected: str, *, commit_sha: str | None = None,
        arquivado_para: str | None = None, erro: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._finish_faxina, item_id, expected, commit_sha, arquivado_para, erro,
        )

    def _finish_faxina(self, item_id, expected, commit_sha, arquivado_para, erro):
        target = "erro" if erro is not None else {"arquivar_pedido": "arquivado", "desfazer_pedido": "mantido"}[expected]
        now = int(time.time())
        with self._connect() as conn, conn:
            row = conn.execute(
                """
                UPDATE faxina_item SET status = ?, erro = ?,
                    commit_sha = COALESCE(?, commit_sha),
                    arquivado_para = COALESCE(?, arquivado_para),
                    decidido_em = CASE WHEN ? = 'mantido' THEN ? ELSE decidido_em END,
                    dias_parado = CASE WHEN ? = 'mantido' THEN 0 ELSE dias_parado END
                WHERE id = ? AND status = ? RETURNING *
                """,
                (target, erro, commit_sha, arquivado_para, target, now, target, item_id, expected),
            ).fetchone()
            return self._faxina_row(row)

    # ---------- agents ----------

    async def sync_agents_from_yaml(self, agents: list[dict[str, Any]]) -> None:
        await asyncio.to_thread(self._sync_agents, agents)

    def _sync_agents(self, agents: list[dict[str, Any]]) -> None:
        now = int(time.time())
        with self._connect() as conn, conn:
            for a in agents:
                conn.execute(
                    """
                    INSERT INTO agents (slug, name, role, emoji, tmux_session, workspace_path,
                                        cli_default, model_default, capabilities, can_review,
                                        model_family, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(slug) DO UPDATE SET
                        name           = excluded.name,
                        role           = excluded.role,
                        emoji          = excluded.emoji,
                        tmux_session   = excluded.tmux_session,
                        workspace_path = excluded.workspace_path,
                        cli_default    = excluded.cli_default,
                        model_default  = excluded.model_default,
                        capabilities   = excluded.capabilities,
                        can_review     = excluded.can_review,
                        model_family   = excluded.model_family,
                        updated_at     = excluded.updated_at
                    """,
                    (
                        a["slug"],
                        a["name"],
                        a.get("role"),
                        a.get("emoji"),
                        a["tmux_session"],
                        a["workspace_path"],
                        a.get("cli_default", "claude_code"),
                        a["model_default"],
                        json.dumps(a.get("capabilities", []), ensure_ascii=False),
                        json.dumps(a.get("can_review", []), ensure_ascii=False),
                        a.get("model_family"),
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO agent_state (slug, instance_count)
                    VALUES (?, 0)
                    ON CONFLICT(slug) DO NOTHING
                    """,
                    (a["slug"],),
                )
                # `state_model` é escrito pelo `POST /{slug}/model` e sobrevive
                # à troca de família. Na Tara guardava `codex-gpt-5-6-sol`, id do
                # catálogo do CLI que ela deixou de usar — e enquanto ficava,
                # `_build_painel_contexto` caía nele sempre que a statusline do
                # CC faltasse, e o `/api/fleet` publicava o slug morto no card.
                # O que sai é o RESÍDUO, não o campo: em `codex-proxy` o painel
                # grava aqui a escolha que o boot exporta em `ANTHROPIC_MODEL`, e
                # essa é legítima. A régua de quem fica é o formato do rail.
                if a.get("model_family") == "codex-proxy":
                    guardado = conn.execute(
                        "SELECT model FROM agent_state WHERE slug = ? "
                        "AND COALESCE(motor_familia, 'codex-proxy') = 'codex-proxy'",
                        (a["slug"],),
                    ).fetchone()
                    if guardado and guardado[0] and not proxy_catalog.e_do_rail(guardado[0]):
                        conn.execute(
                            "UPDATE agent_state SET model = NULL WHERE slug = ?",
                            (a["slug"],),
                        )
                # Bootstrap do counter de human_id (prefix imutável após primeira gravação
                # pra não invalidar IDs já emitidos — DO NOTHING preserva o existente).
                conn.execute(
                    """
                    INSERT INTO human_id_counters (agent_slug, prefix, next_seq)
                    VALUES (?, ?, 1)
                    ON CONFLICT(agent_slug) DO NOTHING
                    """,
                    (a["slug"], derive_prefix(a["name"])),
                )

    async def list_agents(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_agents)

    def _list_agents(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT a.*, s.cli AS state_cli, s.model AS state_model,
                       s.current_task_id, s.last_seen, s.pane_excerpt,
                       s.executor_kind, s.status_line, s.active_task_label,
                       s.context_pct, s.session_started_at,
                       s.last_assistant_message, s.token_usage_json,
                       s.codex_reasoning_effort,
                       s.motor_familia, s.motor_esforco,
                       s.lifecycle_status, s.lifecycle_detail, s.lifecycle_event,
                       s.lifecycle_updated_at
                FROM agents a
                LEFT JOIN agent_state s ON s.slug = a.slug
                ORDER BY a.slug
                """
            )
            return [self._row_to_agent(row) for row in cur.fetchall()]

    async def get_agent(self, slug: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_agent, slug)

    def _get_agent(self, slug: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT a.*, s.cli AS state_cli, s.model AS state_model,
                       s.current_task_id, s.last_seen, s.pane_excerpt,
                       s.executor_kind, s.status_line, s.active_task_label,
                       s.context_pct, s.session_started_at,
                       s.last_assistant_message, s.token_usage_json,
                       s.codex_reasoning_effort,
                       s.motor_familia, s.motor_esforco,
                       s.lifecycle_status, s.lifecycle_detail, s.lifecycle_event,
                       s.lifecycle_updated_at
                FROM agents a
                LEFT JOIN agent_state s ON s.slug = a.slug
                WHERE a.slug = ?
                """,
                (slug,),
            )
            row = cur.fetchone()
            return self._row_to_agent(row) if row is not None else None

    @staticmethod
    def _row_to_agent(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["capabilities"] = json.loads(d["capabilities"] or "[]")
        d["can_review"] = json.loads(d["can_review"] or "[]")
        return d

    # ---------- agent_state ----------

    async def upsert_agent_state(
        self,
        slug: str,
        *,
        cli: str | None = None,
        model: str | None = None,
        current_task_id: str | None = None,
        jsonl_path: str | None = None,
        pane_excerpt: str | None = None,
    ) -> None:
        await asyncio.to_thread(
            self._upsert_agent_state,
            slug, cli, model, current_task_id, jsonl_path, pane_excerpt,
        )

    def _upsert_agent_state(
        self, slug, cli, model, current_task_id, jsonl_path, pane_excerpt
    ) -> None:
        # Pre-condição: linha existe (sync_agents_from_yaml garante no startup).
        # COALESCE(?, col): NULL passado mantém o valor atual. "" ou 0 são
        # valores explícitos e sobrescrevem (consistente com o código antigo
        # que filtrava por `is not None`).
        now = int(time.time())
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE agent_state SET
                    last_seen = ?,
                    cli = COALESCE(?, cli),
                    model = COALESCE(?, model),
                    current_task_id = COALESCE(?, current_task_id),
                    jsonl_path = COALESCE(?, jsonl_path),
                    pane_excerpt = COALESCE(?, pane_excerpt)
                WHERE slug = ?
                """,
                (now, cli, model, current_task_id, jsonl_path, pane_excerpt, slug),
            )

    async def update_agent_lifecycle(
        self,
        slug: str,
        *,
        status: str,
        detail: str | None,
        event: str,
    ) -> None:
        await asyncio.to_thread(
            self._update_agent_lifecycle,
            slug,
            status=status,
            detail=detail,
            event=event,
        )

    def _update_agent_lifecycle(
        self,
        slug: str,
        *,
        status: str,
        detail: str | None,
        event: str,
    ) -> None:
        now = int(time.time())
        clean_detail = detail.strip() if isinstance(detail, str) else None
        if clean_detail == "":
            clean_detail = None
        if clean_detail is not None and len(clean_detail) > 160:
            clean_detail = f"{clean_detail[:157]}..."
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE agent_state
                SET last_seen = ?,
                    lifecycle_status = ?,
                    lifecycle_detail = ?,
                    lifecycle_event = ?,
                    lifecycle_updated_at = ?
                WHERE slug = ?
                """,
                (now, status, clean_detail, event, now, slug),
            )

    async def clear_agent_lifecycle(self, slug: str) -> None:
        await asyncio.to_thread(self._clear_agent_lifecycle, slug)

    def _clear_agent_lifecycle(self, slug: str) -> None:
        """Apaga o microestado preso — usado pelo `/destrava` confirmado.

        NULL, não "ocioso": não houve evento novo que prove o estado real, só
        o gesto do Rica destravando o pane. NULL cai no fallback natural de
        `derive_agent_status` (ocioso quando o processo está presente), sem
        inventar um evento que nunca aconteceu — se o agente estiver
        trabalhando de verdade, o próximo evento real regrava em segundos.
        """
        with self._connect() as conn, conn:
            conn.execute(
                """
                UPDATE agent_state
                SET lifecycle_status = NULL,
                    lifecycle_detail = NULL,
                    lifecycle_event = NULL,
                    lifecycle_updated_at = NULL
                WHERE slug = ?
                """,
                (slug,),
            )

    async def update_agent_runtime_state(
        self,
        slug: str,
        **fields: Any,
    ) -> None:
        await asyncio.to_thread(self._update_agent_runtime_state, slug, **fields)

    def _update_agent_runtime_state(self, slug: str, **fields: Any) -> None:
        allowed = {
            "executor_kind",
            "status_line",
            "active_task_label",
            "context_pct",
            "session_started_at",
            "last_assistant_message",
            "token_usage_json",
            "codex_reasoning_effort",
            "motor_familia",
            "motor_esforco",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return

        if isinstance(updates.get("status_line"), str):
            updates["status_line"] = updates["status_line"].strip()[:280] or None
        if isinstance(updates.get("active_task_label"), str):
            updates["active_task_label"] = updates["active_task_label"].strip()[:280] or None
        if isinstance(updates.get("last_assistant_message"), str):
            updates["last_assistant_message"] = (
                updates["last_assistant_message"].strip()[:280] or None
            )

        now = int(time.time())
        assignments = ["last_seen = ?"]
        values: list[Any] = [now]
        for key, value in updates.items():
            assignments.append(f"{key} = ?")
            values.append(value)
        values.append(slug)

        with self._connect() as conn, conn:
            conn.execute(
                f"""
                UPDATE agent_state
                SET {", ".join(assignments)}
                WHERE slug = ?
                """,
                values,
            )

    # ---------- troca de motor ----------

    async def criar_troca_motor(
        self, slug: str, familia: str, modelo: str, esforco: str, force: bool,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._criar_troca_motor, slug, familia, modelo, esforco, force,
        )

    def _criar_troca_motor(self, slug, familia, modelo, esforco, force):
        op_id = str(uuid.uuid4())
        agora = int(time.time() * 1000)
        etapas = (
            "conferida", "turno_livre", "gravada", "desligado", "subindo", "confirmada",
        )
        passos = [
            {
                "nome": nome,
                "estado": "ok" if nome == "conferida" else "pendente",
                "detalhe": "Família, modelo e esforço conferidos." if nome == "conferida" else "",
                "timestamp": agora,
            }
            for nome in etapas
        ]
        with self._connect() as conn, conn:
            row = conn.execute(
                """
                INSERT INTO troca_motor (id, slug, familia, modelo, esforco, force, passos, criada_em)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(slug) WHERE encerrada_em IS NULL DO NOTHING
                RETURNING *
                """,
                (op_id, slug, familia, modelo, esforco, force, json.dumps(passos), agora),
            ).fetchone()
        return self._troca_motor_publica(row) if row else None

    @staticmethod
    def _troca_motor_publica(row: sqlite3.Row) -> dict[str, Any]:
        encerrada = row["encerrada_em"]
        passos = json.loads(row["passos"])
        return {
            "id": row["id"], "slug": row["slug"],
            "escolha": {
                "familia": row["familia"], "modelo": row["modelo"],
                "esforco": row["esforco"], "force": bool(row["force"]),
            },
            "estado": (
                "andando" if encerrada is None else
                "ok" if passos[-1]["estado"] == "ok" else "falhou"
            ),
            "tipo": row["tipo_confirmacao"],
            "passos": passos,
            "modelo_confirmado": row["modelo_confirmado"],
            "criada_em": row["criada_em"], "encerrada_em": encerrada,
        }

    async def troca_motor_atual(self, slug: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._troca_motor_atual, slug)

    def _troca_motor_atual(self, slug):
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM troca_motor WHERE slug = ?
                ORDER BY encerrada_em IS NULL DESC, criada_em DESC, rowid DESC LIMIT 1
                """,
                (slug,),
            ).fetchone()
        return self._troca_motor_publica(row) if row else None

    async def ultimos_modelos_por_familia(self, slug: str) -> dict[str, str]:
        return await asyncio.to_thread(self._ultimos_modelos_por_familia, slug)

    def _ultimos_modelos_por_familia(self, slug: str) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                WITH modelos AS (
                    SELECT familia, modelo_confirmado AS modelo, encerrada_em AS em,
                           0 AS saida, rowid AS ordem
                    FROM troca_motor
                    WHERE slug = :slug AND encerrada_em IS NOT NULL AND modelo_confirmado IS NOT NULL
                        AND json_extract(passos, '$[#-1].estado') = 'ok'
                    UNION ALL
                    SELECT familia, modelo, em, 1, 0
                    FROM agent_motor_ultimo_modelo WHERE slug = :slug
                ), recentes AS (
                    SELECT familia, modelo,
                           ROW_NUMBER() OVER (PARTITION BY familia ORDER BY em DESC, saida DESC, ordem DESC) AS posicao
                    FROM modelos
                )
                SELECT familia, modelo FROM recentes WHERE posicao = 1
                """,
                {"slug": slug},
            )
            return {row["familia"]: row["modelo"] for row in rows}

    async def passo_troca_motor(
        self, op_id: str, nome: str, estado: str, detalhe: str, *,
        aguardar: tuple[str, float, str | None] | None = None,
        modelo_de_saida: tuple[str, str] | None = None,
    ) -> None:
        await asyncio.to_thread(self._passo_troca_motor, op_id, nome, estado, detalhe, aguardar, modelo_de_saida)

    def _passo_troca_motor(self, op_id, nome, estado, detalhe, aguardar, modelo_de_saida=None):
        agora = int(time.time() * 1000)
        with self._connect() as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT * FROM troca_motor WHERE id = ? AND encerrada_em IS NULL", (op_id,),
            ).fetchone()
            if row is None:
                return
            passos = json.loads(row["passos"])
            passo = next(passo for passo in passos if passo["nome"] == nome)
            passo.update(estado=estado, detalhe=detalhe, timestamp=agora)
            if nome == "gravada" and estado == "ok":
                if modelo_de_saida is not None:
                    conn.execute(
                        """
                        INSERT INTO agent_motor_ultimo_modelo (slug, familia, modelo, em) VALUES (?, ?, ?, ?)
                        ON CONFLICT(slug, familia) DO UPDATE SET modelo = excluded.modelo, em = excluded.em
                        """,
                        (row["slug"], *modelo_de_saida, agora),
                    )
                proxy = row["familia"] == "codex-proxy"
                conn.execute(
                    """
                    INSERT INTO agent_state (slug, model, motor_familia, motor_esforco,
                                             codex_reasoning_effort)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(slug) DO UPDATE SET model = excluded.model,
                        motor_familia = excluded.motor_familia,
                        motor_esforco = excluded.motor_esforco,
                        codex_reasoning_effort = COALESCE(excluded.codex_reasoning_effort,
                                                          agent_state.codex_reasoning_effort)
                    """,
                    (
                        row["slug"], row["modelo"], row["familia"],
                        None if proxy else row["esforco"], row["esforco"] if proxy else None,
                    ),
                )
            encerrada = agora if estado == "falhou" or (nome == "confirmada" and estado == "ok") else None
            conn.execute(
                "UPDATE troca_motor SET passos = ?, encerrada_em = ? WHERE id = ?",
                (json.dumps(passos), encerrada, op_id),
            )
            if aguardar is not None:
                conn.execute(
                    """
                    UPDATE troca_motor
                    SET tipo_confirmacao = ?, prazo_confirmacao = ?, sessao_esperada = ?
                    WHERE id = ?
                    """,
                    (*aguardar, op_id),
                )

    async def registrar_relato_motor(
        self, slug: str, session_id: str | None, modelo: str, tipo: str, *,
        operacao_id: str | None = None, boot_identificado: bool = False,
        guardar: bool = False,
    ) -> str | None:
        return await asyncio.to_thread(
            self._registrar_relato_motor, slug, session_id, modelo, tipo,
            operacao_id, boot_identificado, guardar,
        )

    def _registrar_relato_motor(
        self, slug, session_id, modelo, tipo, operacao_id, boot_identificado, guardar,
    ):
        da_tela = tipo == "tela"
        with self._connect() as conn, conn:
            if guardar:
                conn.execute(
                    """
                    INSERT INTO agent_motor_relato (slug, session_id, modelo) VALUES (?, ?, ?)
                    ON CONFLICT(slug) DO UPDATE SET session_id = excluded.session_id,
                        modelo = excluded.modelo
                    """,
                    (slug, session_id, modelo),
                )
            row = conn.execute(
                """
                UPDATE troca_motor SET modelo_confirmado = ?
                WHERE slug = ? AND encerrada_em IS NULL AND modelo_confirmado IS NULL
                    AND tipo_confirmacao = ? AND prazo_confirmacao >= ?
                    AND (sessao_esperada IS NULL OR sessao_esperada = ?)
                    AND (? = 0 OR id = ?)
                RETURNING id
                """,
                (
                    modelo, slug, "quente" if da_tela else tipo, time.time(), session_id,
                    boot_identificado or da_tela, operacao_id,
                ),
            ).fetchone()
            return row["id"] if row else None

    async def ultimo_relato_motor(self, slug: str, session_id: str) -> str | None:
        return await asyncio.to_thread(self._ultimo_relato_motor, slug, session_id)

    def _ultimo_relato_motor(self, slug, session_id):
        with self._connect() as conn:
            row = conn.execute(
                "SELECT modelo FROM agent_motor_relato WHERE slug = ? AND session_id = ?",
                (slug, session_id),
            ).fetchone()
            return row["modelo"] if row else None

    async def encerrar_trocas_motor_interrompidas(self) -> None:
        await asyncio.to_thread(self._encerrar_trocas_motor_interrompidas)

    def _encerrar_trocas_motor_interrompidas(self):
        with self._connect() as conn:
            abertas = conn.execute(
                "SELECT id, passos FROM troca_motor WHERE encerrada_em IS NULL",
            ).fetchall()
        for row in abertas:
            passos = json.loads(row["passos"])
            atual = next(p for p in passos if p["estado"] != "ok")
            self._passo_troca_motor(
                row["id"], atual["nome"], "falhou", "A API foi interrompida durante a troca.", None,
            )

    async def set_ordem_da_tropa(self, slugs: list[str]) -> None:
        await asyncio.to_thread(self._set_ordem_da_tropa, slugs)

    def _set_ordem_da_tropa(self, slugs: list[str]) -> None:
        """Grava a lista inteira, 0..N-1, numa transação só.

        Reordenar é atômico por natureza: arrastar UMA linha muda a posição de
        todas as outras, e persistir só a que se moveu deixaria o resto sem
        número — estado misto que o front teria de desempatar contra a ordem
        ditada. Recebendo a lista completa, ou todo mundo tem posição ou
        ninguém tem.

        Não passa por ``_update_agent_runtime_state`` de propósito: aquele toca
        ``last_seen``, e arrastar a linha de um agente desligado não é sinal de
        vida dele.
        """
        with self._connect() as conn, conn:
            conn.executemany(
                "UPDATE agent_state SET ordem = ? WHERE slug = ?",
                [(posicao, slug) for posicao, slug in enumerate(slugs)],
            )

    # ---------- task_events ----------

    # ---------- message_origins ----------

    async def create_message_origin(
        self,
        *,
        agent_slug: str,
        executor_kind: str,
        expected_text: str,
        meta: dict[str, Any],
    ) -> str:
        """Persiste a origem antes de entregar texto a um executor externo.

        O executor (o pane tmux) não transporta campos próprios do cockpit no
        seu eco. O registro é a correlação durável entre o POST e essa
        mensagem futura; ``meta`` nunca é inferido do conteúdo ecoado.
        """
        return await asyncio.to_thread(
            self._create_message_origin,
            agent_slug,
            executor_kind,
            expected_text,
            meta,
        )

    def _create_message_origin(
        self,
        agent_slug: str,
        executor_kind: str,
        expected_text: str,
        meta: dict[str, Any],
    ) -> str:
        origin_id = str(uuid.uuid4())
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO message_origins
                    (id, agent_slug, executor_kind, expected_text, meta_json, created_at_ms)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    origin_id,
                    agent_slug,
                    executor_kind,
                    expected_text,
                    json.dumps(meta, ensure_ascii=False),
                    int(time.time() * 1000),
                ),
            )
        return origin_id

    async def discard_message_origin(self, origin_id: str) -> None:
        """Remove a origem se o executor recusou a entrega antes do eco."""
        await asyncio.to_thread(self._discard_message_origin, origin_id)

    def _discard_message_origin(self, origin_id: str) -> None:
        with self._connect() as conn, conn:
            conn.execute("DELETE FROM message_origins WHERE id = ?", (origin_id,))

    async def claim_message_origin(
        self,
        *,
        agent_slug: str,
        executor_kind: str,
        expected_text: str,
        message_key: str,
        observed_at_ms: int,
        via: str = "turno",
    ) -> dict[str, Any] | None:
        """Associa uma origem pendente ao eco externo, uma única vez.

        ``message_key`` torna a leitura idempotente: polling/replay devolve o
        mesmo meta já associado, sem depender de estado em memória.
        """
        return await asyncio.to_thread(
            self._claim_message_origin,
            agent_slug,
            executor_kind,
            expected_text,
            message_key,
            observed_at_ms,
            via,
        )

    def _claim_message_origin(
        self,
        agent_slug: str,
        executor_kind: str,
        expected_text: str,
        message_key: str,
        observed_at_ms: int,
        via: str = "turno",
    ) -> dict[str, Any] | None:
        with self._connect() as conn, conn:
            # Origem e recibo são uma só transação, inclusive em replay concorrente.
            conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute(
                """
                SELECT meta_json FROM message_origins
                WHERE agent_slug = ? AND executor_kind = ? AND message_key = ?
                """,
                (agent_slug, executor_kind, message_key),
            ).fetchone()
            if existing is not None:
                try:
                    value = json.loads(existing["meta_json"])
                except (TypeError, json.JSONDecodeError):
                    return None
                return value if isinstance(value, dict) else None

            oldest_match_ms = observed_at_ms - MESSAGE_ORIGIN_MATCH_WINDOW_MS
            conn.execute(
                """
                DELETE FROM message_origins
                WHERE agent_slug = ?
                  AND executor_kind = ?
                  AND message_key IS NULL
                  AND created_at_ms < ?
                """,
                (agent_slug, executor_kind, oldest_match_ms),
            )

            # Alguns rollouts carimbam segundos inteiros; +1 s acomoda essa
            # perda de precisão. O piso evita casar uma origem órfã antiga.
            pending = conn.execute(
                """
                SELECT id, expected_text, meta_json FROM message_origins
                WHERE agent_slug = ?
                  AND executor_kind = ?
                  AND message_key IS NULL
                  AND created_at_ms >= ?
                  AND created_at_ms <= ?
                ORDER BY created_at_ms ASC, rowid ASC
                """,
                (
                    agent_slug,
                    executor_kind,
                    oldest_match_ms,
                    observed_at_ms + 1000,
                ),
            ).fetchall()
            observed = _normalize_origin_text(expected_text)
            first_meta = None
            for origin in pending:
                expected = _normalize_origin_text(origin["expected_text"])
                # Texto curto ("ok") cabe dentro de qualquer fala seguinte:
                # só casa por igualdade, para não confirmar o que não entrou.
                if not expected or (
                    expected not in observed if len(expected) >= 12 else expected != observed
                ):
                    continue
                try:
                    meta = json.loads(origin["meta_json"])
                except (TypeError, json.JSONDecodeError):
                    continue
                if not isinstance(meta, dict):
                    continue
                # Um user pode conter várias entradas da fila. Cada ocorrência
                # só paga uma origem, mesmo que duas tenham o mesmo texto.
                observed = observed.replace(expected, "\x00", 1)
                key = message_key if first_meta is None else f"{message_key}:{origin['id']}"
                conn.execute(
                    "UPDATE message_origins SET message_key = ? WHERE id = ?",
                    (key, origin["id"]),
                )
                if first_meta is None:
                    first_meta = meta
                delivery_id = meta.get("delivery_id")
                if isinstance(delivery_id, str) and delivery_id:
                    conn.execute(
                        """INSERT INTO task_events (agent_slug, kind, payload, created_at)
                        VALUES (?, 'entrega.confirmada', ?, ?)""",
                        (agent_slug, json.dumps({
                            "agent_slug": agent_slug, "delivery_id": delivery_id, "via": via,
                        }, ensure_ascii=False), int(time.time())),
                    )
            return first_meta

    async def insert_task_event(
        self,
        kind: str,
        *,
        task_id: str | None = None,
        agent_slug: str | None = None,
        instance_id: str | None = None,
        payload: dict[str, Any] | None = None,
        raw_jsonl: str | None = None,
        content_hash: str | None = None,
    ) -> int | None:
        return await asyncio.to_thread(
            self._insert_task_event,
            kind, task_id, agent_slug, instance_id, payload, raw_jsonl, content_hash,
        )

    def _insert_task_event(
        self, kind, task_id, agent_slug, instance_id, payload, raw_jsonl, content_hash=None
    ) -> int | None:
        with self._connect() as conn, conn:
            if content_hash is not None:
                # INSERT OR IGNORE funciona com índice parcial UNIQUE WHERE content_hash IS NOT NULL.
                # Verifica via rowcount (0 = ignorado, nada inserido).
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO task_events
                        (task_id, agent_slug, instance_id, kind, payload, raw_jsonl, content_hash, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        agent_slug,
                        instance_id,
                        kind,
                        json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                        raw_jsonl,
                        content_hash,
                        int(time.time()),
                    ),
                )
                return cur.lastrowid if cur.rowcount > 0 else None
            else:
                cur = conn.execute(
                    """
                    INSERT INTO task_events
                        (task_id, agent_slug, instance_id, kind, payload, raw_jsonl, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        agent_slug,
                        instance_id,
                        kind,
                        json.dumps(payload, ensure_ascii=False) if payload is not None else None,
                        raw_jsonl,
                        int(time.time()),
                    ),
                )
                return cur.lastrowid

    # ---------- JSONL ----------

    async def load_jsonl_offsets(self) -> dict[str, tuple[int, int]]:
        def load():
            with self._connect() as conn:
                return {path: (inode, offset) for path, inode, offset in
                        conn.execute("SELECT path, inode, offset FROM jsonl_offsets")}
        return await asyncio.to_thread(load)

    async def save_jsonl_offsets(self, offsets: list[tuple[str, int, int]], *,
                                 slug: str | None = None, events=()) -> None:
        """O lote recuperado e seu cursor são uma só transação."""
        def save():
            with self._connect() as conn, conn:
                conn.executemany("""
                    INSERT INTO jsonl_offsets(path, inode, offset) VALUES (?, ?, ?)
                    ON CONFLICT(path) DO UPDATE SET inode=excluded.inode, offset=excluded.offset
                """, offsets)
                if events:
                    self._insert_jsonl_batch(conn, slug, events)
        await asyncio.to_thread(save)

    @staticmethod
    def _insert_jsonl_batch(conn, slug, events):
        """Verifica a identidade usada no backfill, uma consulta por sessão do lote."""
        known = set()
        identities = {}
        for payload, raw in events:
            identities.setdefault(payload.get("sessionId"), []).append(payload.get("uuid") or raw)
        for sid, keys in identities.items():
            rows = conn.execute("""
                SELECT kind, COALESCE(NULLIF(json_extract(payload, '$.uuid'), ''), raw_jsonl) AS identity
                FROM task_events WHERE agent_slug=? AND json_extract(payload, '$.sessionId') IS ?
                AND kind GLOB 'jsonl:*' AND identity IN (SELECT value FROM json_each(?))
            """, (slug, sid, json.dumps(keys, ensure_ascii=False)))
            known.update((sid, kind, identity) for kind, identity in rows)

        for payload, raw in events:
            kind = f"jsonl:{payload.get('type') or 'unknown'}"
            identity = (payload.get("sessionId"), kind, payload.get("uuid") or raw)
            if identity not in known:
                conn.execute("""INSERT INTO task_events
                    (agent_slug, kind, payload, raw_jsonl, created_at) VALUES (?, ?, ?, ?, ?)""",
                    (slug, kind, raw, raw_se_identidade(payload, raw), int(time.time())))
                known.add(identity)

    async def insert_jsonl_event_once(self, *, kind: str, agent_slug: str,
                                     payload: dict, raw_jsonl: str) -> int | None:
        return await asyncio.to_thread(self._insert_jsonl_event_once, kind, agent_slug, payload, raw_jsonl)

    def _insert_jsonl_event_once(self, kind, slug, payload, raw):
        import hashlib

        message_uuid = payload.get("uuid")
        identity = [payload.get("sessionId"), kind,
                    message_uuid if message_uuid else json.dumps(payload, sort_keys=True, ensure_ascii=False)]
        key = hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()
        with self._connect() as conn, conn:
            # A reserva e o evento são uma transação, inclusive entre watchers.
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM jsonl_imports WHERE agent_slug=? AND event_key=?", (slug, key)).fetchone():
                return None
            if message_uuid:
                existing = conn.execute("""SELECT id FROM task_events
                    WHERE agent_slug=? AND kind=? AND json_valid(payload)=1
                    AND json_extract(payload, '$.uuid')=?
                    AND json_extract(payload, '$.sessionId') IS ? LIMIT 1""",
                    (slug, kind, message_uuid, payload.get("sessionId"))).fetchone()
            else:
                existing = conn.execute("SELECT id FROM task_events WHERE agent_slug=? AND kind=? AND raw_jsonl=? LIMIT 1",
                                        (slug, kind, raw)).fetchone()
            event_id = existing["id"] if existing else conn.execute("""INSERT INTO task_events
                (agent_slug, kind, payload, raw_jsonl, created_at) VALUES (?, ?, ?, ?, ?)""",
                (slug, kind, json.dumps(payload, ensure_ascii=False), raw_se_identidade(payload, raw),
                 int(time.time()))).lastrowid
            conn.execute("INSERT INTO jsonl_imports VALUES (?, ?, ?)", (slug, key, event_id))
            return None if existing else event_id

    async def insert_ask_user_pending(
        self,
        *,
        request_id: str,
        agent_slug: str,
        questions: list[dict[str, Any]],
    ) -> int:
        return await asyncio.to_thread(
            self._insert_ask_user_pending,
            request_id,
            agent_slug,
            questions,
        )

    def _insert_ask_user_pending(
        self,
        request_id: str,
        agent_slug: str,
        questions: list[dict[str, Any]],
    ) -> int:
        with self._connect() as conn, conn:
            cur = conn.execute(
                """
                INSERT INTO ask_user_pending
                    (request_id, agent_slug, questions_json, status, created_at)
                VALUES (?, ?, ?, 'pending', ?)
                """,
                (
                    request_id,
                    agent_slug,
                    json.dumps(questions, ensure_ascii=False),
                    int(time.time()),
                ),
            )
            return int(cur.lastrowid)

    async def answer_ask_user_request(self, *, request_id: str, answers: list[str]) -> bool:
        return await asyncio.to_thread(self._answer_ask_user_request, request_id, answers)

    def _answer_ask_user_request(self, request_id: str, answers: list[str]) -> bool:
        with self._connect() as conn, conn:
            cur = conn.execute(
                """
                UPDATE ask_user_pending
                SET status = 'answered',
                    answers_json = ?,
                    answered_at = ?
                WHERE request_id = ? AND status = 'pending'
                """,
                (
                    json.dumps(answers, ensure_ascii=False),
                    int(time.time()),
                    request_id,
                ),
            )
            return cur.rowcount > 0

    async def mark_ask_user_timeout(self, request_id: str) -> bool:
        return await asyncio.to_thread(self._mark_ask_user_timeout, request_id)

    def _mark_ask_user_timeout(self, request_id: str) -> bool:
        with self._connect() as conn, conn:
            cur = conn.execute(
                """
                UPDATE ask_user_pending
                SET status = 'timeout'
                WHERE request_id = ? AND status = 'pending'
                """,
                (request_id,),
            )
            return cur.rowcount > 0

    async def find_task_id_by_human_id(self, human_id: str) -> str | None:
        return await asyncio.to_thread(self._find_task_id_by_human_id, human_id)

    def _find_task_id_by_human_id(self, human_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM tasks WHERE human_id = ? LIMIT 1",
                (human_id.strip().upper(),),
            ).fetchone()
            return row["id"] if row else None

    async def record_task_commit(
        self,
        *,
        task_id: str,
        sha: str,
        repo: str,
        message: str,
        author: str,
        committed_at: int,
    ) -> bool:
        """Idempotente — PK (task_id, sha). Retorna True se inseriu, False se já existia."""
        return await asyncio.to_thread(
            self._record_task_commit, task_id, sha, repo, message, author, committed_at
        )

    def _record_task_commit(
        self, task_id, sha, repo, message, author, committed_at,
    ) -> bool:
        with self._connect() as conn, conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO task_commits
                    (task_id, sha, repo, message, author, committed_at, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, sha, repo, message, author, committed_at, int(time.time())),
            )
            return cur.rowcount > 0

    async def list_task_commits(self, task_id: str) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_task_commits, task_id)

    def _list_task_commits(self, task_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT sha, repo, message, author, committed_at, created_at
                  FROM task_commits
                 WHERE task_id = ?
              ORDER BY committed_at ASC
                """,
                (task_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    async def record_review_action(
        self,
        task_id: str,
        action: str,
        reviewer: str,
        payload: dict[str, Any] | None,
        content_hash: str | None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._record_review_action,
            task_id,
            action,
            reviewer,
            payload,
            content_hash,
        )

    def _record_review_action(
        self,
        task_id: str,
        action: str,
        reviewer: str,
        payload: dict[str, Any] | None,
        content_hash: str | None,
    ) -> dict[str, Any] | None:
        action_key = action.strip().lower()
        if action_key not in REVIEW_ACTIONS:
            raise ValueError(f"review action invalida: {action!r}")
        event_kind, next_status = REVIEW_ACTIONS[action_key]
        now = int(time.time())
        event_payload = dict(payload or {})
        event_payload.update(
            {
                "action": action_key,
                "reviewer": reviewer,
                "to_status": next_status,
            }
        )

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                task_row = conn.execute(
                    "SELECT * FROM tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if task_row is None:
                    conn.rollback()
                    return None
                task = dict(task_row)
                event_payload["from_status"] = task["status"]

                # task_events.agent_slug é FK pra agents(slug). Reviewer humano (Rica)
                # ou slug não-registrado vai pro payload, agent_slug fica NULL.
                agent_exists = conn.execute(
                    "SELECT 1 FROM agents WHERE slug = ?",
                    (reviewer,),
                ).fetchone()
                event_agent_slug = reviewer if agent_exists else None

                if content_hash is not None:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO task_events
                            (task_id, agent_slug, instance_id, kind, payload, content_hash, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            task_id,
                            event_agent_slug,
                            task.get("instance_id"),
                            event_kind,
                            json.dumps(event_payload, ensure_ascii=False),
                            content_hash,
                            now,
                        ),
                    )
                    if cur.rowcount == 0:
                        conn.rollback()
                        return None
                    event_id = cur.lastrowid
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO task_events
                            (task_id, agent_slug, instance_id, kind, payload, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            task_id,
                            event_agent_slug,
                            task.get("instance_id"),
                            event_kind,
                            json.dumps(event_payload, ensure_ascii=False),
                            now,
                        ),
                    )
                    event_id = cur.lastrowid

                if next_status == "done":
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = 'done', completed_at = ?
                        WHERE id = ?
                        """,
                        (now, task_id),
                    )
                    self._close_open_runs_for_status(
                        conn, task_id=task_id, task_status="done", ended_at=now,
                    )
                    conn.execute(
                        """
                        UPDATE agent_state
                        SET current_task_id = NULL, last_seen = ?
                        WHERE slug = ? AND current_task_id = ?
                        """,
                        (now, task["assignee"], task_id),
                    )
                elif next_status == "running":
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = 'running',
                            started_at = COALESCE(started_at, ?),
                            completed_at = NULL
                        WHERE id = ?
                        """,
                        (now, task_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = 'ready',
                            instance_id = NULL,
                            completed_at = NULL
                        WHERE id = ?
                        """,
                        (task_id,),
                    )
                    conn.execute(
                        """
                        UPDATE agent_state
                        SET current_task_id = NULL, last_seen = ?
                        WHERE slug = ? AND current_task_id = ?
                        """,
                        (now, task["assignee"], task_id),
                    )

                updated = self._get_task_from_conn(conn, task_id)
                conn.commit()
                return {
                    "event_id": event_id,
                    "task": updated,
                    "payload": event_payload,
                }
            except Exception:
                conn.rollback()
                raise

    async def record_checkpoint(
        self,
        *,
        task_id: str,
        agent_slug: str | None,
        state: str,
        summary: str | None = None,
        files_changed: str | None = None,
        next_step: str | None = None,
        handoff_to: str | None = None,
        content_hash: str | None = None,
        source: str = "unknown",
    ) -> dict[str, Any] | None:
        """Grava um checkpoint de agente e transita o status da task.

        Retorna None se o checkpoint já foi gravado (idempotência via content_hash).
        """
        return await asyncio.to_thread(
            self._record_checkpoint,
            task_id=task_id,
            agent_slug=agent_slug,
            state=state,
            summary=summary,
            files_changed=files_changed,
            next_step=next_step,
            handoff_to=handoff_to,
            content_hash=content_hash,
            source=source,
        )

    def _record_checkpoint(
        self,
        *,
        task_id: str,
        agent_slug: str | None,
        state: str,
        summary: str | None,
        files_changed: str | None,
        next_step: str | None,
        handoff_to: str | None,
        content_hash: str | None,
        source: str,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        payload = {
            "state": state,
            "summary": summary,
            "files_changed": files_changed,
            "next_step": next_step,
            "handoff_to": handoff_to,
            "source": source,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Inserção idempotente via INSERT OR IGNORE (funciona com índice parcial)
                if content_hash is not None:
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO task_events
                            (task_id, agent_slug, kind, payload, content_hash, created_at)
                        VALUES (?, ?, 'checkpoint', ?, ?, ?)
                        """,
                        (
                            task_id,
                            agent_slug,
                            json.dumps(payload, ensure_ascii=False),
                            content_hash,
                            now,
                        ),
                    )
                    if cur.rowcount == 0:
                        conn.rollback()
                        return None  # duplicata — já processado
                    event_id = cur.lastrowid
                else:
                    cur = conn.execute(
                        """
                        INSERT INTO task_events
                            (task_id, agent_slug, kind, payload, created_at)
                        VALUES (?, ?, 'checkpoint', ?, ?)
                        """,
                        (
                            task_id,
                            agent_slug,
                            json.dumps(payload, ensure_ascii=False),
                            now,
                        ),
                    )
                    event_id = cur.lastrowid

                # Busca task atual pra validar que existe e está running
                task_row = conn.execute(
                    "SELECT id, status, assignee FROM tasks WHERE id = ?",
                    (task_id,),
                ).fetchone()
                if task_row is None:
                    conn.rollback()
                    return None

                task_status = task_row["status"]

                # Atualiza heartbeat do run ativo (se existir)
                conn.execute(
                    """
                    UPDATE task_runs
                    SET last_heartbeat = ?
                    WHERE task_id = ? AND status = 'running' AND ended_at IS NULL
                    """,
                    (now, task_id),
                )

                new_task_status: str | None = None
                if state == "DONE" and task_status not in ("done", "blocked"):
                    new_task_status = "review"
                    conn.execute(
                        "UPDATE tasks SET status = 'review', completed_at = ? WHERE id = ?",
                        (now, task_id),
                    )
                    conn.execute(
                        """
                        UPDATE task_runs
                        SET status = 'done', ended_at = ?, outcome = 'completed'
                        WHERE task_id = ? AND status = 'running' AND ended_at IS NULL
                        """,
                        (now, task_id),
                    )
                elif state in ("BLOCKED", "NEEDS_INPUT") and task_status not in ("blocked", "done", "review"):
                    new_task_status = "blocked"
                    conn.execute(
                        "UPDATE tasks SET status = 'blocked' WHERE id = ?",
                        (task_id,),
                    )
                    conn.execute(
                        """
                        UPDATE task_runs
                        SET status = 'blocked', ended_at = ?, outcome = ?
                        WHERE task_id = ? AND status = 'running' AND ended_at IS NULL
                        """,
                        (now, state.lower(), task_id),
                    )
                elif state == "HANDOFF" and task_status not in ("blocked", "done", "review"):
                    # Handoff: task pai fica blocked (aguarda filho completar)
                    new_task_status = "blocked"
                    conn.execute(
                        "UPDATE tasks SET status = 'blocked' WHERE id = ?",
                        (task_id,),
                    )
                    conn.execute(
                        """
                        UPDATE task_runs
                        SET status = 'blocked', ended_at = ?, outcome = 'handoff_pending'
                        WHERE task_id = ? AND status = 'running' AND ended_at IS NULL
                        """,
                        (now, task_id),
                    )
                # IN_PROGRESS: só heartbeat, sem transição de status

                conn.commit()
                return {
                    "event_id": event_id,
                    "task_id": task_id,
                    "state": state,
                    "new_task_status": new_task_status or task_status,
                }
            except Exception:
                conn.rollback()
                raise

    async def list_events_after(
        self, after_id: int, limit: int = 200, *, atividade: bool = False,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_events_after, after_id, limit, atividade)

    def _list_events_after(self, after_id: int, limit: int, atividade: bool) -> list[dict[str, Any]]:
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT id, task_id, agent_slug, instance_id, kind, payload, created_at
                FROM task_events
                WHERE id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (after_id, limit),
            )
            result: list[dict[str, Any]] = []
            # Projeta linha a linha na thread de leitura para não acumular
            # até 200 resultados de ferramenta no lote da frota.
            for row in cur:
                d = dict(row)
                if d.get("payload"):
                    try:
                        d["payload"] = json.loads(d["payload"])
                    except json.JSONDecodeError:
                        pass  # mantém payload cru se DB estiver corrompido
                result.append(projeta_atividade(d) if atividade else d)
            return result

    async def latest_jsonl_session_id(self, agent_slug: str) -> str | None:
        return await asyncio.to_thread(self._latest_jsonl_session_id, agent_slug)

    def _latest_jsonl_session_id(self, agent_slug: str) -> str | None:
        kind_placeholders = ", ".join("?" for _ in _JSONL_MESSAGE_KINDS)
        with self._connect() as conn:
            row = conn.execute(
                f"""
                SELECT json_extract(payload, '$.sessionId') AS session_id
                FROM task_events
                WHERE agent_slug = ?
                  AND kind IN ({kind_placeholders})
                  AND json_valid(payload) = 1
                  AND json_extract(payload, '$.uuid') IS NOT NULL
                  AND json_extract(payload, '$.sessionId') IS NOT NULL
                  AND (
                    json_extract(payload, '$.isSidechain') IS NULL
                    OR json_extract(payload, '$.isSidechain') != 1
                  )
                ORDER BY id DESC
                LIMIT 1
                """,
                (agent_slug, *_JSONL_MESSAGE_KINDS),
            ).fetchone()
            return row["session_id"] if row is not None else None

    async def conversa_meta_do_agente(self, agent_slug: str) -> dict[str, dict[str, Any]]:
        return await asyncio.to_thread(self._conversa_meta_do_agente, agent_slug)

    def _conversa_meta_do_agente(self, agent_slug: str) -> dict[str, dict[str, Any]]:
        """`session_id → linha da conversa_meta` do agente, para a lista de conversas."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM conversa_meta WHERE slug = ?", (agent_slug,)
            ).fetchall()
            return {row["session_id"]: dict(row) for row in rows}

    async def marcar_estrela(self, agent_slug: str, session_id: str, valor: bool) -> None:
        await asyncio.to_thread(self._marcar_estrela, agent_slug, session_id, valor)

    def _marcar_estrela(self, agent_slug: str, session_id: str, valor: bool) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_meta (slug, session_id, estrela) VALUES (?, ?, ?)
                ON CONFLICT(slug, session_id) DO UPDATE SET estrela = excluded.estrela
                """,
                (agent_slug, session_id, int(valor)),
            )

    async def estacionar_conversa(
        self, agent_slug: str, session_id: str, titulo: str | None, nota: str | None, em_ms: int
    ) -> None:
        await asyncio.to_thread(
            self._estacionar_conversa, agent_slug, session_id, titulo, nota, em_ms
        )

    def _estacionar_conversa(
        self, agent_slug: str, session_id: str, titulo: str | None, nota: str | None, em_ms: int
    ) -> None:
        """Grava título e nota; a ⭐ e a `retomada_em` de antes ficam como estavam."""
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_meta (slug, session_id, titulo, nota, estacionada_em)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(slug, session_id) DO UPDATE SET
                    titulo = excluded.titulo,
                    nota = excluded.nota,
                    estacionada_em = excluded.estacionada_em
                """,
                (agent_slug, session_id, titulo, nota, em_ms),
            )

    async def anotar_conversa(
        self, agent_slug: str, session_id: str, titulo: str, nota: str, estacionada_em: int
    ) -> bool:
        return await asyncio.to_thread(
            self._anotar_conversa, agent_slug, session_id, titulo, nota, estacionada_em
        )

    def _anotar_conversa(
        self, agent_slug: str, session_id: str, titulo: str, nota: str, estacionada_em: int
    ) -> bool:
        """Nota que chegou depois da troca; `False` se a conversa foi estacionada de novo.

        O nome dado pelo Rica mora em `renomeada` e não é tocado.
        """
        with self._connect() as conn, conn:
            cur = conn.execute(
                "UPDATE conversa_meta SET titulo = ?, nota = ? "
                "WHERE slug = ? AND session_id = ? AND estacionada_em = ?",
                (titulo, nota, agent_slug, session_id, estacionada_em),
            )
            return cur.rowcount > 0

    async def desfazer_estacionamento(
        self, agent_slug: str, session_id: str, carimbo: int,
        titulo: str | None, nota: str | None, estacionada_em: int | None,
    ) -> None:
        await asyncio.to_thread(
            self._desfazer_estacionamento,
            agent_slug, session_id, carimbo, titulo, nota, estacionada_em,
        )

    def _desfazer_estacionamento(
        self, agent_slug: str, session_id: str, carimbo: int,
        titulo: str | None, nota: str | None, estacionada_em: int | None,
    ) -> None:
        """A troca não saiu: volta ao que era, se ninguém estacionou depois do `carimbo`."""
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE conversa_meta SET titulo = ?, nota = ?, estacionada_em = ? "
                "WHERE slug = ? AND session_id = ? AND estacionada_em = ?",
                (titulo, nota, estacionada_em, agent_slug, session_id, carimbo),
            )

    async def marcar_retomada(
        self, agent_slug: str, session_id: str, em_ms: int, atividade_ms: int | None = None
    ) -> None:
        await asyncio.to_thread(
            self._marcar_retomada, agent_slug, session_id, em_ms, atividade_ms
        )

    def _marcar_retomada(
        self, agent_slug: str, session_id: str, em_ms: int, atividade_ms: int | None
    ) -> None:
        """Grava a `retomada_em` e a última atividade de antes dela; o resto fica."""
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_meta (slug, session_id, retomada_em, atividade_em)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(slug, session_id) DO UPDATE SET
                    retomada_em = excluded.retomada_em, atividade_em = excluded.atividade_em
                """,
                (agent_slug, session_id, em_ms, atividade_ms),
            )

    async def consumir_retomada(
        self, agent_slug: str, session_id: str, agora_ms: int, validade_ms: int
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._consumir_retomada, agent_slug, session_id, agora_ms, validade_ms
        )

    def _consumir_retomada(
        self, agent_slug: str, session_id: str, agora_ms: int, validade_ms: int
    ) -> dict[str, Any] | None:
        """A retomada pelo cockpit que ainda vale para o briefing, gasta numa vez só.

        Vale se é de até `validade_ms` atrás e nenhum briefing saiu depois dela.
        O `UPDATE` condicional é a trava: duas largadas juntas, uma leva.
        """
        with self._connect() as conn, conn:
            feito = conn.execute(
                """
                UPDATE conversa_meta SET briefing_em = ?
                WHERE slug = ? AND session_id = ? AND retomada_em >= ?
                  AND (briefing_em IS NULL OR briefing_em < retomada_em)
                """,
                (agora_ms, agent_slug, session_id, agora_ms - validade_ms),
            )
            if feito.rowcount != 1:
                return None
            linha = conn.execute(
                "SELECT retomada_em, atividade_em FROM conversa_meta "
                "WHERE slug = ? AND session_id = ?",
                (agent_slug, session_id),
            ).fetchone()
            return dict(linha) if linha else None

    async def marcar_concluida(self, agent_slug: str, session_id: str, valor: bool) -> None:
        await asyncio.to_thread(self._marcar_concluida, agent_slug, session_id, valor)

    def _marcar_concluida(self, agent_slug: str, session_id: str, valor: bool) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_meta (slug, session_id, concluida) VALUES (?, ?, ?)
                ON CONFLICT(slug, session_id) DO UPDATE SET concluida = excluded.concluida
                """,
                (agent_slug, session_id, int(valor)),
            )

    async def renomear_conversa(
        self, agent_slug: str, session_id: str, titulo: str | None
    ) -> None:
        await asyncio.to_thread(self._renomear_conversa, agent_slug, session_id, titulo)

    def _renomear_conversa(self, agent_slug: str, session_id: str, titulo: str | None) -> None:
        """Grava o título do Rica; `None` apaga e a lista volta à ordem de queda."""
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_meta (slug, session_id, renomeada) VALUES (?, ?, ?)
                ON CONFLICT(slug, session_id) DO UPDATE SET renomeada = excluded.renomeada
                """,
                (agent_slug, session_id, titulo),
            )

    async def gravar_anterior(self, agent_slug: str, session_id: str, em_ms: int) -> None:
        await asyncio.to_thread(self._gravar_anterior, agent_slug, session_id, em_ms)

    def _gravar_anterior(self, agent_slug: str, session_id: str, em_ms: int) -> None:
        with self._connect() as conn, conn:
            conn.execute(
                """
                INSERT INTO conversa_anterior (slug, session_id, deixada_em) VALUES (?, ?, ?)
                ON CONFLICT(slug) DO UPDATE SET
                    session_id = excluded.session_id, deixada_em = excluded.deixada_em
                """,
                (agent_slug, session_id, em_ms),
            )

    async def anterior_do_agente(self, agent_slug: str) -> str | None:
        anterior = await self.anterior_com_data(agent_slug)
        return anterior[0] if anterior is not None else None

    async def anterior_com_data(self, agent_slug: str) -> tuple[str, int] | None:
        return await asyncio.to_thread(self._anterior_com_data, agent_slug)

    def _anterior_com_data(self, agent_slug: str) -> tuple[str, int] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT session_id, deixada_em FROM conversa_anterior WHERE slug = ?", (agent_slug,)
            ).fetchone()
            return (row["session_id"], row["deixada_em"]) if row is not None else None

    async def apagar_conversa_meta(self, agent_slug: str, session_id: str) -> None:
        await asyncio.to_thread(self._apagar_conversa_meta, agent_slug, session_id)

    def _apagar_conversa_meta(self, agent_slug: str, session_id: str) -> None:
        """Esquece a conversa excluída — a meta e, se era ela, a anterior da linha."""
        with self._connect() as conn, conn:
            conn.execute(
                "DELETE FROM conversa_meta WHERE slug = ? AND session_id = ?",
                (agent_slug, session_id),
            )
            conn.execute(
                "DELETE FROM conversa_anterior WHERE slug = ? AND session_id = ?",
                (agent_slug, session_id),
            )

    async def recent_jsonl_session_ids(self, agent_slug: str, limit: int = 8) -> list[str]:
        return await asyncio.to_thread(self._recent_jsonl_session_ids, agent_slug, limit)

    def _recent_jsonl_session_ids(self, agent_slug: str, limit: int = 8) -> list[str]:
        """SessionIds recentes do agente, do mais ao menos recente (por último evento).

        Mesmos filtros do `_latest_jsonl_session_id`. Usado pra fallback do
        cc-status: quando a sessão mais nova não tem arquivo no /tmp (sessão
        curta/headless), o painel anda pra trás até achar uma que tenha.
        """
        kind_placeholders = ", ".join("?" for _ in _JSONL_MESSAGE_KINDS)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT session_id, MAX(last_id) AS last_id
                FROM (
                    SELECT json_extract(payload, '$.sessionId') AS session_id,
                           id AS last_id
                    FROM task_events
                    WHERE agent_slug = ?
                      AND kind IN ({kind_placeholders})
                      AND json_valid(payload) = 1
                      AND json_extract(payload, '$.uuid') IS NOT NULL
                      AND json_extract(payload, '$.sessionId') IS NOT NULL
                      AND (
                        json_extract(payload, '$.isSidechain') IS NULL
                        OR json_extract(payload, '$.isSidechain') != 1
                      )
                    ORDER BY id DESC
                    LIMIT {_RECENT_SESSION_SCAN_WINDOW}
                )
                GROUP BY session_id
                ORDER BY last_id DESC
                LIMIT ?
                """,
                (agent_slug, *_JSONL_MESSAGE_KINDS, limit),
            ).fetchall()
            return [row["session_id"] for row in rows]

    async def latest_rewind_id(self, agent_slug: str, session_id: str | None) -> int | None:
        """Revisão durável do feed. Busca só nos rewinds, inclusive se a cauda ficou vazia."""
        def read():
            with self._connect() as conn:
                return conn.execute("""
                    SELECT MAX(id) FROM task_events INDEXED BY idx_events_kind
                    WHERE kind = 'cockpit:rewind' AND agent_slug = ?
                      AND (? IS NULL OR json_extract(payload, '$.sessionId') = ?)
                      AND json_extract(payload, '$.acao') IS NOT 'codigo'
                """, (agent_slug, session_id, session_id)).fetchone()[0]
        return await asyncio.to_thread(read)

    async def rewind_hidden_uuids(self, agent_slug: str, session_id: str | None) -> set[str]:
        return await asyncio.to_thread(self._rewind_hidden_uuids, agent_slug, session_id)

    def _rewind_hidden_uuids(self, agent_slug: str, session_id: str | None) -> set[str]:
        """Máscara durável: o CC só persiste o ramo novo no próximo prompt.

        Mantém o histórico bruto para auditoria, inclusive se o watcher importar
        mensagens antigas depois do rewind. UUIDs novos continuam visíveis.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT payload FROM task_events WHERE agent_slug = ? AND kind = 'cockpit:rewind'",
                (agent_slug,),
            ).fetchall()
        ocultos: set[str] = set()
        for row in rows:
            payload = json.loads(row["payload"])
            if session_id is None or payload.get("sessionId") == session_id:
                ocultos.update(payload.get("ocultos", []))
        return ocultos

    async def list_jsonl_message_events(
        self,
        agent_slug: str,
        *,
        session_id: str | None,
        since_id: int,
        limit: int,
        newest_first: bool = False,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self._list_jsonl_message_events,
            agent_slug,
            session_id,
            since_id,
            limit,
            newest_first,
            before_id,
        )

    def _list_jsonl_message_events(
        self,
        agent_slug: str,
        session_id: str | None,
        since_id: int,
        limit: int,
        newest_first: bool = False,
        before_id: int | None = None,
    ) -> list[dict[str, Any]]:
        kind_placeholders = ", ".join("?" for _ in _JSONL_MESSAGE_KINDS)
        clauses = [
            "agent_slug = ?",
            "("
            f"(kind IN ({kind_placeholders}) AND ("
            "json_valid(payload) = 0 "
            "OR (json_valid(payload) = 1 AND json_extract(payload, '$.uuid') IS NOT NULL)"
            ")) "
            "OR ("
            "kind = ? "
            "AND json_valid(payload) = 1 "
            "AND json_extract(payload, '$.type') = 'queue-operation' "
            "AND json_extract(payload, '$.operation') = 'enqueue'"
            ")"
            "OR ("
            "kind = 'jsonl:system' "
            "AND json_valid(payload) = 1 "
            "AND json_extract(payload, '$.type') = 'system' "
            "AND json_extract(payload, '$.subtype') = 'turn_duration' "
            "AND json_extract(payload, '$.uuid') IS NOT NULL "
            "AND json_type(payload, '$.durationMs') IN ('integer', 'real') "
            "AND COALESCE(json_extract(payload, '$.isSidechain'), 0) = 0"
            ")"
            ")",
            "id > ?",
        ]
        params: list[Any] = [
            agent_slug,
            *_JSONL_MESSAGE_KINDS,
            _JSONL_QUEUE_OPERATION_KIND,
            since_id,
        ]
        if session_id is not None:
            clauses.append(
                "json_valid(payload) = 1 AND json_extract(payload, '$.sessionId') = ?"
            )
            params.append(session_id)
        ocultos = self._rewind_hidden_uuids(agent_slug, session_id)
        if ocultos:
            clauses.append(
                "COALESCE(json_extract(payload, '$.uuid'), '') NOT IN "
                "(SELECT value FROM json_each(?))"
            )
            params.append(json.dumps(sorted(ocultos)))
        where = " AND ".join(clauses)
        cursor = ""
        ordering = f"id {'DESC' if newest_first else 'ASC'}"
        if newest_first and since_id == 0:
            hora = ("COALESCE(CASE WHEN json_valid(payload) THEN "
                    "julianday(json_extract(payload, '$.timestamp')) END, "
                    "2440587.5 + created_at / 86400.0)")
            ordering = f"{hora} DESC, id DESC"
            if before_id is None:
                # Mesmo um id alto fora da cauda entra no cursor do live.
                cursor = f", (SELECT MAX(id) FROM task_events WHERE {where}) AS replay_cursor"
                params = params + params
            else:
                # O watcher pode recuperar mensagens antigas com ids altos.
                # O id identifica a borda na sessão, o par (hora, id) a ordena.
                borda = f"SELECT {hora}, id FROM task_events WHERE id = ? AND {where}"
                where += f" AND ({hora}, id) < ({borda})"
                params = [*params, before_id, *params]
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, task_id, agent_slug, instance_id, kind, payload, created_at {cursor}
                FROM task_events
                WHERE {where}
                ORDER BY {ordering}
                LIMIT ?
                """,
                params,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                if d.get("payload"):
                    try:
                        d["payload"] = json.loads(d["payload"])
                    except json.JSONDecodeError:
                        logger.warning("payload JSON inválido em task_events.id=%s", row["id"])
                        continue
                result.append(d)
            # A cauda inicial é cronológica mesmo se a recuperação inverteu ids.
            # A paginação por since_id segue em ordem de transporte.
            if newest_first:
                result.reverse()
            return result

    async def max_event_id(self) -> int:
        return await asyncio.to_thread(self._max_event_id)

    def _max_event_id(self) -> int:
        with self._connect() as conn:
            return conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM task_events"
            ).fetchone()[0]

    async def list_events_latest(
        self, limit: int = 50, before_id: int | None = None
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_events_latest, limit, before_id)

    def _list_events_latest(
        self, limit: int, before_id: int | None
    ) -> list[dict[str, Any]]:
        base_sql = (
            "SELECT id, task_id, agent_slug, instance_id, kind, payload, created_at "
            "FROM task_events"
        )
        if before_id is None:
            sql = f"{base_sql} ORDER BY id DESC LIMIT ?"
            params: tuple[Any, ...] = (limit,)
        else:
            sql = f"{base_sql} WHERE id < ? ORDER BY id DESC LIMIT ?"
            params = (before_id, limit)

        with self._connect() as conn:
            result: list[dict[str, Any]] = []
            for row in conn.execute(sql, params).fetchall():
                d = dict(row)
                if d.get("payload"):
                    try:
                        d["payload"] = json.loads(d["payload"])
                    except json.JSONDecodeError:
                        pass
                result.append(d)
            return result

    async def list_review_events(
        self,
        reviewer_slug: str | None = None,
        limit: int = 100,
        since_id: int | None = None,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(
            self._list_review_events,
            reviewer_slug,
            limit,
            since_id,
        )

    def _list_review_events(
        self,
        reviewer_slug: str | None,
        limit: int,
        since_id: int | None,
    ) -> list[dict[str, Any]]:
        clauses = [
            "e.kind IN ('review.accepted', 'review.rejected', 'review.requeued')",
        ]
        params: list[Any] = []
        if reviewer_slug:
            clauses.append(
                "(e.agent_slug = ? OR t.reviewer_assignee = ? "
                "OR json_extract(e.payload, '$.reviewer') = ?)"
            )
            params.extend([reviewer_slug, reviewer_slug, reviewer_slug])
        if since_id is not None:
            clauses.append("e.id > ?")
            params.append(since_id)
        params.append(limit)

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT e.id, e.task_id, e.agent_slug, e.instance_id, e.kind,
                       e.payload, e.created_at,
                       t.human_id, t.title, t.status, t.assignee,
                       t.reviewer_assignee, t.review_mode, t.tags
                FROM task_events e
                LEFT JOIN tasks t ON t.id = e.task_id
                WHERE {" AND ".join(clauses)}
                ORDER BY e.id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
            result: list[dict[str, Any]] = []
            for row in rows:
                d = dict(row)
                for key in ("payload", "tags"):
                    if d.get(key):
                        try:
                            d[key] = json.loads(d[key])
                        except json.JSONDecodeError:
                            pass
                result.append(d)
            return result

    # ---------- tasks ----------

    TASK_STATUSES = {"backlog", "ready", "running", "review", "blocked", "done"}
    TASK_UPDATABLE_COLUMNS = {
        "title", "body", "assignee", "instance_id",
        "skill_hint", "status", "priority",
    }

    async def create_task_handoff(
        self,
        *,
        parent_id: str,
        child_id: str,
        to_agent: str,
        note: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._create_task_handoff,
            parent_id=parent_id,
            child_id=child_id,
            to_agent=to_agent,
            note=note,
            idempotency_key=idempotency_key,
        )

    def _create_task_handoff(
        self, *, parent_id, child_id, to_agent, note, idempotency_key
    ) -> dict[str, Any] | None:
        now = int(time.time())
        clean_note = note.strip() if isinstance(note, str) else None
        with self._connect() as conn, conn:
            if idempotency_key:
                existing = self._handoff_by_idempotency_key(conn, idempotency_key)
                if existing is not None:
                    return {
                        "idempotency_collision": True,
                        "existing": {
                            "parent_id": existing["link_parent_id"],
                            "child_id": existing["id"],
                        },
                    }

            parent_row = conn.execute(
                "SELECT * FROM tasks WHERE id = ?",
                (parent_id,),
            ).fetchone()
            if parent_row is None:
                return None

            parent = dict(parent_row)
            child_title = f"↳ {clean_note or parent['title']}"
            child_human_id = self._next_human_id(conn, to_agent)

            # MAX_HOPS: filho herda parent.max_hops - 1. Se chegar em 0, bloqueia.
            parent_hops = parent.get("max_hops") if parent.get("max_hops") is not None else 5
            child_hops = max(0, int(parent_hops) - 1)
            child_status = "blocked" if child_hops == 0 else "ready"

            conn.execute(
                """
                INSERT INTO tasks (id, human_id, title, body, assignee, origin_agent,
                                   status, priority, created_at, idempotency_key,
                                   heartbeat_timeout_seconds, max_hops)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    child_id,
                    child_human_id,
                    child_title,
                    clean_note,
                    to_agent,
                    parent["assignee"],
                    child_status,
                    parent["priority"],
                    now,
                    idempotency_key,
                    parent.get("heartbeat_timeout_seconds") or 900,
                    child_hops,
                ),
            )
            conn.execute(
                """
                INSERT INTO task_links (parent_id, child_id, link_kind, created_at)
                VALUES (?, ?, 'handoff', ?)
                """,
                (parent_id, child_id, now),
            )
            payload = {
                "parent": parent_id,
                "child": child_id,
                "from": parent["assignee"],
                "to": to_agent,
                "note": clean_note,
                "child_max_hops": child_hops,
            }
            cur = conn.execute(
                """
                INSERT INTO task_events (task_id, agent_slug, kind, payload, created_at)
                VALUES (?, ?, 'handoff', ?, ?)
                """,
                (
                    parent_id,
                    parent["assignee"],
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            if child_hops == 0:
                # Filho bloqueado imediatamente por hop_limit
                conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent_slug, kind, payload, created_at)
                    VALUES (?, ?, 'hop_limit', ?, ?)
                    """,
                    (
                        child_id,
                        to_agent,
                        json.dumps({"reason": "hop_limit", "parent": parent_id}, ensure_ascii=False),
                        now,
                    ),
                )
            child = self._get_task_from_conn(conn, child_id)
            assert child is not None
            return {
                "idempotency_collision": False,
                "parent": parent,
                "child": child,
                "event_id": cur.lastrowid,
                "payload": payload,
                "hop_limit_blocked": child_hops == 0,
            }

    def _handoff_by_idempotency_key(
        self, conn: sqlite3.Connection, key: str
    ) -> dict[str, Any] | None:
        row = conn.execute(
            "SELECT t.*, l.parent_id AS link_parent_id "
            "FROM tasks t LEFT JOIN task_links l "
            "ON l.child_id = t.id AND l.link_kind='handoff' "
            "WHERE t.idempotency_key = ?",
            (key,),
        ).fetchone()
        return dict(row) if row else None

    async def create_task(
        self,
        *,
        id: str,
        title: str,
        assignee: str,
        body: str | None = None,
        instance_id: str | None = None,
        origin_agent: str | None = None,
        skill_hint: str | None = None,
        status: str = "backlog",
        priority: int = 0,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._create_task,
            id=id, title=title, assignee=assignee, body=body,
            instance_id=instance_id, origin_agent=origin_agent,
            skill_hint=skill_hint, status=status, priority=priority,
            idempotency_key=idempotency_key,
        )

    def _create_task(
        self, *, id, title, assignee, body, instance_id, origin_agent,
        skill_hint, status, priority, idempotency_key,
    ) -> dict[str, Any]:
        now = int(time.time())
        with self._connect() as conn, conn:
            # human_id e INSERT na mesma transação: UPDATE...RETURNING serializa
            # writers no SQLite, então a sequência por agente nunca duplica.
            # NOTA: idempotency_key duplicado causa rollback e queima 1 número
            # do counter (gap "DS-12, DS-14") — aceitável; humano não estranha gap.
            human_id = self._next_human_id(conn, assignee)
            conn.execute(
                """
                INSERT INTO tasks (id, human_id, title, body, assignee, instance_id, origin_agent,
                                   skill_hint, status, priority, created_at, idempotency_key)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (id, human_id, title, body, assignee, instance_id, origin_agent,
                 skill_hint, status, priority, now, idempotency_key),
            )
        task = self._get_task(id)
        assert task is not None  # acabou de ser inserida
        return task

    @staticmethod
    def _next_human_id(conn: sqlite3.Connection, agent_slug: str) -> str:
        """Incrementa o counter e retorna o ID consumido (`DS-12`).

        Atomicidade: UPDATE...RETURNING numa única statement. Sem race entre
        leitura e increment. Requer SQLite 3.35+ (RETURNING) — Python 3.11
        embarca 3.40+.

        Levanta `RuntimeError` se o counter do agente não existe — invariante de
        bootstrap (sync_agents_from_yaml insere row pra todo agente conhecido).
        """
        cur = conn.execute(
            """
            UPDATE human_id_counters
            SET next_seq = next_seq + 1
            WHERE agent_slug = ?
            RETURNING prefix, next_seq - 1 AS used_seq
            """,
            (agent_slug,),
        )
        row = cur.fetchone()
        if row is None:
            raise RuntimeError(
                f"human_id_counter ausente pra agent_slug={agent_slug!r}; "
                "rodou sync_agents_from_yaml?"
            )
        return f"{row['prefix']}-{row['used_seq']}"

    async def list_tasks(
        self,
        *,
        assignee: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._list_tasks, assignee, status, limit)

    def _list_tasks(
        self, assignee: str | None, status: str | None, limit: int,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if assignee:
            clauses.append("t.assignee = ?")
            params.append(assignee)
        if status:
            statuses = _parse_csv_statuses(status)
            if len(statuses) == 1:
                clauses.append("t.status = ?")
                params.append(statuses[0])
            elif statuses:
                placeholders = ", ".join("?" for _ in statuses)
                clauses.append(f"t.status IN ({placeholders})")
                params.extend(statuses)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        with self._connect() as conn:
            cur = conn.execute(
                f"""
                SELECT t.*,
                       r.id AS current_run_id,
                       r.status AS current_run_status,
                       r.last_heartbeat AS current_run_last_heartbeat,
                       r.started_at AS current_run_started_at,
                       r.ended_at AS current_run_ended_at,
                       r.outcome AS current_run_outcome
                FROM tasks t
                LEFT JOIN task_runs r ON r.id = (
                    SELECT id
                    FROM task_runs
                    WHERE task_id = t.id
                    ORDER BY
                        CASE WHEN ended_at IS NULL THEN 0 ELSE 1 END,
                        started_at DESC,
                        id DESC
                    LIMIT 1
                )
                {where}
                ORDER BY t.priority DESC, t.created_at ASC
                LIMIT ?
                """,
                params,
            )
            return [_normalize_task_row(dict(row)) for row in cur.fetchall()]

    async def get_task(self, task_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_task, task_id)

    def _get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            return self._get_task_from_conn(conn, task_id)

    @staticmethod
    def _get_task_from_conn(
        conn: sqlite3.Connection, task_id: str
    ) -> dict[str, Any] | None:
        cur = conn.execute(
            """
            SELECT t.*,
                   r.id AS current_run_id,
                   r.status AS current_run_status,
                   r.last_heartbeat AS current_run_last_heartbeat,
                   r.started_at AS current_run_started_at,
                   r.ended_at AS current_run_ended_at,
                   r.outcome AS current_run_outcome
            FROM tasks t
            LEFT JOIN task_runs r ON r.id = (
                SELECT id
                FROM task_runs
                WHERE task_id = t.id
                ORDER BY
                    CASE WHEN ended_at IS NULL THEN 0 ELSE 1 END,
                    started_at DESC,
                    id DESC
                LIMIT 1
            )
            WHERE t.id = ?
            """,
            (task_id,),
        )
        row = cur.fetchone()
        if row is None:
            return None
        return _normalize_task_row(dict(row))

    async def touch_agent_run_heartbeat(
        self,
        agent_slug: str,
        *,
        source_kind: str,
        task_id: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._touch_agent_run_heartbeat,
            agent_slug,
            source_kind=source_kind,
            task_id=task_id,
        )

    def _touch_agent_run_heartbeat(
        self,
        agent_slug: str,
        *,
        source_kind: str,
        task_id: str | None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with self._connect() as conn, conn:
            conn.execute(
                "UPDATE agent_state SET last_seen = ? WHERE slug = ?",
                (now, agent_slug),
            )
            resolved_task_id = task_id
            if resolved_task_id is None:
                state_row = conn.execute(
                    "SELECT current_task_id FROM agent_state WHERE slug = ?",
                    (agent_slug,),
                ).fetchone()
                if state_row is not None:
                    resolved_task_id = state_row["current_task_id"]
            if resolved_task_id is None:
                task_row = conn.execute(
                    """
                    SELECT id
                    FROM tasks
                    WHERE assignee = ? AND status = 'running'
                    ORDER BY COALESCE(started_at, created_at) DESC
                    LIMIT 1
                    """,
                    (agent_slug,),
                ).fetchone()
                if task_row is not None:
                    resolved_task_id = task_row["id"]
            if resolved_task_id is None:
                return None

            run_row = conn.execute(
                """
                SELECT id
                FROM task_runs
                WHERE task_id = ?
                  AND status = 'running'
                  AND ended_at IS NULL
                ORDER BY started_at DESC, id DESC
                LIMIT 1
                """,
                (resolved_task_id,),
            ).fetchone()
            if run_row is None:
                return None

            conn.execute(
                """
                UPDATE task_runs
                SET last_heartbeat = ?
                WHERE id = ?
                """,
                (now, run_row["id"]),
            )
            return {
                "task_id": resolved_task_id,
                "run_id": run_row["id"],
                "agent_slug": agent_slug,
                "last_heartbeat": now,
                "source_kind": source_kind,
            }

    async def advance_task_from_lifecycle(
        self,
        agent_slug: str,
        *,
        lifecycle_status: str,
        source_event: str,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._advance_task_from_lifecycle,
            agent_slug,
            lifecycle_status=lifecycle_status,
            source_event=source_event,
        )

    def _advance_task_from_lifecycle(
        self,
        agent_slug: str,
        *,
        lifecycle_status: str,
        source_event: str,
    ) -> dict[str, Any] | None:
        # JP-13 F3: hook:Stop, jsonl:assistant e jsonl:result foram REMOVIDOS
        # do trigger de review — disparavam a cada fim de turno do CC, marcando
        # task como done/review prematuramente. Caminho explícito (STATE: DONE
        # no transcript → record_state_event em store.py:1006) cobre CC.
        if source_event == "tara.exec.completed":
            next_status = "review"
            run_status = "done"
            outcome = "awaiting_review"
            event_kind = "lifecycle.review"
        elif source_event in {"hook:StopFailure", "tara.exec.failed"}:
            next_status = "blocked"
            run_status = "blocked"
            outcome = "lifecycle_failed"
            event_kind = "lifecycle.blocked"
        else:
            return None

        if next_status == "review" and lifecycle_status != "ocioso":
            return None
        if next_status == "blocked" and lifecycle_status not in {"aguardando", "offline"}:
            return None

        now = int(time.time())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                task_row = conn.execute(
                    """
                    SELECT t.*
                    FROM tasks t
                    LEFT JOIN agent_state s ON s.slug = t.assignee
                    WHERE t.assignee = ?
                      AND t.status = 'running'
                      AND (s.current_task_id = t.id OR s.current_task_id IS NULL)
                    ORDER BY
                        CASE WHEN s.current_task_id = t.id THEN 0 ELSE 1 END,
                        COALESCE(t.started_at, t.created_at) DESC
                    LIMIT 1
                    """,
                    (agent_slug,),
                ).fetchone()
                if task_row is None:
                    conn.rollback()
                    return None
                task = dict(task_row)
                task_id = task["id"]

                run_cur = conn.execute(
                    """
                    UPDATE task_runs
                    SET status = ?,
                        ended_at = COALESCE(ended_at, ?),
                        outcome = COALESCE(outcome, ?),
                        last_heartbeat = COALESCE(last_heartbeat, ?)
                    WHERE task_id = ?
                      AND status = 'running'
                      AND ended_at IS NULL
                    """,
                    (run_status, now, outcome, now, task_id),
                )
                if run_cur.rowcount == 0:
                    conn.rollback()
                    return None

                if next_status == "review":
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = ?
                        WHERE id = ? AND status = 'running'
                        """,
                        (next_status, task_id),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = ?, completed_at = NULL
                        WHERE id = ? AND status = 'running'
                        """,
                        (next_status, task_id),
                    )
                conn.execute(
                    """
                    UPDATE agent_state
                    SET current_task_id = NULL, last_seen = ?
                    WHERE slug = ? AND current_task_id = ?
                    """,
                    (now, agent_slug, task_id),
                )

                payload = {
                    "task_id": task_id,
                    "human_id": task.get("human_id"),
                    "assignee": agent_slug,
                    "from_status": "running",
                    "to_status": next_status,
                    "source_event": source_event,
                    "closed_runs": run_cur.rowcount,
                    "outcome": outcome,
                }
                event_cur = conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        task_id,
                        agent_slug,
                        task.get("instance_id"),
                        event_kind,
                        json.dumps(payload, ensure_ascii=False),
                        now,
                    ),
                )
                updated = self._get_task_from_conn(conn, task_id)
                conn.commit()
                return {
                    "task": updated,
                    "event_id": event_cur.lastrowid,
                    "payload": payload,
                }
            except Exception:
                conn.rollback()
                raise

    async def mark_stale_runs(self) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._mark_stale_runs)

    def _mark_stale_runs(self) -> list[dict[str, Any]]:
        now = int(time.time())
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                # Usa heartbeat_timeout_seconds por-task (default 900s).
                # Cada row tem seu próprio cutoff: now - COALESCE(t.heartbeat_timeout_seconds, 900)
                stale_rows = conn.execute(
                    """
                    SELECT
                        r.id AS run_id,
                        r.task_id,
                        r.last_heartbeat,
                        r.started_at AS run_started_at,
                        t.human_id,
                        t.assignee,
                        t.instance_id,
                        COALESCE(t.heartbeat_timeout_seconds, 900) AS timeout_s
                    FROM task_runs r
                    JOIN tasks t ON t.id = r.task_id
                    WHERE r.status = 'running'
                      AND r.ended_at IS NULL
                      AND t.status = 'running'
                      AND COALESCE(r.last_heartbeat, r.started_at) < (? - COALESCE(t.heartbeat_timeout_seconds, 900))
                    ORDER BY COALESCE(r.last_heartbeat, r.started_at) ASC
                    """,
                    (now,),
                ).fetchall()
                marked: list[dict[str, Any]] = []
                for row in stale_rows:
                    payload = {
                        "task_id": row["task_id"],
                        "human_id": row["human_id"],
                        "assignee": row["assignee"],
                        "run_id": row["run_id"],
                        "last_heartbeat": row["last_heartbeat"],
                        "timeout_seconds": row["timeout_s"],
                        "reason": "timed_out",
                    }
                    conn.execute(
                        """
                        UPDATE task_runs
                        SET status = 'timed_out',
                            ended_at = COALESCE(ended_at, ?),
                            outcome = COALESCE(outcome, 'timed_out')
                        WHERE id = ?
                          AND status = 'running'
                          AND ended_at IS NULL
                        """,
                        (now, row["run_id"]),
                    )
                    conn.execute(
                        """
                        UPDATE tasks
                        SET status = 'blocked'
                        WHERE id = ? AND status = 'running'
                        """,
                        (row["task_id"],),
                    )
                    conn.execute(
                        """
                        UPDATE agent_state
                        SET current_task_id = NULL, last_seen = ?
                        WHERE slug = ? AND current_task_id = ?
                        """,
                        (now, row["assignee"], row["task_id"]),
                    )
                    conn.execute(
                        """
                        INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                        VALUES (?, ?, ?, 'run.timed_out', ?, ?)
                        """,
                        (
                            row["task_id"],
                            row["assignee"],
                            row["instance_id"],
                            json.dumps(payload, ensure_ascii=False),
                            now,
                        ),
                    )
                    marked.append(payload)
                conn.commit()
                return marked
            except Exception:
                conn.rollback()
                raise

    async def get_task_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._get_task_by_idempotency_key, key)

    def _get_task_by_idempotency_key(self, key: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            cur = conn.execute("SELECT * FROM tasks WHERE idempotency_key = ?", (key,))
            row = cur.fetchone()
            return dict(row) if row is not None else None

    async def claim_task_dispatch(
        self,
        task_id: str,
        *,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._claim_task_dispatch, task_id, note=note)

    def _claim_task_dispatch(
        self,
        task_id: str,
        *,
        note: str | None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        clean_note = note.strip() if isinstance(note, str) and note.strip() else None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
                if task_row is None:
                    conn.rollback()
                    return None
                task = dict(task_row)
                if task["status"] == "done":
                    raise ValueError("task já concluída")
                if task["status"] == "running":
                    raise ValueError("task já está em execução")

                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'running',
                        started_at = COALESCE(started_at, ?)
                    WHERE id = ?
                    """,
                    (now, task_id),
                )
                run_cur = conn.execute(
                    """
                    INSERT INTO task_runs (
                        task_id, instance_id, status, last_heartbeat,
                        started_at, output_excerpt
                    )
                    VALUES (?, ?, 'running', ?, ?, ?)
                    """,
                    (task_id, task["instance_id"], now, now, clean_note),
                )
                conn.execute(
                    """
                    UPDATE agent_state
                    SET current_task_id = ?, last_seen = ?
                    WHERE slug = ?
                    """,
                    (task_id, now, task["assignee"]),
                )
                updated = self._get_task_from_conn(conn, task_id)
                assert updated is not None
                conn.commit()
                return {
                    "task": updated,
                    "run_id": run_cur.lastrowid,
                    "note": clean_note,
                }
            except Exception:
                conn.rollback()
                raise

    async def claim_next_ready_dispatch(
        self,
        *,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._claim_next_ready_dispatch, note=note)

    def _claim_next_ready_dispatch(
        self,
        *,
        note: str | None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        clean_note = note.strip() if isinstance(note, str) and note.strip() else None
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                task_row = conn.execute(
                    """
                    SELECT t.*, a.tmux_session
                    FROM tasks t
                    JOIN agents a ON a.slug = t.assignee
                    WHERE t.status = 'ready'
                      AND a.tmux_session IS NOT NULL
                      AND a.tmux_session != ''
                      AND NOT EXISTS (
                          SELECT 1
                          FROM tasks active
                          WHERE active.assignee = t.assignee
                            AND active.status = 'running'
                      )
                    ORDER BY t.priority DESC, t.created_at ASC
                    LIMIT 1
                    """
                ).fetchone()
                if task_row is None:
                    conn.rollback()
                    return None
                task = dict(task_row)
                task_id = task["id"]

                conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'running',
                        started_at = COALESCE(started_at, ?)
                    WHERE id = ? AND status = 'ready'
                    """,
                    (now, task_id),
                )
                run_cur = conn.execute(
                    """
                    INSERT INTO task_runs (
                        task_id, instance_id, status, last_heartbeat,
                        started_at, output_excerpt
                    )
                    VALUES (?, ?, 'running', ?, ?, ?)
                    """,
                    (task_id, task["instance_id"], now, now, clean_note),
                )
                conn.execute(
                    """
                    UPDATE agent_state
                    SET current_task_id = ?, last_seen = ?
                    WHERE slug = ?
                    """,
                    (task_id, now, task["assignee"]),
                )
                updated = self._get_task_from_conn(conn, task_id)
                assert updated is not None
                conn.commit()
                return {
                    "task": updated,
                    "run_id": run_cur.lastrowid,
                    "note": clean_note,
                    "tmux_session": task["tmux_session"],
                }
            except Exception:
                conn.rollback()
                raise

    async def record_task_dispatch_delivered(
        self,
        task_id: str,
        *,
        run_id: int,
        tmux_session: str,
        note: str | None = None,
        source: str = "manual",
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._record_task_dispatch_delivered,
            task_id,
            run_id=run_id,
            tmux_session=tmux_session,
            note=note,
            source=source,
        )

    def _record_task_dispatch_delivered(
        self,
        task_id: str,
        *,
        run_id: int,
        tmux_session: str,
        note: str | None,
        source: str,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        clean_note = note.strip() if isinstance(note, str) and note.strip() else None
        with self._connect() as conn, conn:
            task = self._get_task_from_conn(conn, task_id)
            if task is None:
                return None
            payload = {
                "task_id": task_id,
                "human_id": task.get("human_id"),
                "assignee": task["assignee"],
                "tmux_session": tmux_session,
                "note": clean_note,
                "run_id": run_id,
                "source": source,
            }
            event_cur = conn.execute(
                """
                INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                VALUES (?, ?, ?, 'dispatch', ?, ?)
                """,
                (
                    task_id,
                    task["assignee"],
                    task["instance_id"],
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            return {
                "task": task,
                "run_id": run_id,
                "event_id": event_cur.lastrowid,
                "payload": payload,
            }

    async def record_task_dispatch_failed(
        self,
        task_id: str,
        *,
        run_id: int,
        tmux_session: str,
        reason: str,
        source: str = "manual",
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._record_task_dispatch_failed,
            task_id,
            run_id=run_id,
            tmux_session=tmux_session,
            reason=reason,
            source=source,
        )

    def _record_task_dispatch_failed(
        self,
        task_id: str,
        *,
        run_id: int,
        tmux_session: str,
        reason: str,
        source: str,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        with self._connect() as conn, conn:
            task = self._get_task_from_conn(conn, task_id)
            if task is None:
                return None
            conn.execute(
                """
                UPDATE task_runs
                SET status = 'blocked',
                    ended_at = COALESCE(ended_at, ?),
                    outcome = COALESCE(outcome, 'dispatch_failed')
                WHERE id = ? AND task_id = ?
                """,
                (now, run_id, task_id),
            )
            conn.execute(
                """
                UPDATE tasks
                SET status = 'blocked'
                WHERE id = ?
                """,
                (task_id,),
            )
            conn.execute(
                """
                UPDATE agent_state
                SET current_task_id = NULL, last_seen = ?
                WHERE slug = ? AND current_task_id = ?
                """,
                (now, task["assignee"], task_id),
            )
            payload = {
                "task_id": task_id,
                "human_id": task.get("human_id"),
                "assignee": task["assignee"],
                "tmux_session": tmux_session,
                "run_id": run_id,
                "reason": reason,
                "source": source,
            }
            conn.execute(
                """
                INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                VALUES (?, ?, ?, 'dispatch.failed', ?, ?)
                """,
                (
                    task_id,
                    task["assignee"],
                    task["instance_id"],
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            return self._get_task_from_conn(conn, task_id)

    async def dispatch_task(
        self,
        task_id: str,
        *,
        tmux_session: str,
        note: str | None = None,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._dispatch_task,
            task_id,
            tmux_session=tmux_session,
            note=note,
        )

    def _dispatch_task(
        self,
        task_id: str,
        *,
        tmux_session: str,
        note: str | None,
    ) -> dict[str, Any] | None:
        now = int(time.time())
        clean_note = note.strip() if isinstance(note, str) and note.strip() else None
        with self._connect() as conn, conn:
            task_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if task_row is None:
                return None
            task = dict(task_row)
            if task["status"] == "done":
                raise ValueError("task já concluída")
            if task["status"] == "running":
                raise ValueError("task já está em execução")

            conn.execute(
                """
                UPDATE tasks
                SET status = 'running',
                    started_at = COALESCE(started_at, ?)
                WHERE id = ?
                """,
                (now, task_id),
            )
            run_cur = conn.execute(
                """
                INSERT INTO task_runs (
                    task_id, instance_id, status, last_heartbeat,
                    started_at, output_excerpt
                )
                VALUES (?, ?, 'running', ?, ?, ?)
                """,
                (task_id, task["instance_id"], now, now, clean_note),
            )
            payload = {
                "task_id": task_id,
                "human_id": task.get("human_id"),
                "assignee": task["assignee"],
                "tmux_session": tmux_session,
                "note": clean_note,
                "run_id": run_cur.lastrowid,
            }
            event_cur = conn.execute(
                """
                INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                VALUES (?, ?, ?, 'dispatch', ?, ?)
                """,
                (
                    task_id,
                    task["assignee"],
                    task["instance_id"],
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )
            conn.execute(
                """
                UPDATE agent_state
                SET current_task_id = ?, last_seen = ?
                WHERE slug = ?
                """,
                (task_id, now, task["assignee"]),
            )
            updated = self._get_task_from_conn(conn, task_id)
            assert updated is not None
            return {
                "task": updated,
                "run_id": run_cur.lastrowid,
                "event_id": event_cur.lastrowid,
                "payload": payload,
            }

    async def update_task(
        self, task_id: str, fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        # `fields` carrega só os campos enviados pelo cliente (model_dump exclude_unset);
        # whitelist em TASK_UPDATABLE_COLUMNS impede coluna inválida virar SQL.
        return await asyncio.to_thread(self._update_task, task_id, fields)

    def _update_task(
        self, task_id: str, fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        now = int(time.time())
        sets: list[str] = []
        params: list[Any] = []
        for col, val in fields.items():
            if col not in self.TASK_UPDATABLE_COLUMNS:
                continue
            sets.append(f"{col} = ?")
            params.append(val)

        # started_at/completed_at derivados da transição de status (semântica unidirecional).
        new_status = fields.get("status")
        if new_status == "running":
            sets.append("started_at = COALESCE(started_at, ?)")
            params.append(now)
        if new_status == "done":
            sets.append("completed_at = ?")
            params.append(now)

        if not sets:
            return self._get_task(task_id)

        params.append(task_id)
        with self._connect() as conn, conn:
            before_row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if before_row is None:
                return None
            before = dict(before_row)
            cur = conn.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
            updated = self._get_task_from_conn(conn, task_id)
            if updated is None:
                return None
            if new_status and new_status != before["status"]:
                closed_runs = self._close_open_runs_for_status(
                    conn,
                    task_id=task_id,
                    task_status=new_status,
                    ended_at=now,
                )
                if new_status in {"review", "blocked", "done"}:
                    conn.execute(
                        """
                        UPDATE agent_state
                        SET current_task_id = NULL, last_seen = ?
                        WHERE slug = ? AND current_task_id = ?
                        """,
                        (now, before["assignee"], task_id),
                    )
                payload = {
                    "task_id": task_id,
                    "human_id": updated.get("human_id"),
                    "from_status": before["status"],
                    "to_status": new_status,
                    "closed_runs": closed_runs,
                }
                conn.execute(
                    """
                    INSERT INTO task_events (task_id, agent_slug, instance_id, kind, payload, created_at)
                    VALUES (?, ?, ?, 'status.changed', ?, ?)
                    """,
                    (
                        task_id,
                        updated["assignee"],
                        updated["instance_id"],
                        json.dumps(payload, ensure_ascii=False),
                        now,
                    ),
                )
                refreshed = self._get_task_from_conn(conn, task_id)
                return refreshed if refreshed is not None else updated
            return updated

    async def update_task_review_fields(
        self,
        task_id: str,
        review_mode: str | object = _UNSET,
        reviewer_assignee: str | None | object = _UNSET,
        tags: list[Any] | tuple[Any, ...] | None | object = _UNSET,
    ) -> dict[str, Any] | None:
        return await asyncio.to_thread(
            self._update_task_review_fields,
            task_id,
            review_mode,
            reviewer_assignee,
            tags,
        )

    def _update_task_review_fields(
        self,
        task_id: str,
        review_mode: str | object,
        reviewer_assignee: str | None | object,
        tags: list[Any] | tuple[Any, ...] | None | object,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if review_mode is not _UNSET:
            if not isinstance(review_mode, str) or review_mode not in REVIEW_MODES:
                raise ValueError(f"review_mode invalido: {review_mode!r}")
            sets.append("review_mode = ?")
            params.append(review_mode)
        if reviewer_assignee is not _UNSET:
            if reviewer_assignee is not None and not isinstance(reviewer_assignee, str):
                raise ValueError("reviewer_assignee deve ser string ou None")
            sets.append("reviewer_assignee = ?")
            params.append(reviewer_assignee)
        if tags is not _UNSET:
            if tags is not None and not isinstance(tags, (list, tuple)):
                raise ValueError("tags deve ser lista, tupla ou None")
            sets.append("tags = ?")
            params.append(_json_array_or_none(tags))

        if not sets:
            return self._get_task(task_id)

        params.append(task_id)
        with self._connect() as conn, conn:
            cur = conn.execute(
                f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?",
                params,
            )
            if cur.rowcount == 0:
                return None
            return self._get_task_from_conn(conn, task_id)

    async def append_task_image_urls(
        self, task_id: str, new_urls: list[str]
    ) -> dict[str, Any] | None:
        """Appenda URLs ao campo image_urls da task (não substitui). Thread-safe."""
        return await asyncio.to_thread(self._append_task_image_urls, task_id, new_urls)

    def _append_task_image_urls(
        self, task_id: str, new_urls: list[str]
    ) -> dict[str, Any] | None:
        with self._connect() as conn, conn:
            # BEGIN EXCLUSIVE: 2 uploads simultâneos pra mesma task fariam
            # SELECT→UPDATE concorrentes; ambos leem existing=[], um sobrescreve
            # o outro. Lock exclusivo serializa o read-modify-write.
            conn.execute("BEGIN EXCLUSIVE")
            row = conn.execute(
                "SELECT image_urls FROM tasks WHERE id = ?", (task_id,)
            ).fetchone()
            if row is None:
                return None
            existing: list[str] = []
            raw = row["image_urls"]
            if raw:
                try:
                    parsed = json.loads(raw)
                    if isinstance(parsed, list):
                        existing = parsed
                except (json.JSONDecodeError, TypeError):
                    pass
            merged = existing + new_urls
            conn.execute(
                "UPDATE tasks SET image_urls = ? WHERE id = ?",
                (json.dumps(merged, ensure_ascii=False), task_id),
            )
            return self._get_task_from_conn(conn, task_id)

    @staticmethod
    def _close_open_runs_for_status(
        conn: sqlite3.Connection,
        *,
        task_id: str,
        task_status: str,
        ended_at: int,
    ) -> int:
        if task_status not in {"review", "blocked", "done"}:
            return 0
        run_status = "blocked" if task_status == "blocked" else "done"
        outcome = task_status
        cur = conn.execute(
            """
            UPDATE task_runs
            SET status = ?,
                ended_at = COALESCE(ended_at, ?),
                outcome = COALESCE(outcome, ?)
            WHERE task_id = ?
              AND ended_at IS NULL
              AND status = 'running'
            """,
            (run_status, ended_at, outcome, task_id),
        )
        return cur.rowcount

    async def delete_task(self, task_id: str) -> bool:
        return await asyncio.to_thread(self._delete_task, task_id)

    def _delete_task(self, task_id: str) -> bool:
        with self._connect() as conn, conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            return cur.rowcount > 0

    async def delete_jsonl_events(self, agent_slug: str) -> int:
        return await asyncio.to_thread(self._delete_jsonl_events, agent_slug)

    def _delete_jsonl_events(self, agent_slug: str) -> int:
        with self._connect() as conn, conn:
            cur = conn.execute(
                "DELETE FROM task_events WHERE agent_slug = ? AND kind LIKE 'jsonl:%'",
                (agent_slug,),
            )
            return cur.rowcount

    # ---------- task_events: sparkline ----------

    async def event_counts_per_hour(
        self,
        agent_slug: str,
        *,
        since_unix: int,
    ) -> dict[str, int]:
        """COUNT por hora UTC pros eventos de um agente desde `since_unix`.

        Retorna dict ISO `YYYY-MM-DDTHH:00:00Z` → contagem. Buckets vazios NÃO
        entram no dict — gap filling é responsabilidade do caller.
        """
        return await asyncio.to_thread(self._event_counts_per_hour, agent_slug, since_unix)

    def _event_counts_per_hour(
        self, agent_slug: str, since_unix: int,
    ) -> dict[str, int]:
        # strftime aqui é parametrizado pra forçar match exato com o formato que
        # o caller usa no gap fill — divergência viraria contagem 0 silenciosa.
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT
                    strftime(?, created_at, 'unixepoch') AS hour_bucket,
                    COUNT(*) AS cnt
                FROM task_events
                WHERE agent_slug = ? AND created_at >= ?
                GROUP BY hour_bucket
                """,
                (HOUR_BUCKET_FMT, agent_slug, since_unix),
            )
            return {row["hour_bucket"]: row["cnt"] for row in cur.fetchall()}

    async def event_tokens_per_hour(
        self,
        agent_slug: str,
        *,
        since_unix: int,
    ) -> dict[str, int]:
        """SUM(input+output tokens) por hora UTC pros eventos de um agente.

        Cobre `jsonl:assistant` (Claude, $.message.usage.*). Outros kinds não
        somam. DS-58.
        """
        return await asyncio.to_thread(self._event_tokens_per_hour, agent_slug, since_unix)

    def _event_tokens_per_hour(
        self, agent_slug: str, since_unix: int,
    ) -> dict[str, int]:
        with self._connect() as conn:
            cur = conn.execute(
                f"""
                SELECT
                    strftime(?, created_at, 'unixepoch') AS hour_bucket,
                    {_TOKEN_SUM_SQL} AS tokens
                FROM task_events
                WHERE agent_slug = ? AND created_at >= ?
                GROUP BY hour_bucket
                """,
                (HOUR_BUCKET_FMT, agent_slug, since_unix),
            )
            return {row["hour_bucket"]: (row["tokens"] or 0) for row in cur.fetchall()}

    async def event_pulse(
        self, agent_slug: str, *, now_unix: int, minutes: int,
    ) -> tuple[list[int], int | None]:
        """Eventos por minuto nos últimos `minutes` + o instante do último evento.

        Baldes do mais velho pro mais novo; o último é o minuto que termina em
        `now_unix`. As duas consultas andam só no `idx_events_agent`, sem tocar
        na tabela — é o oposto da sparkline horária, e por isso não tem cache.
        """
        return await asyncio.to_thread(self._event_pulse, agent_slug, now_unix, minutes)

    def _event_pulse(
        self, agent_slug: str, now_unix: int, minutes: int,
    ) -> tuple[list[int], int | None]:
        since = now_unix - minutes * 60
        baldes = [0] * minutes
        with self._connect() as conn:
            cur = conn.execute(
                """
                SELECT (created_at - ?) / 60 AS balde, COUNT(*) AS cnt
                FROM task_events
                WHERE agent_slug = ? AND created_at > ? AND created_at <= ?
                GROUP BY balde
                """,
                (since + 1, agent_slug, since, now_unix),
            )
            for row in cur.fetchall():
                if 0 <= row["balde"] < minutes:
                    baldes[row["balde"]] = row["cnt"]
            ultimo = conn.execute(
                "SELECT MAX(created_at) AS ultimo FROM task_events WHERE agent_slug = ?",
                (agent_slug,),
            ).fetchone()["ultimo"]
        return baldes, ultimo

    # ---------- fleet snapshot (agregado pra UI) ----------

    async def fleet_snapshot(
        self,
        *,
        active_tmux_sessions: set[str],
        active_claude_process_sessions: set[str],
        sparkline_hours: int = 24,
    ) -> dict[str, Any]:
        """Snapshot atômico da frota: 6 agents + state + instances + sparkline + KPIs.

        Implementação prefere ler tudo numa única conexão (4 queries) a expor
        N+1 pro caller. Resposta serve a /api/fleet sem mais round-trips.
        """
        return await asyncio.to_thread(
            self._fleet_snapshot,
            sparkline_hours,
            active_tmux_sessions,
            active_claude_process_sessions,
        )

    def _sparkline(
        self, conn: sqlite3.Connection, since_unix: int
    ) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
        """Contagem e tokens por hora, com validade curta.

        DS-58: a sparkline mostra TOKENS (input+output) por hora;
        `cache_read_input_tokens` NÃO entra na altura — Rica pediu tokens reais.

        A validade existe porque esta é, de longe, a consulta mais cara da casa:
        o `json_extract` sobre `payload` derruba o índice de cobertura e o
        GROUP BY cai numa B-tree temporária em disco. Medido em 15/08, no
        processo certo do uvicorn: **229 MB escritos e 1,2 s por chamada de
        `/api/fleet`** — e o painel aberto bate nela a cada ~1,7 s, o que
        sozinho sustentava ~50 MB/s de escrita e a maior parte da CPU da API.

        Trinta segundos não mudam o desenho: o agregado é por HORA, numa janela
        de 24 h. `since_unix` faz parte da chave, então a virada de hora
        invalida sozinha. Vencida a validade, só a hora corrente é recontada —
        as fechadas têm cache próprio (`_sparkline_horas_fechadas`).
        """
        agora = time.monotonic()
        with self._sparkline_guard:
            cache = self._sparkline_cache
            if cache is not None and cache[0] == since_unix and cache[3] > agora:
                return cache[1], cache[2]

        hora_corrente = int(time.time()) // 3600 * 3600
        fechadas, tokens_fechadas = self._sparkline_horas_fechadas(
            conn, since_unix, hora_corrente
        )
        por_slug = {slug: dict(horas) for slug, horas in fechadas.items()}
        tokens_por_slug = {slug: dict(horas) for slug, horas in tokens_fechadas.items()}
        for row in self._sparkline_rows(conn, max(since_unix, hora_corrente), None):
            por_slug.setdefault(row["agent_slug"], {})[row["hour_bucket"]] = row["cnt"]
            tokens_por_slug.setdefault(row["agent_slug"], {})[row["hour_bucket"]] = (
                row["tokens"] or 0
            )

        with self._sparkline_guard:
            self._sparkline_cache = (
                since_unix,
                por_slug,
                tokens_por_slug,
                agora + SPARKLINE_TTL_SECONDS,
            )
        return por_slug, tokens_por_slug

    @staticmethod
    def _sparkline_rows(
        conn: sqlite3.Connection, desde: int, ate: int | None
    ) -> list[sqlite3.Row]:
        filtro_ate = "AND created_at < ?" if ate is not None else ""
        parametros = (HOUR_BUCKET_FMT, desde) + ((ate,) if ate is not None else ())
        return conn.execute(
            f"""
            SELECT agent_slug,
                   strftime(?, created_at, 'unixepoch') AS hour_bucket,
                   COUNT(*) AS cnt,
                   {_TOKEN_SUM_SQL} AS tokens
            FROM task_events
            WHERE agent_slug IS NOT NULL AND created_at >= ? {filtro_ate}
            GROUP BY agent_slug, hour_bucket
            """,
            parametros,
        ).fetchall()

    def _sparkline_horas_fechadas(
        self, conn: sqlite3.Connection, since_unix: int, hora_corrente: int
    ) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
        """As horas da janela que já fecharam; cada uma é lida UMA vez.

        Evento nasce com `created_at` = agora (`_insert_task_event`), então hora
        fechada não ganha linha nova: recontá-la a cada 30 s era refazer a mesma
        conta. Medido em 28/09 na cópia do banco: 24 h inteiras 328 ms, só a hora
        corrente 40 ms — era o pico de ~0,46 s do `/api/fleet` quando a validade
        vencia. Na virada, só a hora que acabou de fechar é consultada; janela
        que começa antes da guardada (ou API recém-subida) lê tudo.
        """
        with self._sparkline_guard:
            cache = self._sparkline_fechadas
            if cache is not None and cache[0] == since_unix and cache[1] == hora_corrente:
                return cache[2], cache[3]
        por_slug: dict[str, dict[str, int]] = {}
        tokens_por_slug: dict[str, dict[str, int]] = {}
        desde = since_unix
        # Virou a hora: o que já estava fechado vale, menos o que saiu da janela.
        if cache is not None and cache[0] <= since_unix < cache[1] <= hora_corrente:
            piso = datetime.fromtimestamp(since_unix, timezone.utc).strftime(HOUR_BUCKET_FMT)
            for destino, antigo in ((por_slug, cache[2]), (tokens_por_slug, cache[3])):
                for slug, horas in antigo.items():
                    mantidas = {h: v for h, v in horas.items() if h >= piso}
                    if mantidas:
                        destino[slug] = mantidas
            desde = cache[1]
        if desde < hora_corrente:
            for row in self._sparkline_rows(conn, desde, hora_corrente):
                por_slug.setdefault(row["agent_slug"], {})[row["hour_bucket"]] = row["cnt"]
                tokens_por_slug.setdefault(row["agent_slug"], {})[row["hour_bucket"]] = (
                    row["tokens"] or 0
                )
        with self._sparkline_guard:
            self._sparkline_fechadas = (since_unix, hora_corrente, por_slug, tokens_por_slug)
        return por_slug, tokens_por_slug

    def _fleet_snapshot(
        self,
        sparkline_hours: int,
        active_tmux_sessions: set[str],
        active_claude_process_sessions: set[str],
    ) -> dict[str, Any]:
        now = int(time.time())
        start_dt, _ = hour_window(sparkline_hours)
        since_unix = int(start_dt.timestamp())
        with self._connect() as conn:
            agent_rows = conn.execute(
                """
                SELECT a.*, s.cli AS state_cli, s.model AS state_model,
                       s.current_task_id, s.last_seen, s.pane_excerpt,
                       s.executor_kind, s.status_line, s.active_task_label,
                       s.context_pct, s.session_started_at,
                       s.last_assistant_message, s.token_usage_json,
                       s.codex_reasoning_effort,
                       s.motor_familia,
                       s.lifecycle_status, s.lifecycle_detail, s.lifecycle_event,
                       s.lifecycle_updated_at,
                       s.ordem
                FROM agents a
                LEFT JOIN agent_state s ON s.slug = a.slug
                -- Quem nunca foi arrastado tem `ordem` NULL e vai pro fim, onde o
                -- front resolve pela ordem ditada. Enquanto ninguém arrastar, isto
                -- devolve o mesmo alfabético de sempre.
                ORDER BY s.ordem IS NULL, s.ordem, a.slug
                """
            ).fetchall()
            agents = [self._row_to_agent(r) for r in agent_rows]

            spark_by_slug, spark_tokens_by_slug = self._sparkline(conn, since_unix)

            latest_event_rows = conn.execute(
                """
                SELECT e.agent_slug, e.kind, e.payload, e.created_at
                FROM task_events e
                JOIN (
                    SELECT agent_slug, MAX(id) AS max_id
                    FROM task_events
                    WHERE agent_slug IS NOT NULL
                    GROUP BY agent_slug
                ) latest
                  ON latest.agent_slug = e.agent_slug
                 AND latest.max_id = e.id
                """
            ).fetchall()
            latest_lifecycle_by_slug: dict[str, dict[str, Any]] = {}
            for row in latest_event_rows:
                payload = None
                if row["payload"]:
                    try:
                        payload = json.loads(row["payload"])
                    except json.JSONDecodeError:
                        payload = None
                status, detail = derive_lifecycle_from_event(row["kind"], payload)
                if status is None and detail is None:
                    continue
                latest_lifecycle_by_slug[row["agent_slug"]] = {
                    "status": status,
                    "detail": detail,
                    "event": row["kind"],
                    "updated_at": row["created_at"],
                }

            task_counts = {
                row["status"]: row["cnt"]
                for row in conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM tasks GROUP BY status"
                ).fetchall()
            }
            active_task_rows = conn.execute(
                """
                SELECT assignee,
                       COALESCE(human_id, id) AS display_id,
                       status,
                       priority,
                       COALESCE(started_at, created_at) AS activity_at,
                       (
                           SELECT last_heartbeat
                           FROM task_runs
                           WHERE task_id = tasks.id
                           ORDER BY
                               CASE WHEN ended_at IS NULL THEN 0 ELSE 1 END,
                               started_at DESC,
                               id DESC
                           LIMIT 1
                       ) AS run_last_heartbeat
                FROM tasks
                WHERE status = 'running'
                ORDER BY
                    priority DESC,
                    activity_at DESC
                """
            ).fetchall()
            current_task_by_agent: dict[str, dict[str, Any]] = {}
            for row in active_task_rows:
                current_task_by_agent.setdefault(
                    row["assignee"],
                    {
                        "display_id": row["display_id"],
                        "last_heartbeat": row["run_last_heartbeat"],
                    },
                )

        # Hidrata cada agente com status derivado e buckets gap-filled.
        for agent in agents:
            slug = agent["slug"]
            current_task = current_task_by_agent.get(slug)
            agent["current_task_id"] = current_task["display_id"] if current_task else None
            agent["current_task_last_heartbeat"] = (
                current_task["last_heartbeat"] if current_task else None
            )
            if agent.get("lifecycle_status") is None:
                latest_lifecycle = latest_lifecycle_by_slug.get(slug)
                if (
                    latest_lifecycle is not None
                    and latest_lifecycle["status"] in {"ocioso", "trabalhando", "aguardando"}
                    # Hooks e JSONLs crus incluem sessões paralelas. Para Claude
                    # Code, o lifecycle dessas fontes só vem de agent_state.
                    and not (
                        (agent.get("cli_default") or "claude_code") == "claude_code"
                        and latest_lifecycle["event"].startswith(("hook:", "jsonl:"))
                    )
                ):
                    agent["lifecycle_status"] = latest_lifecycle["status"]
                    agent["lifecycle_detail"] = latest_lifecycle["detail"]
                    agent["lifecycle_event"] = latest_lifecycle["event"]
                    agent["lifecycle_updated_at"] = latest_lifecycle["updated_at"]
            agent["status"] = derive_agent_status(
                agent["last_seen"],
                session_present=agent["tmux_session"] in active_tmux_sessions,
                agent_process_present=(
                    agent["tmux_session"] in active_claude_process_sessions
                ),
                lifecycle_status=agent.get("lifecycle_status"),
                lifecycle_updated_at=agent.get("lifecycle_updated_at"),
                current_task_id=agent.get("current_task_id"),
                now=now,
            )
            agent["sparkline"] = build_hour_series(
                spark_by_slug.get(slug, {}),
                start_dt,
                sparkline_hours,
                token_sums=spark_tokens_by_slug.get(slug, {}),
            )

        status_counts = Counter(a["status"] for a in agents)
        kpis = {
            "total": len(agents),
            "trabalhando": status_counts.get("trabalhando", 0),
            "aguardando": status_counts.get("aguardando", 0),
            "ocioso": status_counts.get("ocioso", 0),
            "offline": status_counts.get("offline", 0),
            "tasks_active": sum(
                task_counts.get(s, 0)
                for s in ("backlog", "ready", "running", "review", "blocked")
            ),
            "tasks_running": task_counts.get("running", 0),
            "tasks_blocked": task_counts.get("blocked", 0),
            "tasks_done": task_counts.get("done", 0),
        }
        last_sync = max((a["last_seen"] for a in agents if a["last_seen"]), default=None)
        return {
            "agents": agents,
            "kpis": kpis,
            "health": {
                "last_sync": last_sync,
                "server_now": now,
                "offline_threshold_seconds": OFFLINE_THRESHOLD_SECONDS,
                "stale_threshold_seconds": RUN_STALE_THRESHOLD_SECONDS,
            },
        }
