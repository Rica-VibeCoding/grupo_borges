"""O pane diz se o agente está compactando — sinal que a tela não consegue inventar."""

from itertools import chain, repeat
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from services import tmux_driver
from services.tmux_driver import parse_compactando_from_pane

PANE_COMPACTANDO = """\
❯ /compact

✻ Compacting conversation… (35s · ↓ 2.0k tokens)
  ⎿  Tip: Send messages to Claude while it works to steer Claude in real-time

────────────────────────────────────────────────── Caseiro ─
❯
────────────────────────────────────────────────────────────
  Opus 5.5 - 01:17:20 - [█░░░░░░░░░] 16%
  ⏵⏵ bypass permissions on (shift+tab to cycle) · ← for agents
"""

PANE_OCIOSO = """\
❯ /compact
  ⎿  Compacted (ctrl+o to see full summary)

────────────────────────────────────────────────── Caseiro ─
❯
────────────────────────────────────────────────────────────
  Opus 5.5 - 01:18:02 - [█░░░░░░░░░] 4%
"""


def test_spinner_do_compact_conta_como_compactando() -> None:
    assert parse_compactando_from_pane(PANE_COMPACTANDO) is True


def test_compact_concluido_nao_conta() -> None:
    assert parse_compactando_from_pane(PANE_OCIOSO) is False


def test_texto_citado_na_conversa_nao_conta() -> None:
    # A frase aparece numa resposta do agente, bem acima da statusline.
    citado = (
        "● O spinner mostra Compacting conversation… enquanto roda.\n"
        + "\n".join(f"linha {n}" for n in range(30))
        + "\n❯\n  Opus 5.5 - 01:18:02 - [█░░░░░░░░░] 4%\n"
    )
    assert parse_compactando_from_pane(citado) is False


def test_pane_ilegivel_nao_afirma_nada() -> None:
    assert parse_compactando_from_pane(None) is None
    assert parse_compactando_from_pane("") is None


PANE_FILA = "\x1b[2m❯\u00a0Press up to edit queued messages\x1b[0m\n  esc to interrupt\n"
PANE_COMPACTANDO_COM_RODAPE = PANE_COMPACTANDO + "  esc to interrupt\n"
PANE_COMPACTANDO_COM_FILA = PANE_COMPACTANDO + PANE_FILA


@pytest.mark.parametrize(
    "frames,desfecho,escapes",
    [
        ([PANE_FILA, PANE_FILA, PANE_FILA, PANE_COMPACTANDO_COM_RODAPE], "interrompeu", 1),
        ([PANE_OCIOSO], "indeterminado", 0),
        ([PANE_COMPACTANDO_COM_RODAPE], "imediato", 0),
        ([PANE_FILA, PANE_FILA, PANE_COMPACTANDO_COM_FILA], "imediato", 0),
        ([PANE_FILA, PANE_OCIOSO, PANE_FILA, PANE_OCIOSO], "indeterminado", 0),
        ([PANE_FILA, PANE_FILA, PANE_OCIOSO], "indeterminado", 0),
        (["  esc to interrupt\n"], "indeterminado", 0),
        ([PANE_FILA], "interrompeu_sem_prova", 1),
    ],
)
async def test_compact_depois_da_entrega(
    monkeypatch: pytest.MonkeyPatch, frames: list[str], desfecho: str, escapes: int,
) -> None:
    agora = 0.0

    def sleep(segundos: float) -> None:
        nonlocal agora
        agora += segundos

    monkeypatch.setattr(tmux_driver, "time", SimpleNamespace(monotonic=lambda: agora, sleep=sleep))
    pane = Mock()
    pane.capture_pane.side_effect = (
        frame.splitlines() for frame in chain(frames, repeat(frames[-1]))
    )

    def enviar_tecla(*_args: str) -> SimpleNamespace:
        assert tmux_driver._dispatch_lock_for("pane-teste").locked()
        assert pane.capture_pane.call_count == 3
        return SimpleNamespace(returncode=0)

    pane.cmd.side_effect = enviar_tecla
    server = Mock()
    server.has_session.return_value = True
    server.sessions.get.return_value.active_pane = pane
    monkeypatch.setattr(tmux_driver, "_server_for", lambda _session: server)

    assert await tmux_driver.compact_after_delivery("pane-teste") == desfecho
    if escapes:
        pane.cmd.assert_called_once_with("send-keys", "Escape")
    else:
        pane.cmd.assert_not_called()
    assert not tmux_driver._dispatch_lock_for("pane-teste").locked()
