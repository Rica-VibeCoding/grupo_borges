"""O pane diz se o agente está compactando — sinal que a tela não consegue inventar."""

from services.tmux_driver import parse_compactando_from_pane, parse_fila_from_pane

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


def test_fila_do_cc_aparece_no_pane() -> None:
    # O `/compact` mandado com o turno em voo espera na fila; nenhuma tecla o apressa.
    fila_limpa = "❯\u00a0Press up to edit queued messages\n  esc to interrupt\n"
    assert parse_fila_from_pane(fila_limpa) is True
    assert parse_fila_from_pane(PANE_COMPACTANDO + fila_limpa) is True
    # O CC 2.1.337 também escreve a variante com Enter no mesmo rodapé.
    assert parse_fila_from_pane(
        "❯ Press up to edit queued messages, Enter to send them now\n  esc to interrupt\n"
    ) is True
    assert parse_fila_from_pane(PANE_COMPACTANDO_COM_RODAPE) is False
    assert parse_fila_from_pane(PANE_OCIOSO) is False
    assert parse_fila_from_pane(None) is None
