"""Testes focados no store SQLite."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from db.store import GrupoBorgesDB


@pytest.mark.asyncio
async def test_delete_jsonl_events_removes_only_target_agent_jsonl(tmp_path: Path) -> None:
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    db._sync_agents(
        [
            {
                "slug": slug,
                "name": slug.title(),
                "tmux_session": slug,
                "workspace_path": f"/tmp/{slug}",
                "model_default": "opus",
            }
            for slug in ("daniel", "caseiro")
        ]
    )

    db._insert_task_event("jsonl:user", None, "daniel", None, {"type": "user"}, None)
    db._insert_task_event(
        "jsonl:assistant",
        None,
        "daniel",
        None,
        {"type": "assistant"},
        None,
    )
    db._insert_task_event("hook:stop", None, "daniel", None, {"type": "stop"}, None)
    db._insert_task_event("jsonl:user", None, "caseiro", None, {"type": "user"}, None)

    deleted = await db.delete_jsonl_events("daniel")

    assert deleted == 2
    with db._connect() as conn:
        remaining = conn.execute(
            "SELECT agent_slug, kind FROM task_events ORDER BY id"
        ).fetchall()
    assert [(row["agent_slug"], row["kind"]) for row in remaining] == [
        ("daniel", "hook:stop"),
        ("caseiro", "jsonl:user"),
    ]


def test_virada_da_hora_consulta_so_a_hora_que_fechou(tmp_path: Path, monkeypatch) -> None:
    db = GrupoBorgesDB(str(tmp_path / "grupo_borges.db"))
    db._apply_schema()
    hora = 1_800_000_000 // 3600 * 3600
    with db._connect() as conn, conn:
        conn.execute("PRAGMA foreign_keys=OFF")
        conn.executemany(
            "INSERT INTO task_events (agent_slug, kind, payload, created_at) VALUES (?, 'x', '{}', ?)",
            [("saiu", hora - 3 * 3600), ("fica", hora - 3600), ("fica", hora + 5)],
        )
    consultas = []
    original = db._sparkline_rows

    def espia(conn, desde, ate):
        consultas.append((desde, ate))
        return original(conn, desde, ate)

    monkeypatch.setattr(db, "_sparkline_rows", espia)
    with db._connect() as conn:
        db._sparkline_horas_fechadas(conn, hora - 3 * 3600, hora)
        consultas.clear()
        virada = db._sparkline_horas_fechadas(conn, hora - 2 * 3600, hora + 3600)
        assert consultas == [(hora, hora + 3600)]
        db._sparkline_fechadas = None
        assert virada == db._sparkline_horas_fechadas(conn, hora - 2 * 3600, hora + 3600)
