"""Confirmação observável do envio tmux, sem tocar em panes da frota."""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import logging
import sqlite3
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import tmux_driver

#: Cerca de memória que todo lançamento carrega desde o OOM do pavan (07/08/2026).
#: Escrita à mão de propósito — montar a partir de `tmux_driver` faria o teste
#: concordar sozinho com qualquer valor que o módulo passasse a usar.
CERCA = (
    "systemd-run --user --scope --slice=borges-frota.slice "
    "-p MemoryHigh=1500M -- "
)


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch) -> str:
    raiz = tmp_path / "repos"
    pasta = raiz / "grupo_borges"
    pasta.mkdir(parents=True)
    monkeypatch.setattr(tmux_driver, "_REPOS_ROOT", raiz)
    monkeypatch.setenv("GB_ALLOWED_WORKSPACE_ROOTS", str(raiz))
    return str(pasta)


class _FakePane:
    pane_current_command = "claude"
    pane_height = 4
    pane_width = 80

    def __init__(
        self,
        payload: str,
        *,
        enter_succeeds_on: int | None = 1,
        unknown_before_readable: int = 0,
        unknown_after_paste: int = 0,
        unknown_after_enter: int = 0,
        replacement_on_enter: str | None = None,
        paste_returncode: int = 0,
    ) -> None:
        self.payload = payload
        self.visible_text = payload
        self.enter_succeeds_on = enter_succeeds_on
        self.unknown_remaining = unknown_before_readable
        self.unknown_after_paste = unknown_after_paste
        self.unknown_after_enter = unknown_after_enter
        self.replacement_on_enter = replacement_on_enter
        self.paste_returncode = paste_returncode
        self.state = "empty"
        self.enter_count = 0
        self.paste_count = 0
        self.paste_args: tuple[str, ...] = ()
        self.clear_count = 0
        self.escape_count = 0
        self.respawn_calls: list[tuple[str, ...]] = []

    def cmd(self, *args: str) -> SimpleNamespace:
        if args[:2] == ("send-keys", "C-u"):
            self.state = "empty"
            self.visible_text = ""
            self.clear_count += 1
        elif args and args[0] == "paste-buffer":
            if self.paste_returncode:
                return SimpleNamespace(
                    returncode=self.paste_returncode,
                    stdout=[],
                    stderr=["paste falhou"],
                )
            self.state = "armed"
            self.visible_text = self.payload
            self.paste_count += 1
            self.paste_args = args
            self.unknown_remaining = self.unknown_after_paste
        elif args[:2] == ("send-keys", "Enter"):
            self.enter_count += 1
            self.unknown_remaining = self.unknown_after_enter
            if self.replacement_on_enter is not None:
                self.state = "armed"
                self.visible_text = self.replacement_on_enter
            elif self.enter_succeeds_on is not None and self.enter_count >= self.enter_succeeds_on:
                self.state = "empty"
                self.visible_text = ""
        elif args[:2] == ("send-keys", "Escape"):
            self.escape_count += 1
        elif args and args[0] == "display-message":
            if self.unknown_remaining:
                self.unknown_remaining -= 1
                return SimpleNamespace(returncode=0, stdout=[])
            cursor_x = 2 if self.state == "empty" else 2 + len(self.visible_text)
            return SimpleNamespace(returncode=0, stdout=[f"{cursor_x}\t1"])
        elif args and args[0] == "respawn-pane":
            self.respawn_calls.append(args)
            return SimpleNamespace(returncode=0, stdout=[], stderr=[])
        return SimpleNamespace(returncode=0, stdout=[], stderr=[])

    def capture_pane(self, **kwargs: object) -> list[str]:
        if self.state == "armed":
            content = self.visible_text
            if content == self.payload and "\n" in content:
                content = "[Pasted text #1 +1 lines]"
            prompt = f"❯ {content}"
        else:
            prompt = "❯\u00a0"
        lines = ["─" * 80, prompt, "─" * 80, "status"]
        if kwargs.get("join_wrapped") is True and isinstance(kwargs.get("start"), int):
            start = int(kwargs["start"])
            end = int(kwargs.get("end", start))
            return lines[start : end + 1]
        return lines


class _OverlayPane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message":
            return SimpleNamespace(returncode=0, stdout=["4\t1"])
        return super().cmd(*args)

    def capture_pane(self, **_kwargs: object) -> list[str]:
        return ["Overlay aberto", "❯ 1. opção", "Enter confirma", "status"]


class _CursorAtStartWhileArmedPane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message" and self.state == "armed":
            return SimpleNamespace(returncode=0, stdout=["2\t1"])
        return super().cmd(*args)


class _BottomBorderOnlyPane(_FakePane):
    pane_height = 3

    def capture_pane(self, **kwargs: object) -> list[str]:
        prompt = f"❯ {self.visible_text}" if self.state == "armed" else "❯\u00a0"
        lines = ["histórico", prompt, "─" * 80]
        if kwargs.get("join_wrapped") is True and isinstance(kwargs.get("start"), int):
            start = int(kwargs["start"])
            end = int(kwargs.get("end", start))
            return lines[start : end + 1]
        return lines


class _DelayedSubmitPane(_FakePane):
    def __init__(self, payload: str, *, clear_after_reads: int) -> None:
        super().__init__(payload, enter_succeeds_on=None)
        self.clear_after_reads = clear_after_reads
        self.reads_after_enter = 0

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message" and self.enter_count:
            self.reads_after_enter += 1
            if self.reads_after_enter >= self.clear_after_reads:
                self.state = "empty"
                self.visible_text = ""
        return super().cmd(*args)


class _PartialPastePane(_FakePane):
    def __init__(self, payload: str) -> None:
        super().__init__(payload)
        self.partial_reads = 0

    def cmd(self, *args: str) -> SimpleNamespace:
        result = super().cmd(*args)
        if args and args[0] == "paste-buffer":
            self.visible_text = self.payload[:5]
        if args and args[0] == "display-message" and self.state == "armed":
            self.partial_reads += 1
            if self.partial_reads >= 5:
                self.visible_text = self.payload
        return result


class _ModoDois004DesligadoPane(_FakePane):
    """Reproduz a regra do tmux medida no CC real (v2.1.226), payload de 2 linhas.

    Com o modo 2004 desligado — CC em turno, modal aberto — o `-p` não emite
    marcador nenhum e o tmux converte cada \\n do buffer em \\r. Num CLI
    interativo cada \\r é Enter: a mensagem é submetida em pedaços. Medido:
    sem `-p` e sem `-r`, "PROVA linha um" saiu sozinha e "PROVA linha dois"
    atrás dela, duas mensagens onde era uma. Com `-r`, as duas linhas ficam
    íntegras no input e nada é submetido até o `send-keys Enter` do driver.
    """

    def __init__(self, payload: str) -> None:
        super().__init__(payload)
        self.submissoes_precoces = 0

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "paste-buffer" and not self.paste_returncode:
            resultado = super().cmd(*args)
            if "-r" not in args:
                partido = self.payload.split("\n")
                self.submissoes_precoces = len([p for p in partido[:-1] if p])
                self.visible_text = partido[-1]
                self.state = "armed" if partido[-1] else "empty"
            return resultado
        return super().cmd(*args)


class _ClearNoOpPane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args[:2] == ("send-keys", "C-u"):
            self.clear_count += 1
            return SimpleNamespace(returncode=0, stdout=[], stderr=[])
        return super().cmd(*args)


class _SoftWrappedPane(_FakePane):
    pane_height = 4

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message":
            cursor_x = 2 if self.state == "empty" else 20
            cursor_y = 1 if self.state == "empty" else 2
            return SimpleNamespace(returncode=0, stdout=[f"{cursor_x}\t{cursor_y}"])
        return super().cmd(*args)

    def capture_pane(self, **kwargs: object) -> list[str]:
        if kwargs.get("join_wrapped") is True:
            content = self.visible_text if self.state == "armed" else ""
            return [f"❯ {content}"]
        if self.state == "armed":
            return ["histórico", f"❯ {self.visible_text[:8]}", self.visible_text[8:], "─" * 80]
        return ["histórico", "❯\u00a0", "", "─" * 80]


class _HardMultilinePane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args[:2] == ("send-keys", "C-u") and "\n" in self.visible_text:
            self.visible_text = (
                self.visible_text.removesuffix("\n")
                if self.visible_text.endswith("\n")
                else self.visible_text.rpartition("\n")[0] + "\n"
            )
            self.clear_count += 1
            return SimpleNamespace(returncode=0, stdout=[], stderr=[])
        return super().cmd(*args)

    def capture_pane(self, **kwargs: object) -> list[str]:
        if self.state != "armed":
            return super().capture_pane(**kwargs)
        lines = ["histórico", *f"❯ {self.visible_text}".split("\n"), "─" * 80]
        if isinstance(kwargs.get("start"), int) and kwargs.get("join_wrapped") is True:
            start = int(kwargs["start"])
            end = int(kwargs.get("end", start))
            return lines[start : end + 1]
        return lines


class _SingleRowScrolledPane(_FakePane):
    pane_width = 80

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message" and self.state == "armed":
            return SimpleNamespace(returncode=0, stdout=["79\t1"])
        return super().cmd(*args)


class _PaddedCapturePane(_BottomBorderOnlyPane):
    def capture_pane(self, **kwargs: object) -> list[str]:
        if kwargs.get("join_wrapped") is True:
            content = self.visible_text if self.state == "armed" else ""
            return [f"❯ {content}".ljust(220)]
        return super().capture_pane(**kwargs)


class _StyledCapturePane(_FakePane):
    def __init__(self, prompt: str, *, cursor_x: int) -> None:
        super().__init__("")
        self.prompt = prompt
        self.cursor_x = cursor_x
        self.capture_calls: list[dict[str, object]] = []

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message":
            return SimpleNamespace(returncode=0, stdout=[f"{self.cursor_x}\t1"])
        return super().cmd(*args)

    def capture_pane(self, **kwargs: object) -> list[str]:
        self.capture_calls.append(kwargs)
        lines = ["─" * 80, self.prompt, "─" * 80, "status"]
        if kwargs.get("join_wrapped") is True:
            return [self.prompt]
        return lines


class _EscapeCaptureFailurePane(_BottomBorderOnlyPane):
    def capture_pane(self, **kwargs: object) -> list[str]:
        if kwargs.get("escape_sequences") is True:
            raise AttributeError("capture-pane -e indisponível")
        return super().capture_pane(**kwargs)


class _EnterErrorPane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args[:2] == ("send-keys", "Enter"):
            return SimpleNamespace(returncode=1, stdout=[], stderr=["enter falhou"])
        return super().cmd(*args)


class _EscapeErrorPane(_FakePane):
    def cmd(self, *args: str) -> SimpleNamespace:
        if args[:2] == ("send-keys", "Escape"):
            return SimpleNamespace(returncode=1, stdout=[], stderr=["escape falhou"])
        return super().cmd(*args)


class _BrokenCapturePane(_FakePane):
    def capture_pane(self, **_kwargs: object) -> list[str]:
        raise AttributeError("pane desapareceu")


class _BootstrapPane(_FakePane):
    def __init__(self) -> None:
        super().__init__("")
        self.sent_commands: list[str] = []
        self.visible_context: str | None = None

    def send_keys(self, command: str) -> None:
        self.sent_commands.append(command)

    def capture_pane(self, **_kwargs: object) -> list[str]:
        lines = ["Claude Code v2.0"]
        if self.visible_context:
            lines.append(self.visible_context)
        return lines


class _RelaunchPane(_FakePane):
    pane_height = 7
    pane_width = 220

    def __init__(
        self,
        anchor: str,
        *,
        show_anchor: bool = True,
        show_banner: bool = True,
    ) -> None:
        super().__init__("")
        self.anchor = anchor
        self.show_anchor = show_anchor
        self.show_banner = show_banner
        self.launched = False
        self.sent_commands: list[tuple[str, bool]] = []
        self.entered = 0
        self.window = SimpleNamespace(window_id="@replacement")
        self.pane_pid = 222

    def send_keys(self, command: str, *, enter: bool = True) -> None:
        self.sent_commands.append((command, enter))

    def enter(self) -> None:
        self.entered += 1
        self.launched = True

    def refresh(self) -> None:
        return None

    def cmd(self, *args: str) -> SimpleNamespace:
        if args and args[0] == "display-message":
            return SimpleNamespace(returncode=0, stdout=["2\t4"])
        return super().cmd(*args)

    def capture_pane(self, **kwargs: object) -> list[str]:
        if not self.launched:
            return ["$ "]
        context = self.anchor if self.show_anchor else "conversa diferente"
        lines = [
            "Claude Code v2.1.220" if self.show_banner else "histórico retomado",
            f"❯ {context}",
            "● resposta anterior",
            "─" * self.pane_width,
            "❯\u00a0",
            "─" * self.pane_width,
            "Opus 4.8",
        ]
        if isinstance(kwargs.get("start"), int):
            start = int(kwargs["start"])
            end = int(kwargs.get("end", start))
            return lines[start : end + 1]
        return lines


class _RelaunchServer:
    socket_name = None

    def __init__(
        self,
        old_pane: _BootstrapPane,
        replacement_pane: _RelaunchPane,
        *,
        kill_old_returncode: int = 0,
        old_disappears_on_kill_error: bool = False,
    ) -> None:
        old_pane.window = SimpleNamespace(window_id="@old")
        old_pane.pane_pid = 111
        self.old_pane = old_pane
        self.replacement_pane = replacement_pane
        self.active_pane = old_pane
        self.kill_old_returncode = kill_old_returncode
        self.old_disappears_on_kill_error = old_disappears_on_kill_error
        self.window_ids = {"@old"}
        self.commands: list[tuple[str, ...]] = []
        self.env_calls: list[tuple[str, str | None]] = []
        self.sessions = SimpleNamespace(get=self._get_session)

    def _get_session(self, **_kwargs: object) -> SimpleNamespace:
        windows = SimpleNamespace(
            get=lambda **_window_kwargs: SimpleNamespace(
                active_pane=self.replacement_pane
            )
        )
        return SimpleNamespace(
            active_pane=self.active_pane,
            windows=windows,
            set_environment=lambda name, value: self.env_calls.append(
                (name, value)
            ),
            unset_environment=lambda name: self.env_calls.append((name, None)),
        )

    def has_session(self, _session_name: str) -> bool:
        return True

    def cmd(self, *args: str) -> SimpleNamespace:
        self.commands.append(args)
        if args and args[0] == "new-window":
            self.window_ids.add("@replacement")
            return SimpleNamespace(
                returncode=0,
                stdout=["@replacement\t%replacement"],
                stderr=[],
            )
        if args[:3] == ("kill-window", "-t", "@old"):
            if self.kill_old_returncode == 0:
                self.active_pane = self.replacement_pane
                self.window_ids.remove("@old")
            elif self.old_disappears_on_kill_error:
                self.active_pane = self.replacement_pane
                self.window_ids.remove("@old")
            return SimpleNamespace(
                returncode=self.kill_old_returncode,
                stdout=[],
                stderr=["kill falhou"] if self.kill_old_returncode else [],
            )
        if args[:3] == ("kill-window", "-t", "@replacement"):
            self.window_ids.remove("@replacement")
        if args and args[0] == "list-windows":
            return SimpleNamespace(
                returncode=0,
                stdout=sorted(self.window_ids),
                stderr=[],
            )
        return SimpleNamespace(returncode=0, stdout=[], stderr=[])


class _FakeServer:
    socket_name = None

    def __init__(self, pane: _FakePane) -> None:
        self.deleted_buffers: list[str] = []
        self.sessions = SimpleNamespace(get=lambda **_kwargs: SimpleNamespace(active_pane=pane))

    def has_session(self, _session_name: str) -> bool:
        return True

    def cmd(self, *_args: str) -> SimpleNamespace:
        if _args and _args[0] == "delete-buffer":
            self.deleted_buffers.append(_args[-1])
        return SimpleNamespace(returncode=0, stdout=[], stderr=[])


def _driver_patches(pane: _FakePane, *, server: _FakeServer | None = None):
    completed = SimpleNamespace(returncode=0, stdout="", stderr="")
    return (
        patch("services.tmux_driver._server_for", return_value=server or _FakeServer(pane)),
        patch("services.tmux_driver.subprocess.run", return_value=completed),
        patch.object(tmux_driver, "_PRE_PASTE_CONFIRM_TIMEOUT_S", 0.25),
        patch.object(tmux_driver, "_SUBMIT_CONFIRM_TIMEOUT_S", 0.25),
        patch.object(tmux_driver, "_RECOVERY_STEP_TIMEOUT_S", 0.05),
        patch.object(tmux_driver, "_SUBMIT_POLL_INTERVAL_S", 0.001),
        patch.object(tmux_driver, "_SUBMIT_ENTER_RETRY_INTERVAL_S", 0.02),
    )


def _send(
    pane: _FakePane,
    text: str | None = None,
    *,
    session_name: str = "pane-teste",
) -> bool:
    """Só o "entregou ou não" — quem mede desfecho e motivo usa `_entrega`."""
    return _entrega(pane, text, session_name=session_name).delivered


def _entrega(
    pane: _FakePane,
    text: str | None = None,
    *,
    session_name: str = "pane-teste",
    **opcoes: bool,
) -> tmux_driver.DeliveryResult:
    patches = _driver_patches(pane)
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patches[6],
    ):
        return tmux_driver._send_message_sync(session_name, text or pane.payload, **opcoes)


def _recover(
    pane: _FakePane, *, session_name: str = "pane-teste"
) -> dict[str, bool | int | str]:
    patches = _driver_patches(pane)
    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patches[6],
    ):
        return tmux_driver._recover_input_sync(session_name)


def test_send_retries_unknown_snapshots_until_input_stabilizes() -> None:
    pane = _FakePane(
        "mensagem de teste",
        unknown_before_readable=3,
        unknown_after_paste=3,
        unknown_after_enter=3,
    )

    assert _send(pane) is True
    assert pane.paste_count == 1
    assert pane.enter_count == 1


def test_delivery_telemetry_uses_temporary_database(tmp_path: Path) -> None:
    from config import get_settings

    caminho = Path(get_settings().db_path)
    # Falha antes de qualquer envio se a cerca da bancada regredir.
    assert caminho.is_relative_to(tmp_path)
    assert _send(_FakePane("mensagem de teste")) is True
    with sqlite3.connect(caminho) as conn:
        assert conn.execute(
            "SELECT session_name, outcome FROM delivery_attempts"
        ).fetchall() == [("pane-teste", "entregue")]


@pytest.mark.parametrize("modo", ["entregue", "armado", "alheio", "ocupado"])
def test_delivery_telemetry_records_metadata_without_message_text(modo: str) -> None:
    from config import get_settings

    raw = "pedido privado\r\ncom acentuação\x1b"
    sanitized = "pedido privado\ncom acentuação"
    alheio = "sugestão " * 25
    pane = _FakePane(
        sanitized,
        enter_succeeds_on=2 if modo == "entregue" else None,
        replacement_on_enter=alheio if modo == "alheio" else None,
    )
    if modo == "ocupado":
        pane.state = "armed"
        pane.visible_text = alheio
    resultado = _entrega(pane, raw)

    with sqlite3.connect(get_settings().db_path) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute("SELECT * FROM delivery_attempts").fetchone())
    assert row["text_hash"] == hashlib.sha256(sanitized.encode()).hexdigest()[:16]
    assert row["text_length"] == len(sanitized)
    assert row["is_multiline"] == 1
    assert row["enter_attempts"] == pane.enter_count == {
        "entregue": 2, "armado": 3, "alheio": 1, "ocupado": 0,
    }[modo]
    assert row["reason"] == resultado.reason
    assert row["last_snapshot_state"] == ("empty" if modo == "entregue" else "armed")
    assert row["last_snapshot_excerpt"] == {
        "entregue": "", "armado": "[payload omitido]",
        "alheio": alheio[:120], "ocupado": alheio[:120],
    }[modo]
    assert "pedido privado" not in repr(row)


def test_delivery_telemetry_omits_partial_payload_from_snapshot() -> None:
    from config import get_settings

    texto = "conteúdo privado da mensagem " * 15
    telemetry = tmux_driver._DeliveryTelemetry(texto)
    telemetry.observe(tmux_driver._PaneInputSnapshot("armed", texto[:100]))
    tmux_driver._anota_tentativa("parcial", "incerto", "paste_nao_confirmado", telemetry)

    with sqlite3.connect(get_settings().db_path) as conn:
        assert conn.execute("SELECT last_snapshot_excerpt FROM delivery_attempts").fetchone() == (
            "[payload omitido]",
        )


def test_send_waits_through_foreign_content_after_multiline_submission() -> None:
    class _SuggestionThenEmptyPane(_FakePane):
        suggestion_frames = 0

        def capture_pane(self, **kwargs: object) -> list[str]:
            if self.enter_count:
                self.suggestion_frames += 1
                if self.suggestion_frames >= 4:
                    self.state = "empty"
                    self.visible_text = ""
            return super().capture_pane(**kwargs)

    pane = _SuggestionThenEmptyPane(
        "primeira linha\nsegunda linha", replacement_on_enter="sugestão do Claude"
    )
    # Dublê também protege o banco ao rodar a reprodução sem a fixture.
    with patch("services.delivery_log.registra_tentativa", return_value=True):
        resultado = _entrega(pane)

    assert resultado.delivered is True
    assert pane.enter_count == 1
    assert pane.clear_count == 0


def test_send_foreign_content_until_deadline_returns_envio_incerto() -> None:
    pane = _FakePane(
        "primeira linha\nsegunda linha", replacement_on_enter="mensagem enfileirada"
    )
    inicio = time.monotonic()
    with patch("services.delivery_log.registra_tentativa", return_value=True):
        resultado = _entrega(pane)

    assert time.monotonic() - inicio >= 0.25
    assert (resultado.outcome, resultado.reason) == ("uncertain", "envio_incerto")
    assert resultado.safe_to_resend is False
    assert resultado.message == "Não deu para confirmar — confira na conversa"
    assert pane.enter_count == 1
    assert pane.clear_count == 0
    assert pane.visible_text == "mensagem enfileirada"


def test_encerrar_em_codex_nativo_entrega_texto() -> None:
    pane = _FakePane("Sessão encerrada.\nSalvar memória e relatar.")
    pane.pane_current_command = "codex"
    assert _send(pane) is True
    assert pane.enter_count == 1


class _ArmadaDeRelancePane(_FakePane):
    """O CC redesenhando depois do `/clear`: algumas leituras saem `armed`
    antes da caixa vazia aparecer."""

    def __init__(self, payload: str, *, leituras_armadas: int) -> None:
        super().__init__(payload)
        self.state = "armed"
        self.visible_text = "redesenho"
        self.leituras_armadas = leituras_armadas

    def capture_pane(self, **kwargs: object) -> list[str]:
        if self.paste_count == 0 and self.state == "armed":
            if self.leituras_armadas:
                self.leituras_armadas -= 1
            else:
                self.state = "empty"
                self.visible_text = ""
        return super().capture_pane(**kwargs)


def test_send_waits_out_a_transient_armed_frame_before_paste() -> None:
    pane = _ArmadaDeRelancePane("/rename conversa nova", leituras_armadas=3)

    assert _send(pane) is True
    assert pane.paste_count == 1
    assert pane.clear_count == 0


def test_send_handles_busy_pane_and_retries_lost_first_enter() -> None:
    pane = _FakePane("pane ocupada", enter_succeeds_on=2, unknown_after_paste=5)

    assert _send(pane) is True
    assert pane.enter_count == 2
    assert pane.state == "empty"


def test_send_waits_for_delayed_submit_before_retrying_enter() -> None:
    pane = _DelayedSubmitPane("pane lenta", clear_after_reads=6)

    assert _send(pane) is True
    assert pane.enter_count == 1


def test_send_accepts_real_layout_with_only_bottom_input_border() -> None:
    pane = _BottomBorderOnlyPane("layout real")

    assert _send(pane) is True


def test_snapshot_removes_tui_padding_without_changing_input() -> None:
    pane = _PaddedCapturePane("texto humano")
    pane.state = "armed"

    snapshot = tmux_driver._capture_input_snapshot(pane)

    assert snapshot == tmux_driver._PaneInputSnapshot("armed", "texto humano")


def test_snapshot_treats_real_claude_placeholder_capture_as_empty() -> None:
    pane = _StyledCapturePane(
        '\x1b[39m❯ \x1b[2mTry "create a util logging.py that..."\x1b[0m',
        cursor_x=2,
    )

    snapshot = tmux_driver._capture_input_snapshot(pane)

    assert snapshot == tmux_driver._PaneInputSnapshot(
        "empty", 'Try "create a util logging.py that..."'
    )
    assert all(call["escape_sequences"] is True for call in pane.capture_calls)


def test_snapshot_keeps_real_human_input_capture_armed() -> None:
    pane = _StyledCapturePane("\x1b[39m❯ texto humano de teste", cursor_x=23)

    snapshot = tmux_driver._capture_input_snapshot(pane)

    assert snapshot == tmux_driver._PaneInputSnapshot("armed", "texto humano de teste")


def test_payload_confirmado_quando_cc_troca_o_path_por_image_n() -> None:
    """Captura real: o CC engole o path da imagem e mostra `[Image #N]`.

    Sem isto o paste nunca é observado, o Enter não chega a ser enviado e o
    envelope fica largado no input do agente.
    """
    texto = (
        "Imagem enviada via cockpit:\n"
        "/home/clawd/repos/grupo_borges/apps/api/uploads/agents/felipe/1786-0d5d.png\n"
        "Caption: prova do fix"
    )
    snapshot = tmux_driver._PaneInputSnapshot(
        "armed",
        "[Image #1]Imagem enviada via cockpit:\nCaption: prova do fix",
    )

    assert tmux_driver._snapshot_contains_payload(snapshot, texto) is True


def test_payload_com_image_n_de_outro_texto_nao_confirma() -> None:
    texto = (
        "Imagem enviada via cockpit:\n"
        "/home/clawd/repos/grupo_borges/apps/api/uploads/agents/felipe/1786-0d5d.png\n"
        "Caption: prova do fix"
    )
    snapshot = tmux_driver._PaneInputSnapshot(
        "armed", "[Image #1]outra coisa que o Rica digitou"
    )

    assert tmux_driver._snapshot_contains_payload(snapshot, texto) is False


def test_snapshot_understands_combined_dim_and_intensity_resets() -> None:
    for dim_sequence, reset_sequence in (("0;2", "0"), ("2;39", "22")):
        pane = _StyledCapturePane(
            f"\x1b[39m❯ \x1b[{dim_sequence}mplaceholder\x1b[{reset_sequence}m",
            cursor_x=2,
        )

        assert tmux_driver._capture_input_snapshot(pane) == (
            "empty",
            "placeholder",
        )


def test_snapshot_keeps_mixed_dim_and_non_dim_content_armed() -> None:
    pane = _StyledCapturePane(
        "\x1b[39m❯ \x1b[2mplaceholder \x1b[22mtexto humano",
        cursor_x=2,
    )

    assert tmux_driver._capture_input_snapshot(pane) == (
        "armed",
        "placeholder texto humano",
    )


def test_snapshot_does_not_mistake_truecolor_mode_for_dim() -> None:
    pane = _StyledCapturePane(
        "\x1b[39m❯ \x1b[38;2;100;120;140mtexto humano",
        cursor_x=2,
    )

    assert tmux_driver._capture_input_snapshot(pane) == ("armed", "texto humano")


def test_snapshot_falls_back_to_old_behavior_when_sgr_capture_fails() -> None:
    pane = _EscapeCaptureFailurePane("texto humano")
    pane.state = "armed"

    assert tmux_driver._capture_input_snapshot(pane) == ("armed", "texto humano")


def test_send_treats_partial_paste_render_as_transient() -> None:
    pane = _PartialPastePane("payload completo e comprido")

    assert _send(pane) is True


def test_send_paste_carrega_p_e_r_na_ordem_do_tmux() -> None:
    """Crava a lista de args, não só a presença do comando.

    O fake antigo só olhava `args[0] == "paste-buffer"`, então a falta do `-r`
    passava por 41 testes verdes sem ninguém ver.
    """
    pane = _FakePane("payload cockpit")

    assert _send(pane) is True
    assert pane.paste_args[:4] == ("paste-buffer", "-d", "-p", "-r")
    assert pane.paste_args[4] == "-b"


def test_send_entrega_multilinha_inteira_com_bracketed_paste_desligado() -> None:
    """A metade que importa: o envelope não pode ser partido em N mensagens."""
    pane = _ModoDois004DesligadoPane("PROVA linha um\nPROVA linha dois")

    assert _send(pane) is True
    assert pane.submissoes_precoces == 0, "o paste submeteu sozinho — mensagem partida"
    assert pane.enter_count == 1, "quem submete é o driver, uma vez, com tudo no campo"


def test_send_sem_r_partiria_a_mensagem_no_modo_degradado() -> None:
    """O contrafactual: sem `-r` o fake parte, e o envio deixa de se provar.

    Sem este teste, `_ModoDois004DesligadoPane` seria um cenário que nunca
    falha — um fake que só confirma o que já passa não prova nada.
    """
    pane = _ModoDois004DesligadoPane("PROVA linha um\nPROVA linha dois")

    with patch.object(
        tmux_driver,
        "_paste_loaded_buffer",
        lambda p, buf, delete_after=True: p.cmd("paste-buffer", "-d", "-p", "-b", buf).returncode
        == 0,
    ):
        entrega = _entrega(pane)

    assert entrega.delivered is False
    assert pane.submissoes_precoces == 1, "a primeira linha teria ido sozinha ao agente"


def test_send_detects_nonzero_paste_returncode() -> None:
    pane = _FakePane("não colar", paste_returncode=1)

    assert _send(pane) is False
    assert pane.enter_count == 0


def test_send_revalidates_empty_after_buffer_load() -> None:
    pane = _FakePane("payload cockpit")
    server = _FakeServer(pane)

    def load_then_human_types(_server: _FakeServer, _text: str) -> str:
        pane.state = "armed"
        pane.visible_text = "rascunho humano"
        return "buffer-teste"

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._load_tmux_buffer", side_effect=load_then_human_types),
        patch.object(tmux_driver, "_PRE_PASTE_CONFIRM_TIMEOUT_S", 0.02),
        patch.object(tmux_driver, "_SUBMIT_POLL_INTERVAL_S", 0.001),
    ):
        delivered = tmux_driver._send_message_sync("pane-teste", pane.payload).delivered

    assert delivered is False
    assert pane.visible_text == "rascunho humano"
    assert pane.paste_count == 0
    assert pane.clear_count == 0


def test_visible_text_is_armed_even_when_cursor_reports_start_of_prompt() -> None:
    pane = _CursorAtStartWhileArmedPane("cursor dessincronizado", enter_succeeds_on=2)

    assert _send(pane) is True
    assert pane.enter_count == 2


def test_send_returns_false_and_clears_only_own_payload_after_retry_cap() -> None:
    pane = _FakePane("mensagem pendurada", enter_succeeds_on=None)

    assert _send(pane) is False
    assert pane.enter_count == tmux_driver._SUBMIT_MAX_ENTER_ATTEMPTS
    assert pane.state == "empty"
    assert pane.clear_count == 1


def test_send_does_not_invent_transcript_proof_when_baseline_was_unreadable() -> None:
    pane = _FakePane("mensagem antiga", enter_succeeds_on=None)
    patches = _driver_patches(pane)
    count_calls = 0

    def unreadable_then_old_prompt(*_args: object) -> int | None:
        nonlocal count_calls
        count_calls += 1
        return None if count_calls == 1 else 1

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patches[6],
        patch(
            "services.tmux_driver._count_payload_prompt_lines",
            side_effect=unreadable_then_old_prompt,
        ),
    ):
        delivered = tmux_driver._send_message_sync("pane-teste", pane.payload).delivered

    assert delivered is False


def test_send_never_clears_or_replaces_human_text_already_armed() -> None:
    pane = _FakePane("payload cockpit")
    pane.state = "armed"
    pane.visible_text = "rascunho digitado por pessoa"

    result = _entrega(pane)

    assert (result.outcome, result.reason) == ("refused", "input_ocupado_ou_travado")
    assert pane.visible_text == "rascunho digitado por pessoa"
    assert pane.clear_count == 0
    assert pane.paste_count == 0
    assert pane.enter_count == 0


@pytest.mark.parametrize("rascunho,limpezas", [("s", 1), ("linha 1\nlinha 2", 3)])
def test_send_limpa_campo_armado_quando_solicitado(rascunho, limpezas, caplog) -> None:
    pane = _HardMultilinePane("/compact")
    pane.state = "armed"
    pane.visible_text = rascunho

    result = _entrega(pane, limpar_campo=True)

    assert result.delivered
    assert (pane.clear_count, pane.paste_count, pane.enter_count) == (limpezas, 1, 1)
    assert any(
        record.levelno == logging.WARNING
        and "pane-teste" in record.getMessage()
        and repr(rascunho) in record.getMessage()
        for record in caplog.records
    )


def test_limpar_campo_nao_apaga_digitacao_que_chega_depois_do_campo_vazio() -> None:
    # A segunda leitura antes do paste fecha a corrida com uma pessoa digitando:
    # o campo estava vazio, então o que apareceu é dela — recusa, não limpa.
    pane = _FakePane("/compact")
    patches = _driver_patches(pane)

    def pessoa_digita(*_args: object) -> int:
        pane.state = "armed"
        pane.visible_text = "texto que o Rica começou agora"
        return 0

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patches[6],
        patch("services.tmux_driver._count_payload_prompt_lines", side_effect=pessoa_digita),
    ):
        result = tmux_driver._send_message_sync("pane-teste", "/compact", limpar_campo=True)

    assert (result.outcome, result.reason) == ("refused", "input_ocupado_ou_travado")
    assert pane.visible_text == "texto que o Rica começou agora"
    assert (pane.clear_count, pane.paste_count) == (0, 0)


def test_send_recusa_se_campo_continua_armado_apos_limpeza() -> None:
    pane = _ClearNoOpPane("/compact")
    pane.state = "armed"
    pane.visible_text = "s"

    result = _entrega(pane, limpar_campo=True)

    assert (result.outcome, result.reason) == ("refused", "input_ocupado_ou_travado")
    assert 1 < pane.clear_count <= 32
    assert (pane.paste_count, pane.enter_count) == (0, 0)


def test_send_occupied_input_marks_channel_blocked_and_logs_error(caplog) -> None:
    pane = _FakePane("payload cockpit")
    pane.state = "armed"
    pane.visible_text = "relato humano que não pode ser apagado"

    with caplog.at_level(logging.ERROR, logger="services.tmux_driver"):
        delivered = _send(pane, session_name="pane-ocupado-sinal")

    channel = tmux_driver.get_delivery_channel_state("pane-ocupado-sinal")
    assert delivered is False
    assert channel["estado"] == "bloqueado"
    assert channel["entregando"] is False
    assert channel["outcome"] == "refused"
    assert channel["safe_to_resend"] is True
    assert channel["motivo"] == "input_ocupado_ou_travado"
    assert channel["recusas_consecutivas"] == 1
    assert channel["bloqueado_ha_segundos"] >= 0
    assert channel["acao_recomendada"] == (
        "Use 'Destravar agente' antes de enviar novamente."
    )
    assert "slug=pane-ocupado-sinal" in caplog.text
    assert "motivo=input_ocupado_ou_travado" in caplog.text
    assert "recusas_consecutivas=1" in caplog.text

    assert _send(pane, session_name="pane-ocupado-sinal") is False
    repeated = tmux_driver.get_delivery_channel_state("pane-ocupado-sinal")
    assert repeated["recusas_consecutivas"] == 2


def test_entrega_devolve_os_tres_desfechos_e_nao_so_dois() -> None:
    """O caminho feliz e os dois modos de falha, na mesma prova.

    Um teste que só checasse a recusa seria satisfeito por quebrar a função.
    """
    entregue = _entrega(_FakePane("payload cockpit"))
    assert (entregue.outcome, entregue.reason) == ("delivered", None)
    assert entregue.delivered is True
    assert entregue.safe_to_resend is False, "não se reenvia o que já chegou"

    ocupado = _FakePane("payload cockpit")
    ocupado.state = "armed"
    ocupado.visible_text = "rascunho humano"
    recusado = _entrega(ocupado, session_name="pane-desfecho-recusa")
    assert recusado.outcome == "refused"
    assert recusado.reason == "input_ocupado_ou_travado"
    assert recusado.safe_to_resend is True, "nada foi colado: reenviar é seguro"
    assert recusado.message == "O campo de mensagem do agente está ocupado ou travado."

    sem_confirmar = _FakePane("payload cockpit", enter_succeeds_on=None)
    incerto = _entrega(sem_confirmar, session_name="pane-desfecho-incerto")
    assert incerto.outcome == "uncertain"
    assert incerto.reason == "envio_nao_confirmado"
    assert incerto.delivered is False
    assert incerto.safe_to_resend is False, (
        "o texto foi colado e o Enter foi dado: reenviar duplicaria a mensagem no agente"
    )
    canal_incerto = tmux_driver.get_delivery_channel_state("pane-desfecho-incerto")
    assert canal_incerto["outcome"] == "uncertain"
    assert canal_incerto["safe_to_resend"] is False


def test_todo_motivo_de_recusa_tem_desfecho_e_frase() -> None:
    """A régua nova não pode deixar motivo órfão quando alguém acrescentar um."""
    for motivo in tmux_driver._DELIVERY_FAILURE_MESSAGES:
        resultado = tmux_driver.DeliveryResult(
            outcome="refused" if motivo in tmux_driver._REFUSALS_BEFORE_PASTE else "uncertain",
            reason=motivo,
        )
        assert resultado.message != "Falha desconhecida no canal."
    # Os cinco de antes do paste são os únicos seguros para reenvio automático.
    assert tmux_driver._REFUSALS_BEFORE_PASTE < set(tmux_driver._DELIVERY_FAILURE_MESSAGES)


def test_send_never_clears_human_text_that_appears_during_submission() -> None:
    pane = _FakePane(
        "payload cockpit",
        enter_succeeds_on=None,
        replacement_on_enter="novo texto humano",
    )

    assert _send(pane) is False
    assert pane.visible_text == "novo texto humano"
    assert pane.clear_count == 0


def test_send_never_clears_payload_with_human_suffix() -> None:
    pane = _FakePane(
        "payload cockpit",
        enter_succeeds_on=None,
        replacement_on_enter="payload cockpit + complemento humano",
    )

    assert _send(pane) is False
    assert pane.visible_text == "payload cockpit + complemento humano"
    assert pane.clear_count == 0


def test_send_returns_false_when_enter_command_returns_nonzero() -> None:
    pane = _EnterErrorPane("enter rejeitado")

    assert _send(pane) is False
    assert pane.enter_count == 0


def test_send_accepts_multiline_paste_marker_as_armed_input() -> None:
    pane = _FakePane("linha 1\nlinha 2")

    assert _send(pane) is True


def test_send_never_clears_generic_multiline_marker_without_ownership_proof() -> None:
    pane = _FakePane("linha 1\nlinha 2", enter_succeeds_on=None)

    assert _send(pane) is False
    assert pane.clear_count == 0
    assert pane.state == "armed"


def test_long_single_line_can_be_observed_by_pasted_text_marker() -> None:
    snapshot = tmux_driver._PaneInputSnapshot("armed", "[Pasted text #3 +1 lines]")

    assert tmux_driver._snapshot_contains_payload(snapshot, "x" * 1000) is True


def test_send_does_not_paste_or_press_enter_when_overlay_hides_input() -> None:
    pane = _OverlayPane("não deve entrar")

    assert _send(pane) is False
    assert pane.paste_count == 0
    assert pane.enter_count == 0


def test_send_fails_closed_when_pane_capture_disappears() -> None:
    pane = _BrokenCapturePane("não observado")

    assert _send(pane) is False
    assert pane.paste_count == 0
    assert pane.enter_count == 0


def test_recover_reports_empty_at_step_two() -> None:
    pane = _FakePane("irrelevante")

    assert _recover(pane) == {"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"}


@pytest.mark.parametrize(
    ("pane", "expected"),
    [
        (_FakePane("irrelevante"), (2, "input_vazio")),
        (_FakePane("texto armado", enter_succeeds_on=1), (3, "enter")),
        (_FakePane("texto armado", enter_succeeds_on=2), (4, "recolar_enter")),
    ],
)
def test_recover_confirmed_steps_clear_channel_without_claiming_delivery(
    pane: _FakePane,
    expected: tuple[int, str],
) -> None:
    session_name = f"recover-state-{expected[0]}"
    if expected[0] != 2:
        pane.state = "armed"
    tmux_driver._record_delivery_refusal(session_name, "paste_nao_confirmado")

    result = _recover(pane, session_name=session_name)
    channel = tmux_driver.get_delivery_channel_state(session_name)

    assert (result["degrau"], result["acao"]) == expected
    assert result["tmux_delivered"] is True
    assert channel["estado"] == "entregando"
    assert channel["entregando"] is True
    assert channel["outcome"] == "delivered"
    assert channel["safe_to_resend"] is False
    assert channel["motivo"] is None
    assert channel["recusas_consecutivas"] == 0
    assert channel["bloqueado_desde"] is None
    assert channel["bloqueado_ha_segundos"] == 0
    assert channel["acao_recomendada"] == "Nenhuma ação necessária."
    assert channel["mensagem"] == "Canal recuperado; nenhuma nova mensagem foi entregue."


def test_recover_failed_step_keeps_channel_blocked() -> None:
    session_name = "recover-state-failed"
    pane = _HardMultilinePane("linha 1\nlinha 2", enter_succeeds_on=2)
    pane.state = "armed"
    tmux_driver._record_delivery_refusal(session_name, "paste_nao_confirmado")

    result = _recover(pane, session_name=session_name)
    channel = tmux_driver.get_delivery_channel_state(session_name)

    assert result["tmux_delivered"] is False
    assert channel["estado"] == "bloqueado"
    assert channel["entregando"] is False
    assert channel["motivo"] == "paste_nao_confirmado"
    assert channel["recusas_consecutivas"] == 1


def test_recover_never_sends_escape_when_already_empty() -> None:
    """Prompt já vazio desde o início: nenhum Escape é mandado. Mandar um só
    que fosse arriscaria abrir o rewind menu se o Rica repetisse o toque logo
    em seguida (Esc+Esc em sequência é o atalho nativo do Claude Code)."""
    pane = _FakePane("irrelevante")

    assert _recover(pane) == {"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"}
    assert pane.escape_count == 0


def test_recover_stops_escaping_once_input_confirms_empty() -> None:
    """Prova a correção do bug do rewind menu: overlay fecha no 1º Escape, e
    o degrau 1 PARA em vez de mandar mais 2 — dois Escapes seguidos com o
    prompt já vazio é o atalho nativo do Claude Code pra abrir o menu de
    rewind (Esc+Esc, documentado em code.claude.com/docs/en/interactive-mode),
    que deixaria o pane preso num menu que este endpoint não sabe fechar."""
    pane = _FakePane("irrelevante", unknown_before_readable=1)

    assert _recover(pane) == {"tmux_delivered": True, "degrau": 2, "acao": "input_vazio"}
    assert pane.escape_count == 1


def test_recover_submits_armed_text_with_enter_at_step_three() -> None:
    pane = _FakePane("texto humano")
    pane.state = "armed"

    assert _recover(pane) == {"tmux_delivered": True, "degrau": 3, "acao": "enter"}
    assert pane.clear_count == 0


def test_recover_repastes_exact_same_text_at_step_four() -> None:
    pane = _FakePane("texto humano", enter_succeeds_on=2)
    pane.state = "armed"

    assert _recover(pane) == {
        "tmux_delivered": True,
        "degrau": 4,
        "acao": "recolar_enter",
    }
    assert pane.clear_count == 1
    assert pane.paste_count == 1


def test_recover_preserves_leading_whitespace_when_repasting() -> None:
    pane = _FakePane("  texto humano com espacos", enter_succeeds_on=2)
    pane.state = "armed"

    assert _recover(pane)["degrau"] == 4
    assert pane.payload == "  texto humano com espacos"


def test_recover_refuses_unicode_width_without_touching_input() -> None:
    pane = _FakePane("texto com ç", enter_succeeds_on=2)
    pane.state = "armed"

    result = _recover(pane)

    assert result["acao"] == "texto_armado_nao_totalmente_visivel"
    assert pane.clear_count == 0
    assert pane.paste_count == 0


def test_recover_refuses_text_spanning_multiple_visible_rows() -> None:
    pane = _SoftWrappedPane("texto muito longo sem quebra lógica", enter_succeeds_on=2)
    pane.state = "armed"

    result = _recover(pane)

    assert result == {
        "tmux_delivered": False,
        "degrau": 5,
        "acao": "texto_armado_nao_totalmente_visivel",
    }
    assert pane.clear_count == 0
    assert pane.paste_count == 0


def test_recover_refuses_hard_multiline_without_touching_input() -> None:
    pane = _HardMultilinePane("linha 1\nlinha 2", enter_succeeds_on=2)
    pane.state = "armed"

    result = _recover(pane)

    assert result == {
        "tmux_delivered": False,
        "degrau": 5,
        "acao": "texto_armado_nao_totalmente_visivel",
    }
    assert pane.clear_count == 0
    assert pane.paste_count == 0


def test_recover_refuses_single_row_scrolled_input_without_clearing() -> None:
    pane = _SingleRowScrolledPane("sufixo visível", enter_succeeds_on=2)
    pane.state = "armed"

    result = _recover(pane)

    assert result["acao"] == "texto_armado_nao_totalmente_visivel"
    assert pane.clear_count == 0
    assert pane.paste_count == 0


def test_recover_does_not_repaste_until_c_u_is_observed_empty() -> None:
    pane = _ClearNoOpPane("texto humano", enter_succeeds_on=None)
    pane.state = "armed"

    result = _recover(pane)

    assert result["tmux_delivered"] is False
    assert result["degrau"] == 5
    assert result["acao"] == "limpeza_nao_confirmada_buffer_preservado"
    assert str(result["buffer_name"]).startswith("cockpit-dispatch-")
    assert pane.paste_count == 0


def test_recover_returns_buffer_name_when_repaste_fails() -> None:
    pane = _FakePane("texto humano", enter_succeeds_on=2, paste_returncode=1)
    pane.state = "armed"
    server = _FakeServer(pane)
    patches = _driver_patches(pane, server=server)

    with (
        patches[0],
        patches[1],
        patches[2],
        patches[3],
        patches[4],
        patches[5],
        patches[6],
    ):
        result = tmux_driver._recover_input_sync("pane-teste")

    assert result["tmux_delivered"] is False
    assert result["acao"] == "recolagem_falhou_buffer_preservado"
    assert str(result["buffer_name"]).startswith("cockpit-dispatch-")
    assert result["buffer_name"] not in server.deleted_buffers
    assert pane.clear_count == 1


def test_recover_reports_escape_command_failure() -> None:
    pane = _EscapeErrorPane("texto")
    # O loop novo só manda Escape enquanto o snapshot ainda não prova "empty"
    # (checagem entre teclas, ver comentário do degrau 1) — sem texto armado
    # o teste nunca chegaria a chamar `send-keys Escape` nenhuma vez.
    pane.state = "armed"

    assert _recover(pane) == {
        "tmux_delivered": False,
        "degrau": 5,
        "acao": "escape_falhou",
    }


def test_recover_never_clears_text_if_human_changes_it_after_first_enter() -> None:
    pane = _FakePane(
        "texto original",
        enter_succeeds_on=None,
        replacement_on_enter="texto novo da pessoa",
    )
    pane.state = "armed"

    result = _recover(pane)

    assert result["tmux_delivered"] is False
    assert result["degrau"] == 5
    assert pane.visible_text == "texto novo da pessoa"
    assert pane.clear_count == 0
    assert pane.paste_count == 0


def test_recover_does_not_claim_submission_when_input_emptied_without_proof() -> None:
    pane = _FakePane("texto humano", enter_succeeds_on=None)
    pane.state = "armed"

    def unconfirmed_then_human_clears(*_args, **_kwargs):
        pane.state = "empty"
        pane.visible_text = ""
        return False, 1

    with patch(
        "services.tmux_driver._confirm_armed_submission",
        side_effect=unconfirmed_then_human_clears,
    ):
        result = _recover(pane)

    assert result == {
        "tmux_delivered": False,
        "degrau": 5,
        "acao": "submissao_nao_confirmada",
    }


def test_dispatch_lock_registry_is_atomic_per_session() -> None:
    session_name = "lock-creation-race"
    tmux_driver._DISPATCH_LOCKS.pop(session_name, None)
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
        locks = list(executor.map(tmux_driver._dispatch_lock_for, [session_name] * 100))

    assert len({id(lock) for lock in locks}) == 1


def test_send_fails_fast_when_same_session_is_already_dispatching() -> None:
    pane = _FakePane("não deve aguardar")
    lock = tmux_driver._dispatch_lock_for("pane-teste")
    lock.acquire()
    patches = _driver_patches(pane)
    try:
        with (
            patches[0],
            patches[1],
            patch.object(tmux_driver, "_DISPATCH_LOCK_TIMEOUT_S", 0.01),
            pytest.raises(tmux_driver.TmuxSessionBusyError, match="sessão tmux ocupada"),
        ):
            tmux_driver._send_message_sync("pane-teste", pane.payload)
    finally:
        lock.release()

    assert pane.paste_count == 0
    assert pane.enter_count == 0


def test_recover_reports_busy_session_without_waiting_for_dispatch() -> None:
    pane = _FakePane("não deve aguardar")
    lock = tmux_driver._dispatch_lock_for("pane-teste")
    lock.acquire()
    try:
        with patch.object(tmux_driver, "_DISPATCH_LOCK_TIMEOUT_S", 0.01):
            result = _recover(pane)
    finally:
        lock.release()

    assert result == {
        "tmux_delivered": False,
        "degrau": 5,
        "acao": "sessao_ocupada",
    }
    assert pane.escape_count == 0


def test_long_tmux_operations_use_dedicated_executor(monkeypatch, workspace: str) -> None:
    def in_tmux_executor(*_args: object) -> bool:
        return threading.current_thread().name.startswith("cockpit-tmux")

    def envio_no_executor(_session: str, _text: str, *, limpar_campo: bool) -> bool:
        assert limpar_campo
        return in_tmux_executor()

    monkeypatch.setattr(tmux_driver, "_send_message_sync", envio_no_executor)
    monkeypatch.setattr(
        tmux_driver,
        "_recover_input_sync",
        lambda *_args: {"in_tmux_executor": in_tmux_executor()},
    )
    monkeypatch.setattr(
        tmux_driver,
        "_restart_claude_with_resume_sync",
        lambda *_args: {"in_tmux_executor": in_tmux_executor()},
    )

    assert asyncio.run(tmux_driver.send_message("daniel", "oi", limpar_campo=True)) is True
    assert asyncio.run(tmux_driver.recover_input("daniel"))["in_tmux_executor"] is True
    restarted = asyncio.run(
        tmux_driver.restart_claude_with_resume(
            "daniel",
            workspace,
            "claude-opus-4-8",
            "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2",
        )
    )
    assert restarted["in_tmux_executor"] is True


def test_restart_replaces_window_and_confirms_resumed_conversation(tmp_path: Path, workspace: str) -> None:
    old_pane = _BootstrapPane()
    anchor = "pergunta anterior única do relaunch"
    old_pane.visible_context = anchor
    replacement_pane = _RelaunchPane(anchor)
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"role":"user","content":'
        f'"{anchor}"}}}}\n'
    )
    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111, 112}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin:/usr/bin"},
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=True),
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": True, "confirmed": True}
    assert server.commands[:2] == [
        (
            "new-window",
            "-d",
            "-P",
            "-F",
            "#{window_id}\t#{pane_id}",
            "-t",
            "daniel:",
            "-c",
            workspace,
        ),
        ("kill-window", "-t", "@old"),
    ]
    # PATH/TELEGRAM_STATE_DIR não viram mais prefixo `VAR=valor` na string do
    # comando — vão pela env nativa da sessão tmux (ver `server.env_calls`).
    # O `--channels` aparece mesmo com o processo falso não tendo nenhum: é o
    # piso canônico de `_pane_channel_flags`, pra relaunch não perpetuar mudez.
    assert replacement_pane.sent_commands == [
        (
            CERCA + "claude --dangerously-skip-permissions "
            "--model claude-opus-4-8 "
            f"--resume {session_id} "
            f'--channels plugin:telegram@claude-plugins-official; exec "${{SHELL:-/bin/sh}}"',
            False,
        )
    ]
    snapshot = {"PATH": "/test/bin:/usr/bin"}
    expected_env_calls = {
        (name, snapshot.get(name)) for name in tmux_driver._PRESERVED_ENV_VARS
    }
    assert set(server.env_calls) == expected_env_calls
    assert replacement_pane.entered == 1
    assert "respawn-pane" not in replacement_pane.sent_commands[0][0]
    assert "|| claude" not in replacement_pane.sent_commands[0][0]


def test_restart_preserves_telegram_state_dir_of_old_process(tmp_path: Path, workspace: str) -> None:
    old_pane = _BootstrapPane()
    anchor = "pergunta anterior única do relaunch"
    old_pane.visible_context = anchor
    replacement_pane = _RelaunchPane(anchor)
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"role":"user","content":'
        f'"{anchor}"}}}}\n'
    )
    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111, 112}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value=(
                snapshot := {
                    "PATH": "/test/bin:/usr/bin",
                    "TELEGRAM_STATE_DIR": "/home/clawd/.claude/channels/telegram-daniel",
                }
            ),
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=True),
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": True, "confirmed": True}
    assert replacement_pane.sent_commands == [
        (
            CERCA + "claude --dangerously-skip-permissions "
            "--model claude-opus-4-8 "
            f"--resume {session_id} "
            f'--channels plugin:telegram@claude-plugins-official; exec "${{SHELL:-/bin/sh}}"',
            False,
        )
    ]
    expected_env_calls = {
        (name, snapshot.get(name)) for name in tmux_driver._PRESERVED_ENV_VARS
    }
    assert set(server.env_calls) == expected_env_calls


def test_restart_unsets_telegram_state_dir_when_old_process_had_none(
    tmp_path: Path,
    workspace: str,
) -> None:
    """Agente que usa o default do plugin de propósito não herda um valor stale."""
    old_pane = _BootstrapPane()
    anchor = "pergunta anterior única do relaunch"
    old_pane.visible_context = anchor
    replacement_pane = _RelaunchPane(anchor)
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"role":"user","content":'
        f'"{anchor}"}}}}\n'
    )
    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111, 112}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin"},
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=True),
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": True, "confirmed": True}
    assert ("TELEGRAM_STATE_DIR", None) in server.env_calls


def test_restart_preserves_routing_vars_of_canario(tmp_path: Path, workspace: str) -> None:
    """Sem as 7 `ANTHROPIC_*`, o relaunch do Canário bateria na Anthropic de verdade
    em vez do OpenCode — preservar é o que torna seguro liberar o guard de model_family."""
    old_pane = _BootstrapPane()
    anchor = "pergunta anterior única do relaunch"
    old_pane.visible_context = anchor
    replacement_pane = _RelaunchPane(anchor)
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"role":"user","content":'
        f'"{anchor}"}}}}\n'
    )
    motor_env = {
        "PATH": "/test/bin:/usr/bin",
        "ANTHROPIC_API_KEY": "sk-opencode-test",
        "ANTHROPIC_BASE_URL": "https://opencode.ai/zen/go/",
        "ANTHROPIC_MODEL": "deepseek-v4-flash",
        "ANTHROPIC_DEFAULT_FABLE_MODEL": "deepseek-v4-flash",
        "ANTHROPIC_DEFAULT_SONNET_MODEL": "deepseek-v4-flash",
        "ANTHROPIC_DEFAULT_OPUS_MODEL": "deepseek-v4-flash",
        "ANTHROPIC_DEFAULT_HAIKU_MODEL": "deepseek-v4-flash",
    }
    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111, 112}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value=motor_env,
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=True),
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "canarinho",
            workspace,
            "deepseek-v4-flash",
            session_id,
        )

    assert result == {"attempted": True, "confirmed": True}
    expected_env_calls = {
        (name, motor_env.get(name)) for name in tmux_driver._PRESERVED_ENV_VARS
    }
    assert set(server.env_calls) == expected_env_calls
    # nenhuma das 7 vars vira `unset` — todas estavam presentes no processo antigo
    assert all(value is not None for name, value in server.env_calls if name != "TELEGRAM_STATE_DIR")


def test_resumed_tui_confirmation_does_not_depend_on_scrolled_banner() -> None:
    pane = _RelaunchPane("contexto retomado visível", show_banner=False)
    pane.enter()

    with patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001):
        result = tmux_driver._wait_for_resumed_claude_tui(
            pane,
            ["contexto retomado visível"],
        )

    assert result == {"attempted": True, "confirmed": True}


def test_resume_confirmation_rejects_short_generic_anchor() -> None:
    assert tmux_driver._anchor_is_visible("Claude respondeu ok", "ok") is False


def test_restart_does_not_confirm_banner_without_resumed_context(tmp_path: Path, workspace: str) -> None:
    old_pane = _BootstrapPane()
    old_pane.visible_context = "contexto esperado que deve reaparecer"
    replacement_pane = _RelaunchPane(
        "contexto esperado que deve reaparecer",
        show_anchor=False,
    )
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"assistant","message":{"content":'
        '[{"type":"text","text":"contexto esperado que deve reaparecer"}]}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin"},
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=True),
        patch.object(tmux_driver, "_BOOTSTRAP_TIMEOUT_S", 0.01),
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": True, "confirmed": False}


def test_restart_escalates_to_sigkill_and_still_launches_when_old_process_lingers(
    tmp_path: Path,
    workspace: str,
) -> None:
    """Bug 7d1efe86: timeout de saída não pode mais deixar a window nova sem `send-keys`.

    Antes, um `_wait_for_processes_exit` estourado fazia a função retornar
    ANTES de lançar o Claude na window nova — sobrava shell vazio, sem
    conversa retomada e sem sinal de erro claro. Agora o timeout escala pra
    SIGKILL nos PIDs remanescentes e o lançamento acontece de qualquer jeito.
    """
    old_pane = _BootstrapPane()
    old_pane.visible_context = "contexto esperado que deve reaparecer"
    replacement_pane = _RelaunchPane("contexto esperado que deve reaparecer")
    server = _RelaunchServer(old_pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"content":'
        '"contexto esperado que deve reaparecer"}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin"},
        ),
        patch("services.tmux_driver._wait_for_processes_exit", return_value=False) as wait_mock,
        patch("services.tmux_driver._force_kill_processes") as force_kill_mock,
        patch.object(tmux_driver, "_BOOTSTRAP_POLL_INTERVAL_S", 0.001),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    force_kill_mock.assert_called_once_with({111})
    assert wait_mock.call_count == 2
    assert replacement_pane.sent_commands == [
        (
            CERCA + "claude --dangerously-skip-permissions "
            "--model claude-opus-4-8 "
            f"--resume {session_id} "
            f'--channels plugin:telegram@claude-plugins-official; exec "${{SHELL:-/bin/sh}}"',
            False,
        )
    ]
    assert result == {"attempted": True, "confirmed": True}


def test_restart_cleans_replacement_only_when_old_window_provably_survives(
    tmp_path: Path,
    workspace: str,
) -> None:
    old_pane = _BootstrapPane()
    old_pane.visible_context = "contexto esperado que deve reaparecer"
    replacement_pane = _RelaunchPane("contexto esperado que deve reaparecer")
    server = _RelaunchServer(
        old_pane,
        replacement_pane,
        kill_old_returncode=1,
    )
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"content":'
        '"contexto esperado que deve reaparecer"}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin"},
        ),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": False, "confirmed": False}
    assert server.commands[-1] == ("kill-window", "-t", "@replacement")
    assert server.window_ids == {"@old"}
    assert replacement_pane.sent_commands == []


def test_restart_preserves_replacement_when_old_disappears_despite_kill_error(
    tmp_path: Path,
    workspace: str,
) -> None:
    old_pane = _BootstrapPane()
    old_pane.visible_context = "contexto esperado que deve reaparecer"
    replacement_pane = _RelaunchPane("contexto esperado que deve reaparecer")
    server = _RelaunchServer(
        old_pane,
        replacement_pane,
        kill_old_returncode=1,
        old_disappears_on_kill_error=True,
    )
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"content":'
        '"contexto esperado que deve reaparecer"}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        patch("services.tmux_driver._pane_owner_pids", return_value={111}),
        patch(
            "services.tmux_driver._pane_environment_snapshot",
            return_value={"PATH": "/test/bin"},
        ),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": False, "confirmed": False}
    assert server.window_ids == {"@replacement"}
    assert ("kill-window", "-t", "@replacement") not in server.commands


def test_restart_validates_before_destructive_respawn(workspace: str) -> None:
    pane = _BootstrapPane()
    server = _FakeServer(pane)

    with patch("services.tmux_driver._server_for", return_value=server):
        try:
            tmux_driver._restart_claude_with_resume_sync(
                "daniel",
                workspace,
                "modelo inválido",
                "não-é-uuid",
            )
        except ValueError:
            pass
        else:
            raise AssertionError("preflight inválido deveria falhar")

    assert pane.respawn_calls == []


def test_restart_refuses_resume_missing_from_current_workspace(tmp_path: Path, workspace: str) -> None:
    pane = _BootstrapPane()
    server = _FakeServer(pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch(
            "services.tmux_driver._claude_resume_jsonl_path",
            return_value=tmp_path / "ausente.jsonl",
        ),
        pytest.raises(ValueError, match="não pertence ao workspace atual"),
    ):
        tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert pane.respawn_calls == []


def test_restart_refuses_jsonl_from_another_visible_conversation(tmp_path: Path, workspace: str) -> None:
    pane = _BootstrapPane()
    pane.visible_context = "texto distintivo da conversa realmente aberta"
    replacement_pane = _RelaunchPane("texto distintivo de outra conversa")
    server = _RelaunchServer(pane, replacement_pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"content":'
        '"texto distintivo de outra conversa"}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
        pytest.raises(ValueError, match="não corresponde à conversa visível"),
    ):
        tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert server.commands == []
    assert server.active_pane is pane


def test_resume_jsonl_path_is_scoped_to_encoded_current_workspace() -> None:
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"

    with patch("services.tmux_driver.Path.home", return_value=Path("/home/tester")):
        path = tmux_driver._claude_resume_jsonl_path(
            Path("/home/clawd/repos/grupo_borges"),
            session_id,
        )

    assert path == (
        Path("/home/tester/.claude/projects")
        / "-home-clawd-repos-grupo-borges"
        / f"{session_id}.jsonl"
    )


@pytest.mark.parametrize("command", ["bash", "codex"])
def test_restart_refuses_unexpected_active_pane_before_window_swap(tmp_path: Path, command: str, workspace: str) -> None:
    pane = _BootstrapPane()
    pane.pane_current_command = command
    server = _FakeServer(pane)
    session_id = "019e9077-ccf1-7ee1-b8bb-25202f1ed3e2"
    resume_jsonl = tmp_path / f"{session_id}.jsonl"
    resume_jsonl.write_text(
        '{"type":"user","message":{"content":'
        '"contexto existente e suficientemente distintivo"}}\n'
    )

    with (
        patch("services.tmux_driver._server_for", return_value=server),
        patch("services.tmux_driver._claude_resume_jsonl_path", return_value=resume_jsonl),
    ):
        result = tmux_driver._restart_claude_with_resume_sync(
            "daniel",
            workspace,
            "claude-opus-4-8",
            session_id,
        )

    assert result == {"attempted": False, "confirmed": False}
    assert pane.respawn_calls == []


def test_send_named_key_envia_tecla_generica() -> None:
    """`send_named_key` generaliza `press_enter` pra qualquer tecla nomeada —
    usado pelo refresh de cota (`/usage` + `r` + `Escape`)."""
    pane = _FakePane("qualquer")
    server = _FakeServer(pane)
    with patch("services.tmux_driver._server_for", return_value=server):
        assert asyncio.run(tmux_driver.send_named_key("pane-teste", "r")) is True
        assert asyncio.run(tmux_driver.send_named_key("pane-teste", "Escape")) is True
    assert pane.escape_count == 1


def test_send_named_key_sem_sessao_retorna_false() -> None:
    class _SemSessao:
        socket_name = None

        def has_session(self, _session_name: str) -> bool:
            return False

    with patch("services.tmux_driver._server_for", return_value=_SemSessao()):
        assert asyncio.run(tmux_driver.send_named_key("pane-teste", "Escape")) is False


# --- Freio (`/interromper`) que devolve o pedido à caixa — modo conversa, 27/09 ---


class _EscapeDevolvePedidoPane(_FakePane):
    """Escape antes da primeira linha do turno: o Claude Code cancela e DEVOLVE o
    pedido à caixa de entrada (medido no canarinho em 27/09)."""

    def __init__(self, devolvido: str, **kwargs: object) -> None:
        super().__init__(devolvido, **kwargs)  # type: ignore[arg-type]

    def cmd(self, *args: str) -> SimpleNamespace:
        resultado = super().cmd(*args)
        if args[:2] == ("send-keys", "Escape"):
            self.state = "armed"
            self.visible_text = self.payload
        return resultado


def _interrompe(pane: _FakePane, *, session_name: str) -> dict[str, bool]:
    patches = _driver_patches(pane)
    with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6]:
        return tmux_driver._interrupt_sync(session_name)


def test_freio_limpa_o_pedido_devolvido_quando_e_o_ultimo_entregue() -> None:
    sessao = "freio-nosso"
    assert _send(_FakePane("qual o status do deploy"), session_name=sessao) is True
    pane = _EscapeDevolvePedidoPane("qual o status do deploy")

    resultado = _interrompe(pane, session_name=sessao)

    assert resultado == {"parado": True, "pedido_limpo": True}
    assert pane.escape_count == 1
    assert pane.clear_count == 1
    assert pane.state == "empty"


def test_freio_nao_apaga_texto_devolvido_que_nao_e_nosso() -> None:
    sessao = "freio-alheio"
    assert _send(_FakePane("pergunta do cockpit"), session_name=sessao) is True
    pane = _EscapeDevolvePedidoPane("texto que o Rica digitou no terminal")

    resultado = _interrompe(pane, session_name=sessao)

    assert resultado == {"parado": True, "pedido_limpo": False}
    assert pane.clear_count == 0
    assert pane.state == "armed"


def test_freio_nao_mexe_em_caixa_que_ja_tinha_texto_antes_do_escape() -> None:
    sessao = "freio-caixa-armada"
    assert _send(_FakePane("mesmo texto"), session_name=sessao) is True
    pane = _FakePane("mesmo texto")
    pane.state = "armed"

    resultado = _interrompe(pane, session_name=sessao)

    assert resultado == {"parado": True, "pedido_limpo": False}
    assert pane.clear_count == 0


def test_freio_com_resposta_ja_comecada_so_manda_escape() -> None:
    sessao = "freio-normal"
    assert _send(_FakePane("oi"), session_name=sessao) is True
    pane = _FakePane("irrelevante")

    with patch.object(tmux_driver, "_RECLAIM_TIMEOUT_S", 0.05):
        resultado = _interrompe(pane, session_name=sessao)

    assert resultado == {"parado": True, "pedido_limpo": False}
    assert pane.escape_count == 1
    assert pane.clear_count == 0


def test_freio_so_reclama_uma_vez_o_mesmo_pedido() -> None:
    sessao = "freio-uma-vez"
    assert _send(_FakePane("repete"), session_name=sessao) is True
    assert _interrompe(_EscapeDevolvePedidoPane("repete"), session_name=sessao)["pedido_limpo"] is True

    segundo = _EscapeDevolvePedidoPane("repete")
    with patch.object(tmux_driver, "_RECLAIM_TIMEOUT_S", 0.05):
        resultado = _interrompe(segundo, session_name=sessao)

    assert resultado == {"parado": True, "pedido_limpo": False}
    assert segundo.clear_count == 0
