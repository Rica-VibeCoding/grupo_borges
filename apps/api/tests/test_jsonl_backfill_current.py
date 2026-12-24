import json
import sqlite3
from unittest.mock import AsyncMock, patch

import pytest

from db.store import GrupoBorgesDB
from orchestrator.jsonl_watcher import JsonlWatcher, encoded_cwd
from services.claude_runtime import ClaudeRuntime

SID = "11111111-1111-4111-8111-111111111111"
OLD = "22222222-2222-4222-8222-222222222222"


def line(uuid, sid=SID, timestamp="2026-10-10T00:00:00Z"):
    return json.dumps(dict(type="user", uuid=uuid, sessionId=sid, timestamp=timestamp,
                           message=dict(role="user", content=uuid)))


def setup(tmp_path, enabled=True):
    agent = dict(slug="teste", name="Teste", tmux_session="teste", workspace_path=str(tmp_path / "workspace"),
                 cli_default="claude_code", model_default="haiku")
    db = GrupoBorgesDB(str(tmp_path / "db.sqlite"), jsonl_backfill_current=enabled)
    db._apply_schema()
    db._sync_agents([agent])
    root = tmp_path / "projects"
    folder = root / encoded_cwd(agent["workspace_path"])
    folder.mkdir(parents=True)
    watcher = JsonlWatcher(claude_projects_dir=str(root), agents=[agent], db=db, backfill_current=enabled)
    return db, watcher, folder


def count(db):
    with db._connect() as conn:
        return conn.execute("SELECT count(*) FROM task_events").fetchone()[0]


async def test_importa_so_atual_duas_vezes_e_nao_duplica_ao_vivo(tmp_path):
    db, watcher, folder = setup(tmp_path)
    (folder / (OLD + ".jsonl")).write_text(line("antiga", OLD) + "\n")
    path = folder / (SID + ".jsonl")
    path.write_text(line("primeira") + "\n" + line("segunda") + "\n")
    # Um evento já foi recebido pelo watcher anterior, sem ledger de importação.
    db._insert_task_event("jsonl:user", None, "teste", None, json.loads(line("segunda")), line("segunda"))
    with patch("services.claude_runtime.read_runtime", AsyncMock(return_value=ClaudeRuntime(SID, "idle"))):
        await watcher.backfill_current_conversations()
        assert count(db) == 2
        await watcher.backfill_current_conversations()
        assert count(db) == 2
    with path.open("a") as out:
        out.write(line("terceira") + "\n")
    await watcher._process_jsonl(path)
    assert count(db) == 3
    watcher._offsets[str(path)] = 0  # replay de arquivo após restart/truncamento
    await watcher._process_jsonl(path)
    assert count(db) == 3
    assert db._latest_jsonl_session_id("teste") == SID


async def test_nao_executa_tasks_ou_lifecycle_do_historico(tmp_path):
    db, watcher, folder = setup(tmp_path)
    (folder / (SID + ".jsonl")).write_text(line("primeira") + "\n")
    with (patch("services.claude_runtime.read_runtime", AsyncMock(return_value=ClaudeRuntime(SID, "idle"))),
          patch.object(db, "advance_task_from_lifecycle", AsyncMock()) as advance,
          patch.object(db, "update_agent_lifecycle", AsyncMock()) as lifecycle):
        await watcher.backfill_current_conversations()
    advance.assert_not_called()
    lifecycle.assert_not_called()


async def test_sem_processo_atual_nao_escolhe_arquivo_mais_recente(tmp_path):
    db, watcher, folder = setup(tmp_path)
    (folder / (OLD + ".jsonl")).write_text(line("antiga", OLD) + "\n")
    with patch("services.claude_runtime.read_runtime", AsyncMock(return_value=None)):
        await watcher.backfill_current_conversations()
    assert count(db) == 0


async def test_linha_parcial_e_append_entre_backfill_e_watch(tmp_path):
    db, watcher, folder = setup(tmp_path)
    path = folder / (SID + ".jsonl")
    partial = line("segunda")
    path.write_text(line("primeira") + "\n" + partial[:15])
    with patch("services.claude_runtime.read_runtime", AsyncMock(return_value=ClaudeRuntime(SID, "idle"))):
        await watcher.backfill_current_conversations()
    assert count(db) == 1
    with path.open("a") as out:
        out.write(partial[15:] + "\n")
    assert path in watcher._catchup_paths
    await watcher._process_jsonl(path)
    assert count(db) == 2


async def test_replay_cronologico_mesmo_quando_evento_recente_ja_existia(tmp_path):
    db, watcher, folder = setup(tmp_path)
    recent = line("recente", timestamp="2026-10-10T02:00:00Z")
    old = line("anterior", timestamp="2026-10-10T01:00:00Z")
    db._insert_task_event("jsonl:user", None, "teste", None, json.loads(recent), recent)
    (folder / (SID + ".jsonl")).write_text(old + "\n" + recent + "\n")
    with patch("services.claude_runtime.read_runtime", AsyncMock(return_value=ClaudeRuntime(SID, "idle"))):
        await watcher.backfill_current_conversations()
    events = await db.list_jsonl_message_events("teste", session_id=SID, since_id=0, limit=100, newest_first=True)
    assert [event["payload"]["uuid"] for event in events] == ["anterior", "recente"]


async def test_default_marca_eof_sem_backfill_nem_nova_tabela(tmp_path):
    db, watcher, folder = setup(tmp_path, enabled=False)
    path = folder / (SID + ".jsonl")
    path.write_text(line("primeira") + "\n")
    watcher._prepopulate_offsets()
    assert watcher._offsets[str(path)] == path.stat().st_size and count(db) == 0
    with db._connect() as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='jsonl_imports'").fetchone() is None


async def reiniciar(tmp_path):
    db = GrupoBorgesDB(str(tmp_path / "db.sqlite"))
    await db.startup()
    watcher = JsonlWatcher(claude_projects_dir=str(tmp_path / "projects"), db=db,
                           agents=[dict(slug="teste", workspace_path=str(tmp_path / "workspace"))])
    with (patch.object(db, "advance_task_from_lifecycle") as advance,
          patch.object(db, "update_agent_lifecycle") as lifecycle,
          patch.object(db, "touch_agent_run_heartbeat") as heartbeat,
          patch.object(watcher, "_try_detect_checkpoint") as checkpoint,
          patch.object(db, "claim_message_origin") as origin):
        await watcher.start()
        await watcher.stop()
        for effect in (advance, lifecycle, heartbeat, checkpoint, origin):
            effect.assert_not_called()
    return db, watcher


async def feed(db, limit=300):
    events = await db.list_jsonl_message_events("teste", session_id=SID, since_id=0,
                                                limit=limit, newest_first=True)
    return [event["payload"]["uuid"] for event in events]


async def test_reinicio_recupera_intervalo_sem_nova_escrita(tmp_path):
    _, _, folder = setup(tmp_path, enabled=False)
    path = folder / f"{SID}.jsonl"
    path.write_text(line("historico") + "\n")
    db, watcher = await reiniciar(tmp_path)
    assert count(db) == 0
    with path.open("a") as out:
        out.write(line("ao-vivo") + "\n")
    await watcher._process_jsonl(path)
    assert await feed(db) == ["ao-vivo"]

    parcial = line("parcial", timestamp="2026-10-10T02:00:00Z")
    with path.open("a") as out:
        for i in range(130):
            out.write(line(str(i)) + "\n")
        out.write(json.dumps(dict(type="assistant", uuid="fim", sessionId=SID, timestamp="2026-10-10T01:00:00Z",
                                  message=dict(role="assistant", content="pronto", stop_reason="end_turn"))) + "\n")
        out.write(parcial[:15])
    db, watcher = await reiniciar(tmp_path)
    assert count(db) == 132
    assert (await feed(db))[-1] == "fim"
    assert watcher._offsets[str(path)] == path.stat().st_size - len(parcial[:15].encode())
    with path.open("a") as out:
        out.write(parcial[15:] + "\n")
    db, _ = await reiniciar(tmp_path)
    assert count(db) == 133
    assert (await feed(db))[-1] == "parcial"
    db, _ = await reiniciar(tmp_path)
    assert count(db) == 133


async def test_reinicio_falha_no_lote_preserva_cursor_anterior(tmp_path):
    db, _, folder = setup(tmp_path, enabled=False)
    path = folder / f"{SID}.jsonl"
    path.touch()
    await reiniciar(tmp_path)
    lote = "".join(line(str(i)) + "\n" for i in range(128))
    path.write_text(lote + line("uma") + "\n" + line("duas") + "\n")
    with db._connect() as conn:
        conn.execute("""CREATE TRIGGER falha BEFORE INSERT ON task_events
                        WHEN json_extract(NEW.payload, '$.uuid') = 'duas'
                        BEGIN SELECT RAISE(ABORT, 'falha no segundo lote'); END""")
    with pytest.raises(sqlite3.IntegrityError, match="falha no segundo lote"):
        await reiniciar(tmp_path)
    assert count(db) == 128
    assert (await db.load_jsonl_offsets())[str(path)][1] == len(lote.encode())
    with db._connect() as conn:
        conn.execute("DROP TRIGGER falha")
    db, _ = await reiniciar(tmp_path)
    assert (await feed(db))[-2:] == ["uma", "duas"]
    assert count(db) == 130


@pytest.mark.parametrize("troca_inode", [True, False])
async def test_reinicio_detecta_substituicao_ou_truncamento(tmp_path, troca_inode):
    _, _, folder = setup(tmp_path, enabled=False)
    path = folder / f"{SID}.jsonl"
    path.write_text(line("historico") + "\n")
    await reiniciar(tmp_path)
    if troca_inode:
        novo = folder / "novo"
        novo.write_text(line("substituto-maior") + "\n")
        novo.replace(path)
    else:
        path.write_text(line("curto") + "\n")
    db, _ = await reiniciar(tmp_path)
    assert await feed(db) == ["substituto-maior" if troca_inode else "curto"]


async def test_reinicio_preserva_resposta_recente_ja_gravada(tmp_path):
    _, _, folder = setup(tmp_path, enabled=False)
    path = folder / f"{SID}.jsonl"
    path.touch()
    db, _ = await reiniciar(tmp_path)
    recente = line("recente", timestamp="2026-10-10T02:00:00Z")
    db._insert_task_event("jsonl:user", None, "teste", None, json.loads(recente), recente)
    path.write_text(line("anterior") + "\n" + recente + "\n")
    db, _ = await reiniciar(tmp_path)
    assert await feed(db) == ["anterior", "recente"]
    assert await feed(db, limit=1) == ["recente"]


async def test_reinicio_cursor_inclui_recuperada_fora_da_cauda(tmp_path):
    from test_messages_stream import _build_app, _drive_stream

    app, db = _build_app(tmp_path)
    for uuid, hora in [("recente", "02"), ("recuperada", "01")]:
        raw = line(uuid, timestamp=f"2026-10-10T{hora}:00:00Z")
        db._insert_task_event("jsonl:user", None, "daniel", None, json.loads(raw), raw)
    _, _, events = await _drive_stream(app, session_id=SID, recentes=True, limit=1, stop_after="replay-end")
    assert [data["uuid"] for name, data in events if name == "message"] == ["recente"]
    assert events[-1][1]["last_id"] == 2


@pytest.mark.parametrize("leituras", [
    [ClaudeRuntime(None, None)],
    [ClaudeRuntime(OLD, "idle"), ClaudeRuntime(SID, "busy")],
])
async def test_watcher_registro_ilegivel_ou_atrasado_aplica_linha_e_avanca_offset(tmp_path, leituras):
    db, watcher, folder = setup(tmp_path)
    path = folder / f"{SID}.jsonl"
    path.write_text(line("primeira") + "\n")
    with (patch("services.claude_runtime.read_runtime", AsyncMock(side_effect=leituras)),
          patch.object(db, "claim_message_origin", AsyncMock(return_value=None)) as claim):
        await watcher._process_jsonl(path)

    claim.assert_awaited_once()
    agent = await db.get_agent("teste")
    assert (agent["lifecycle_status"], agent["lifecycle_event"]) == ("trabalhando", "jsonl:user")
    with db._connect() as conn:
        assert conn.execute("SELECT jsonl_path FROM agent_state WHERE slug = 'teste'").fetchone()[0] == str(path)
    assert watcher._offsets[str(path)] == path.stat().st_size
    assert count(db) == 1


def crus(db):
    with db._connect() as conn:
        return [tuple(r) for r in conn.execute("SELECT json_extract(payload, '$.uuid'), raw_jsonl IS NULL FROM task_events ORDER BY id")]


async def test_linha_crua_so_fica_no_evento_sem_uuid(tmp_path):
    db, watcher, folder = setup(tmp_path)
    sem_uuid = json.dumps(dict(type="summary", sessionId=SID, summary="oi"))
    path = folder / (SID + ".jsonl")
    path.write_text(line("importada") + "\n" + sem_uuid + "\n")
    with patch("services.claude_runtime.read_runtime", AsyncMock(return_value=ClaudeRuntime(SID, "idle"))):
        await watcher.backfill_current_conversations()
        assert crus(db) == [("importada", 1), (None, 0)]
        watcher._offsets[str(path)] = 0  # sem uuid, a linha crua é o que impede a repetição
        await watcher.backfill_current_conversations()
    assert count(db) == 2


async def test_evento_ao_vivo_e_recuperado_nao_guardam_copia_nem_repetem(tmp_path):
    db, watcher, folder = setup(tmp_path, enabled=False)
    path = folder / (SID + ".jsonl")
    sem_uuid = json.dumps(dict(type="summary", sessionId=SID, summary="oi"))
    await watcher._processar_linha("teste", line("viva"), sessao_ativa=None)
    await watcher._processar_linha("teste", sem_uuid, sessao_ativa=None)
    assert crus(db) == [("viva", 1), (None, 0)]
    lote = [(json.loads(l), l) for l in (line("viva"), sem_uuid, line("nova"))]
    for _ in range(2):  # o lote recuperado repete os dois ao vivo e a si mesmo
        await db.save_jsonl_offsets([(str(path), 1, 10)], slug="teste", events=lote)
    assert crus(db) == [("viva", 1), (None, 0), ("nova", 1)]
