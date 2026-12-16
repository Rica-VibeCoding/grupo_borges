"""Ligar → Desligar → Ligar em meio minuto tem de religar o agente.

Incidente 10/08/2026: o Rica ligou o Felipe pelo painel, desligou trinta
segundos depois, e o Ligar seguinte foi recusado. O `subir-frota.sh` espera o
canal carregar por até 90s; desligar dentro dessa janela deixava a unit
`cockpit-ligar-<sessao>` viva, esperando um pane que não voltaria mais, e o
systemd negava o nome ao boot novo — com a frase crua dele vazando pra tela.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from threading import Lock
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import tmux_driver


def _servidor(tem_sessao: bool, diario: list[str]) -> SimpleNamespace:
    return SimpleNamespace(
        has_session=lambda _nome: tem_sessao,
        kill_session=lambda nome: diario.append(f"kill-session {nome}"),
        sessions=SimpleNamespace(get=lambda **_: SimpleNamespace(windows=[])),
    )


_AVISO_CONTA = [
    "This session belongs to another account",
    "  Started as    API key (ANTHROPIC_AUTH_TOKEN)",
    "  Using         conta@example.test (Org)",
    "  \x1b[36m❯ Exit Claude Code\x1b[0m",
    "    Copy to conta@example.test (Org) and continue",
    "  Enter to confirm · Esc to exit",
]
_AVISO_CONTA_EM_COPIAR = [
    *_AVISO_CONTA[:3],
    "    Exit Claude Code",
    "  ❯ Copy to conta@example.test (Org) and continue",
    _AVISO_CONTA[-1],
]
_AVISO_CONTA_SEM_ORG = [
    _AVISO_CONTA[0],
    "  Started as API key (ANTHROPIC_API_KEY)",
    "  Using      conta@example.test",
    _AVISO_CONTA[3],
    "    Copy to conta@example.test and continue",
    _AVISO_CONTA[-1],
]
_AVISO_CONTA_SEM_ORG_EM_COPIAR = [
    *_AVISO_CONTA_SEM_ORG[:3],
    "    Exit Claude Code",
    "  ❯ Copy to conta@example.test and continue",
    _AVISO_CONTA_SEM_ORG[-1],
]
_CONFIRMACAO_COPIA = [
    "Copy this session to conta@example.test (Org)?",
    "  Continuing this conversation in a new account shares its history, ...",
    "    Continue",
    "  ❯ Go Back",
    "  Enter to confirm · Esc to cancel",
]
_CONFIRMACAO_COPIA_EM_CONTINUAR = [
    *_CONFIRMACAO_COPIA[:2],
    "  ❯ Continue",
    "    Go Back",
    _CONFIRMACAO_COPIA[-1],
]
# Tela real do CC 2.1.347 (Canário, 14/12): rodapé em minúscula.
_AVISO_CONTA_2_1_347 = [
    "This session belongs to another account",
    "  Started as    conta@example.test (Org)",
    "  Using         API key (ANTHROPIC_AUTH_TOKEN)",
    "  To go back, exit, turn the API key on or off (shell, settings, or /config in a new session), then resume.",
    "  ❯ Exit Claude Code",
    "    Copy to API key (ANTHROPIC_AUTH_TOKEN) and continue",
    "  enter to confirm · esc to exit",
]
_AVISO_CONTA_2_1_347_EM_COPIAR = [
    *_AVISO_CONTA_2_1_347[:4],
    "    Exit Claude Code",
    "  ❯ Copy to API key (ANTHROPIC_AUTH_TOKEN) and continue",
    _AVISO_CONTA_2_1_347[-1],
]
_CONFIRMACAO_COPIA_2_1_347 = [
    "Copy this session to API key (ANTHROPIC_AUTH_TOKEN)?",
    "  Continuing this conversation in a new account shares its history, ...",
    "    Continue",
    "  ❯ Go Back",
    "  enter to confirm · esc to cancel",
]
_CONFIRMACAO_COPIA_2_1_347_EM_CONTINUAR = [
    *_CONFIRMACAO_COPIA_2_1_347[:2],
    "  ❯ Continue",
    "    Go Back",
    _CONFIRMACAO_COPIA_2_1_347[-1],
]


@pytest.mark.parametrize(("antes", "depois", "seta", "respondeu"), [
    (_AVISO_CONTA_2_1_347, _AVISO_CONTA_2_1_347_EM_COPIAR, "Down", True),
    (_CONFIRMACAO_COPIA_2_1_347, _CONFIRMACAO_COPIA_2_1_347_EM_CONTINUAR, "Up", True),
    (_AVISO_CONTA, _AVISO_CONTA_EM_COPIAR, "Down", True),
    (_AVISO_CONTA_SEM_ORG, _AVISO_CONTA_SEM_ORG_EM_COPIAR, "Down", True),
    (_AVISO_CONTA_EM_COPIAR, _AVISO_CONTA_EM_COPIAR, None, True),
    (_CONFIRMACAO_COPIA, _CONFIRMACAO_COPIA_EM_CONTINUAR, "Up", True),
    (_CONFIRMACAO_COPIA_EM_CONTINUAR, _CONFIRMACAO_COPIA_EM_CONTINUAR, None, True),
    (_AVISO_CONTA, _AVISO_CONTA, "Down", False),
    (_AVISO_CONTA, _CONFIRMACAO_COPIA_EM_CONTINUAR, "Down", False),
    (_AVISO_CONTA_EM_COPIAR, [*_AVISO_CONTA_EM_COPIAR, "❯ prompt"], None, False),
])
async def test_responde_dialogo_de_conta_so_com_foco_reconferido(
    monkeypatch, antes, depois, seta, respondeu,
) -> None:
    pane = Mock(pane_current_command="claude")
    pane.capture_pane.side_effect = [antes, depois]
    pane.cmd.return_value = SimpleNamespace(returncode=0)
    server = _servidor(True, [])
    server.sessions.get = lambda **_: SimpleNamespace(active_pane=pane)
    monkeypatch.setattr(tmux_driver, "_server_for", lambda _: server)

    assert await tmux_driver.responder_dialogo_de_conta("canario") is respondeu

    captura = call.capture_pane(start=0, end=None, escape_sequences=True, join_wrapped=True)
    esperado = [captura]
    if seta:
        esperado.append(call.cmd("send-keys", seta))
    esperado.append(captura)
    if respondeu:
        esperado.append(call.cmd("send-keys", "Enter"))
    assert pane.mock_calls == esperado


_ID_RETOMAR = "11111111-1111-4111-8111-111111111111"
_ID_TROCA = "22222222-2222-4222-8222-222222222222"


@pytest.mark.parametrize(("local", "troca_motor_id", "resume_session_id", "processo_em"), [
    pytest.param(True, None, None, 0.0, id="arsenal"),
    pytest.param(False, None, None, 0.0, id="vps"),
    pytest.param(True, _ID_TROCA, None, 0.0, id="arsenal-troca-de-motor"),
    pytest.param(True, None, _ID_RETOMAR, 0.0, id="arsenal-retomar"),
    pytest.param(False, None, _ID_RETOMAR, 0.0, id="vps-retomar"),
    pytest.param(False, None, None, 3.75, id="vps-processo-no-fim-do-prazo"),
])
def test_ligar_trata_dialogo_de_conta(
    monkeypatch, tmp_path, local, troca_motor_id, resume_session_id, processo_em,
) -> None:
    telas = [
        _AVISO_CONTA_SEM_ORG,
        _AVISO_CONTA_SEM_ORG_EM_COPIAR,
        [linha.replace(" (Org)", "") for linha in _CONFIRMACAO_COPIA],
        [linha.replace(" (Org)", "") for linha in _CONFIRMACAO_COPIA_EM_CONTINUAR],
        ["─" * 40, "❯ ", "─" * 40],
    ]
    teclas: list[str] = []
    agora = 0.0
    prompt_observado = False
    # O processo aparece antes de a TUI desenhar o diálogo. No boot tardio,
    # isso põe o diálogo depois do prazo original de 4 s.
    dialogo_em = processo_em + tmux_driver._LIGAR_POLL_INTERVAL_S

    def dormir(segundos):
        nonlocal agora
        agora += segundos

    def captura(start=0, end=None, **_):
        nonlocal prompt_observado
        tela = telas[len(teclas)] if agora >= dialogo_em else ["Claude Code iniciando"]
        if tela is telas[-1] and start == 1:
            prompt_observado = True
        return tela[start:None if end is None else end + 1]

    def comando(*argv):
        if argv[0] == "send-keys":
            teclas.append(argv[1])
        return SimpleNamespace(returncode=0, stdout=["2\t1"])

    pane = SimpleNamespace(
        pane_current_command="claude", pane_height=50, capture_pane=captura, cmd=comando,
    )
    server = _servidor(True, [])
    server.sessions.get = lambda **_: SimpleNamespace(active_pane=pane)
    launcher = tmp_path / "launcher"
    launcher.touch()
    monkeypatch.setattr(tmux_driver, "_server_for", lambda _: server)
    monkeypatch.setattr(tmux_driver, "time", SimpleNamespace(monotonic=lambda: agora, sleep=dormir))
    monkeypatch.setattr(tmux_driver, "_LIGAR_TIMEOUT_S", 4.0)
    run = Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
    monkeypatch.setattr(tmux_driver.subprocess, "run", run)
    if local:
        monkeypatch.setenv("COCKPIT_LANCADOR", str(launcher))
    else:
        monkeypatch.delenv("COCKPIT_LANCADOR", raising=False)
        monkeypatch.setattr(tmux_driver, "_SUBIR_FROTA", launcher)
        monkeypatch.setattr(tmux_driver, "_shutdown_agent_sync", Mock())
        monkeypatch.setattr(
            tmux_driver, "_list_session_inventory_sync",
            lambda: tmux_driver.TmuxSessionInventory(
                {"canario"}, {"canario"} if agora >= processo_em else set(),
            ),
        )
        thread = Mock()
        monkeypatch.setattr(tmux_driver, "threading", SimpleNamespace(Lock=Lock, Thread=thread))

    resultado = tmux_driver._boot_agent_sync(
        "canario", resume_session_id=resume_session_id, troca_motor_id=troca_motor_id,
    )

    if not local:
        assert agora == processo_em and not teclas
        # Só roda o trabalho assíncrono depois de o Ligar já ter retornado.
        if thread.return_value.start.called:
            kwargs = thread.call_args.kwargs
            assert kwargs["daemon"]
            kwargs["target"](*kwargs["args"])
    if resume_session_id is None:
        assert teclas == ["Down", "Enter", "Up", "Enter"]
        assert resultado == {"attempted": True, "confirmed": True}
        assert prompt_observado
    else:
        assert teclas == []
        assert resultado == {"attempted": True, "confirmed": not local}
        if not local:
            thread.assert_not_called()


def _desliga(session_name: str, tem_sessao: bool, diario: list[str]) -> dict[str, object]:
    def registra(argv, **_kwargs):
        diario.append(" ".join(argv))
        return subprocess.CompletedProcess(argv, 0, "", "")

    with (
        patch("services.tmux_driver.subprocess.run", side_effect=registra),
        patch("services.tmux_driver._server_for", return_value=_servidor(tem_sessao, diario)),
    ):
        return tmux_driver._shutdown_agent_sync(session_name)


def test_desligar_cancela_o_boot_em_curso_antes_de_encerrar_a_sessao() -> None:
    diario: list[str] = []
    resultado = _desliga("canario", True, diario)

    assert resultado["boot_cancelado"] is True
    # A ordem é o conserto: cancelar depois de matar a sessão deixaria o script
    # esperando um pane que não volta, e o nome da unit trancado até ele desistir.
    assert diario[0] == "systemctl --user stop cockpit-ligar-canario.service"
    assert diario[-1] == "kill-session canario"


def test_desligar_de_agente_ja_parado_ainda_cancela_o_boot_pendurado() -> None:
    """Sem sessão é justamente quando a unit sobra — foi o caso do Rica."""
    diario: list[str] = []
    resultado = _desliga("felipe", False, diario)

    assert resultado["boot_cancelado"] is True
    assert resultado["attempted"] is False
    assert diario == [
        "systemctl --user stop cockpit-ligar-felipe.service",
        # Sem sessão a unit durável ainda pode estar `activating` — é o intervalo
        # em que ela repõe o agente. Perguntar custa uma chamada sem sudo.
        "systemctl is-active borges-clawd@felipe.service",
    ]


def _desliga_com_unit_ativa(session_name: str, diario: list[str]) -> dict[str, object]:
    def registra(argv, **_kwargs):
        diario.append(" ".join(argv))
        ativa = argv[:2] == ["systemctl", "is-active"]
        return subprocess.CompletedProcess(argv, 0, "active\n" if ativa else "", "")

    with (
        patch("services.tmux_driver.subprocess.run", side_effect=registra),
        patch("services.tmux_driver._server_for", return_value=_servidor(True, diario)),
    ):
        return tmux_driver._shutdown_agent_sync(session_name)


def test_desligar_para_a_unit_duravel_antes_de_encerrar_a_sessao() -> None:
    """Incidente 06/09/2026: o agente religava sozinho seis segundos depois.

    A frota migrada pra Oracle roda sob `borges-clawd@<agente>.service`, que tem
    `Restart=always`. Matar a sessão tmux era, pro systemd, o agente caindo — e
    ele repunha. O journal do barsi guardou as três tentativas do Rica em
    `Scheduled restart job, restart counter is at 3`.
    """
    diario: list[str] = []
    resultado = _desliga_com_unit_ativa("barsi", diario)

    assert resultado["unit_parada"] is True
    parada = diario.index("sudo -n systemctl stop borges-clawd@barsi.service")
    # Antes do kill-session, senão o supervisor repõe o que acabamos de matar.
    assert parada < diario.index("kill-session barsi")


def test_agente_sem_unit_duravel_nao_gasta_sudo() -> None:
    """Quem ainda não migrou desliga pelo caminho de sempre: tmux + scopes."""
    diario: list[str] = []

    def sem_unit(argv, **_kwargs):
        diario.append(" ".join(argv))
        ativa = argv[:2] == ["systemctl", "is-active"]
        return subprocess.CompletedProcess(argv, 0 if ativa else 5, "inactive\n" if ativa else "", "")

    with (
        patch("services.tmux_driver.subprocess.run", side_effect=sem_unit),
        patch("services.tmux_driver._server_for", return_value=_servidor(True, diario)),
    ):
        resultado = tmux_driver._shutdown_agent_sync("lucas")

    assert resultado["unit_parada"] is False
    assert not any(linha.startswith("sudo") for linha in diario)


def test_desligar_sem_boot_em_curso_nao_inventa_cancelamento() -> None:
    diario: list[str] = []

    def sem_unit(argv, **_kwargs):
        diario.append(" ".join(argv))
        return subprocess.CompletedProcess(argv, 5, "", "Unit not loaded.")

    with (
        patch("services.tmux_driver.subprocess.run", side_effect=sem_unit),
        patch("services.tmux_driver._server_for", return_value=_servidor(False, diario)),
    ):
        resultado = tmux_driver._shutdown_agent_sync("lucas")

    assert resultado["boot_cancelado"] is False


def test_nome_de_sessao_forjado_nao_vira_argumento_de_systemctl() -> None:
    with patch("services.tmux_driver.subprocess.run") as roda:
        assert tmux_driver._stop_boot_unit("canario; rm -rf /") is False
    roda.assert_not_called()


def test_unit_ja_registrada_vira_boot_em_curso_e_nao_erro_cru() -> None:
    """O systemd tem duas frases pro mesmo estado; casar só uma vazava a outra."""
    recusa = subprocess.CompletedProcess(
        [],
        1,
        "",
        "Failed to start transient service unit: Unit cockpit-ligar-canario.service "
        "was already loaded or has a fragment file.",
    )

    with (
        patch("services.tmux_driver._shutdown_agent_sync", return_value={}),
        patch("services.tmux_driver.subprocess.run", return_value=recusa),
    ):
        try:
            tmux_driver._boot_agent_sync("canario")
        except tmux_driver.TmuxSessionBusyError as exc:
            assert "já está em curso" in str(exc)
        else:  # pragma: no cover - o teste só passa pela exceção certa
            raise AssertionError("boot recusado devia virar TmuxSessionBusyError")


def test_boot_nao_leva_o_servidor_tmux_junto_ao_terminar() -> None:
    """Incidente 07/09/2026: o agente caía sozinho minutos depois de ligar.

    O `subir-frota.sh` cria o servidor tmux DENTRO do cgroup da unit de boot.
    Com o `KillMode=control-group` que o systemd assume por padrão, o fim do
    script matava todo o cgroup — servidor tmux e agente junto. Daniel e Pavan
    dividiam o socket `default`, então cada boot derrubava os dois.
    """
    with (
        patch("services.tmux_driver._shutdown_agent_sync", return_value={}),
        patch("services.tmux_driver.subprocess.run") as roda,
        patch("services.tmux_driver._LIGAR_TIMEOUT_S", 0.0),
    ):
        roda.return_value = subprocess.CompletedProcess([], 0, "", "")
        tmux_driver._boot_agent_sync("canario")

    argv = roda.call_args.args[0]
    assert "-p" in argv, "o boot precisa declarar propriedade na unit transiente"
    assert argv[argv.index("-p") + 1] == "KillMode=process"


def test_boot_espera_a_unit_anterior_sair_do_registro() -> None:
    """O `KillMode=process` deixa a unit do boot anterior carregada.

    Ela segura o servidor tmux no cgroup e só sai do registro ~50ms depois de o
    `_shutdown_agent_sync` acima matar esse servidor. Disparar o `systemd-run`
    dentro dessa janela é recusado por nome já registrado, e o Rica via "boot já
    está em curso" num agente parado — o botão só pegava no segundo clique.
    """
    ordem: list[str] = []
    estados = iter(["loaded", "not-found"])

    def registra(argv, **_kwargs):
        if argv[:3] == ["systemctl", "--user", "show"]:
            estado = next(estados, "not-found")
            ordem.append(f"consulta:{estado}")
            return subprocess.CompletedProcess(argv, 0, f"{estado}\n", "")
        ordem.append(argv[0])
        return subprocess.CompletedProcess(argv, 0, "", "")

    with (
        patch("services.tmux_driver._shutdown_agent_sync", return_value={}),
        patch("services.tmux_driver.subprocess.run", side_effect=registra),
        patch("services.tmux_driver._LIGAR_TIMEOUT_S", 0.0),
    ):
        tmux_driver._boot_agent_sync("canario")

    assert "consulta:loaded" in ordem, "o boot precisa conferir se a unit anterior saiu"
    assert ordem.index("systemd-run") > ordem.index("consulta:not-found"), (
        "o `systemd-run` foi disparado com a unit anterior ainda registrada"
    )


def test_espera_da_unit_nao_estoura_o_proprio_teto() -> None:
    """O teto de 5s da espera vale pro laço INTEIRO, não por volta.

    Cada consulta ao systemd tinha o timeout de parada de scope (20s), quatro
    vezes o teto anunciado: com o gerente `--user` lento — que é justamente o
    estado em que unit transiente se acumula sem descarregar — uma volta
    iniciada em 4,99s ainda podia segurar uma das quatro threads do executor
    por mais 20s.
    """
    limites: list[float] = []

    def registra(argv, **kwargs):
        if argv[:3] == ["systemctl", "--user", "show"]:
            limites.append(kwargs.get("timeout"))
            return subprocess.CompletedProcess(argv, 0, "loaded\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    with patch("services.tmux_driver.subprocess.run", side_effect=registra):
        tmux_driver._aguarda_unit_de_boot_sumir("canario")

    assert limites, "a espera não chegou a consultar o systemd"
    assert all(t is not None for t in limites), "consulta sem timeout pendura o Ligar"
    assert max(limites) <= tmux_driver._BOOT_UNIT_LIMPEZA_TIMEOUT_S, (
        f"consulta com timeout de {max(limites)}s dentro de um teto de "
        f"{tmux_driver._BOOT_UNIT_LIMPEZA_TIMEOUT_S}s"
    )
