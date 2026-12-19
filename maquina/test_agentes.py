"""Largada e trava da sessão aberta por fora do cockpit (agentes.py)."""
import http.client
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import uuid
from unittest.mock import Mock, call, patch

import pytest

PASTA = Path(__file__).resolve().parent
HEX = "0123456789abcdef0123456789abcdef"


@pytest.fixture
def g(tmp_path, monkeypatch):
    config = dict(ip_tailscale="100.64.0.1", porta=8787, janela_tokens=200000,
                  claude="/bin/true", path="/usr/bin:/bin",
                  agentes=[dict(id="canario", nome="Canário", socket="canario-" + uuid.uuid4().hex[:8],
                                sessao="canario", boot=False, cwd=str(tmp_path), flags=[],
                                state_dir=str(tmp_path / "tg"))])
    arquivo = tmp_path / "agentes.json"
    arquivo.write_text(json.dumps(config))
    monkeypatch.setenv("COCKPIT_MAQUINA_CONFIG", str(arquivo))
    spec = importlib.util.spec_from_file_location("agentes_teste", PASTA / "agentes.py")
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    modulo.ESTADO = tmp_path / "estado"
    modulo.PROC = tmp_path / "proc"
    modulo.OPENCODE_ENV = tmp_path / "opencode.env"
    return modulo


def processo(g, pid, cgroup, argv):
    pasta = g.PROC / str(pid)
    pasta.mkdir(parents=True)
    (pasta / "cgroup").write_text("0::/user.slice/user@1000.service/app.slice/" + cgroup + "\n")
    (pasta / "cmdline").write_bytes(b"\0".join(os.fsencode(v) for v in argv) + b"\0")


class Tmux:
    """Servidor tmux de mentira: registra chamadas e responde has-session/display-message."""

    def __init__(self, pid=None):
        self.pid, self.chamadas = pid, []

    def __call__(self, a, *args):
        self.chamadas.append(args)
        if self.pid is None:
            return subprocess.CompletedProcess(args, 1, "", "no server")
        if args[0] == "display-message":
            return subprocess.CompletedProcess(args, 0, f"{self.pid}\n", "")
        if args[0] == "list-panes":
            return subprocess.CompletedProcess(args, 0, "%0\t999999\t0\n", "")
        return subprocess.CompletedProcess(args, 0, "", "")


MANUAL = ["tmux", "-L", "canario", "new-session", "-d", "-s", "canario", "bash", "-c", "exec claude"]


def test_sem_sessao_nao_e_de_ninguem(g, monkeypatch):
    monkeypatch.setattr(g, "tmux", Tmux(None))
    assert g.do_cockpit(g.AGENTES["canario"]) is None


def test_scope_do_cockpit_e_do_cockpit(g, monkeypatch):
    processo(g, 10, f"cockpit-tmux-canario-{HEX}.scope", MANUAL)
    monkeypatch.setattr(g, "tmux", Tmux(10))
    assert g.do_cockpit(g.AGENTES["canario"]) is True


def test_lancador_do_cockpit_na_linha_de_comando_e_do_cockpit(g, monkeypatch):
    argv = ["/usr/bin/tmux", "-L", "canario", "new-session", "/usr/bin/python3",
            str(g.PASTA / "agentes.py"), "--exec", "canario", "--channels", "plugin:telegram@x"]
    processo(g, 11, "tmux-spawn-abc.scope", argv)
    monkeypatch.setattr(g, "tmux", Tmux(11))
    assert g.do_cockpit(g.AGENTES["canario"]) is True


@pytest.mark.parametrize("cgroup", ["tmux-spawn-0d47e8e5.scope",
                                    f"cockpit-tmux-fluytpos-{HEX}.scope",
                                    "cockpit-tmux-canario-xyz.scope"])
def test_tmux_aberto_a_mao_e_de_fora(g, monkeypatch, cgroup):
    processo(g, 12, cgroup, MANUAL)
    monkeypatch.setattr(g, "tmux", Tmux(12))
    assert g.do_cockpit(g.AGENTES["canario"]) is False


def test_sem_leitura_do_processo_conta_como_de_fora(g, monkeypatch):
    monkeypatch.setattr(g, "tmux", Tmux(13))  # /proc/13 não existe
    assert g.do_cockpit(g.AGENTES["canario"]) is False


def test_ligar_recusa_sessao_de_fora_sem_subir_nada(g, monkeypatch):
    processo(g, 14, "tmux-spawn-abc.scope", MANUAL)
    falso = Tmux(14)
    monkeypatch.setattr(g, "tmux", falso)
    monkeypatch.setattr(g, "rodar", lambda *a, **k: pytest.fail("não deveria chamar systemd-run"))
    with pytest.raises(ValueError, match="por fora do cockpit"):
        g.ligar(g.AGENTES["canario"])
    assert not any(c[0] in {"new-session", "kill-session", "send-keys"} for c in falso.chamadas)


def test_ligar_com_sessao_do_cockpit_segue_ja_no_ar(g, monkeypatch):
    processo(g, 15, f"cockpit-tmux-canario-{HEX}.scope", MANUAL)
    monkeypatch.setattr(g, "tmux", Tmux(15))
    assert g.ligar(g.AGENTES["canario"]) == "já no ar"


@pytest.fixture
def largada(g, monkeypatch):
    rodar = Mock(return_value=subprocess.CompletedProcess([], 0))
    api = Mock()
    monkeypatch.setattr(http.client, "HTTPConnection", api)
    monkeypatch.setattr(g, "ligado", Mock(side_effect=[False, False, True]))
    monkeypatch.setattr(g.shutil, "which", lambda nome: "/usr/bin/" + nome)
    monkeypatch.setattr(g, "rodar", rodar)
    monkeypatch.setattr(g, "tmux", Tmux(None))
    monkeypatch.setattr(g, "iniciar_vigia", Mock())
    return rodar, api


def resposta_card(status, payload):
    return Mock(status=status, read=Mock(return_value=json.dumps(payload).encode()))


@pytest.fixture
def executar_largada(g, monkeypatch, largada):
    rodar, _ = largada

    def executar(acao="ligar"):
        getattr(g, acao)(g.AGENTES["canario"])
        argv = rodar.call_args.args[0]
        monkeypatch.setattr(g.sys, "argv", argv[argv.index("--exec") - 1:])
        execve = Mock()
        monkeypatch.setattr(g.os, "execve", execve)
        assert g.main() == 0
        return execve.call_args.args[1:]

    return executar


@pytest.mark.parametrize("acao", ["ligar", "relancar"])
def test_largada_aplica_card_pela_sessao_mesmo_com_slug_diferente(g, monkeypatch, largada, executar_largada, acao):
    _, api = largada
    monkeypatch.setattr(g, "desligar", Mock())
    card = dict(slug="canarinho", tmux_session="canario", motor_familia="anthropic",
                state_model="sonnet", motor_esforco="xhigh")
    conexao = api.return_value
    conexao.getresponse.side_effect = [resposta_card(404, {}), resposta_card(200, [card])]
    a = g.AGENTES["canario"]
    a["flags"] = ["--model=claude-opus-5-5", "--effort", "medium", "--settings", "/local/settings.json"]

    argv, _ = executar_largada(acao)
    assert "--model=claude-opus-5-5" not in argv and "medium" not in argv
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--effort") + 1] == "xhigh"
    assert argv[argv.index("--settings") + 1] == "/local/settings.json"
    assert a["flags"][0] == "--model=claude-opus-5-5"
    assert conexao.request.call_args_list == [
        call("GET", "/api/agents/canario"), call("GET", "/api/agents"),
    ]


@pytest.mark.parametrize(("familia", "modelo", "esforco", "esperado"), [
    (None, "sonnet $(invalido)", "high", ("claude-opus-5-5", "high")),
    (None, "opus[1m]", ["max"], ("opus[1m]", "medium")),
])
def test_largada_valida_familia_modelo_e_esforco(g, largada, executar_largada, familia, modelo, esforco, esperado):
    _, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", model_family=familia, state_model=modelo, motor_esforco=esforco,
    ))
    a = g.AGENTES["canario"]
    a["flags"] = ["--model", "claude-opus-5-5", "--effort", "medium"]
    argv, _ = executar_largada()
    assert (argv[argv.index("--model") + 1], argv[argv.index("--effort") + 1]) == esperado
    assert modelo not in argv or modelo == esperado[0]


def test_largada_sem_api_preserva_env_e_flags(g, monkeypatch, largada, executar_largada):
    _, api = largada
    api.return_value.request.side_effect = TimeoutError
    pausa = Mock()
    monkeypatch.setattr(g.time, "sleep", pausa)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18765")
    a = g.AGENTES["canario"]
    a["flags"] = ["--model=claude-opus-5-5", "--effort", "medium"]
    argv, env = executar_largada()
    assert "--model=claude-opus-5-5" in argv and argv[argv.index("--effort") + 1] == "medium"
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18765"
    assert api.call_count == 3
    assert pausa.call_args_list == [call(2), call(2)]
    assert "canario" in (g.ESTADO / "boot.log").read_text()
    assert "card indisponível" in (g.ESTADO / "boot.log").read_text()


def test_largada_aplica_card_quando_api_volta_na_terceira_tentativa(g, monkeypatch, largada, executar_largada):
    _, api = largada
    api.return_value.getresponse.side_effect = [
        http.client.RemoteDisconnected,
        resposta_card(503, {}),
        resposta_card(200, dict(tmux_session="canario", motor_familia="anthropic", state_model="sonnet")),
    ]
    pausa = Mock()
    monkeypatch.setattr(g.time, "sleep", pausa)

    argv, _ = executar_largada()

    assert argv[argv.index("--model") + 1] == "sonnet"
    assert api.call_count == 3
    assert pausa.call_args_list == [call(2), call(2)]
    assert not (g.ESTADO / "boot.log").exists()


def test_largada_anthropic_limpa_env_do_motor(g, largada, executar_largada, tmp_path):
    _, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", motor_familia="anthropic", model_family="codex-proxy",
    ))
    arquivo = tmp_path / "agente.env"
    arquivo.write_text("".join(f"{nome}=residuo\n" for nome in g.MOTOR_CHAVES) + "OUTRA_VAR=local\n")
    arquivo.chmod(0o600)
    g.AGENTES["canario"]["env_arquivo"] = str(arquivo)

    _, env = executar_largada()

    assert not set(g.MOTOR_CHAVES).intersection(env)
    assert env["OUTRA_VAR"] == "local"


@pytest.mark.parametrize(("modelo", "esforco", "esperado"), [
    ("deepseek-v4.1-flash", "high", "deepseek-v4.1-flash"),
    ("sonnet", "medium", "deepseek-v4.1-flash[1m]"),
])
def test_largada_opencode(g, monkeypatch, largada, executar_largada, modelo, esforco, esperado):
    _, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", model_family="opencode", state_model=modelo, motor_esforco=esforco,
    ))
    chave = uuid.uuid4().hex
    g.OPENCODE_ENV.write_text(f"ANTHROPIC_API_KEY={chave}\nOUTRA_VAR=ignorada\n")
    g.OPENCODE_ENV.chmod(0o600)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "unused")
    monkeypatch.delenv("OUTRA_VAR", raising=False)
    g.AGENTES["canario"]["flags"] = ["--model", "opus", "--effort=low"]

    argv, env = executar_largada()

    if env.get("ANTHROPIC_API_KEY") != chave or any(chave in arg for arg in argv):
        pytest.fail("A credencial deve chegar apenas pelo ambiente")
    assert not {"ANTHROPIC_AUTH_TOKEN", "OUTRA_VAR"}.intersection(env)
    assert env["ANTHROPIC_BASE_URL"] == "https://opencode.ai/zen/go"
    assert all(env.get(nome) == esperado for nome in g.MOTOR_MODELO_VARS)
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL_NAME"] == "DeepSeek V4.1-Flash (OpenCode Go)"
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL_DESCRIPTION"] == f"Motor {esperado}"
    assert env["ENABLE_TOOL_SEARCH"] == "false"
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "1048576"
    assert "--effort=low" not in argv and "opus" not in argv
    assert argv[argv.index("--model") + 1] == esperado
    if esforco == "high":
        assert argv[argv.index("--effort") + 1] == "high"
    else:
        assert "--effort" not in argv
        assert f"Usando {esperado}" in (g.ESTADO / "boot.log").read_text()


@pytest.mark.parametrize(("modelo", "esforco", "esperado", "codigo"), [
    ("gpt-6-astra[1m]", "xhigh", "gpt-6-astra[1m]", 0),
    (None, "ultra", "gpt-6.2-sol[1m]", 1),
])
def test_largada_codex_proxy(g, monkeypatch, largada, executar_largada, modelo, esforco, esperado, codigo):
    rodar, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", motor_familia="codex-proxy", state_model=modelo,
        motor_esforco="low", codex_reasoning_effort=esforco,
    ))
    api.side_effect = [api.return_value, Mock(getresponse=Mock(return_value=Mock(status=200)))]
    rodar.side_effect = [subprocess.CompletedProcess([], 0), subprocess.CompletedProcess([], codigo)]
    monkeypatch.setenv("ANTHROPIC_API_KEY", uuid.uuid4().hex)
    monkeypatch.setenv("ANTHROPIC_DEFAULT_OPUS_MODEL", "opus")
    monkeypatch.setenv("CLAUDE_CODE_EFFORT_LEVEL", "medium")
    g.AGENTES["canario"]["flags"] = ["--model=opus", "--effort", "high"]

    argv, env = executar_largada()

    assert rodar.call_args == call(["systemctl", "--user", "start", "claude-code-proxy.service"])
    assert not {"ANTHROPIC_API_KEY", "ANTHROPIC_DEFAULT_OPUS_MODEL"}.intersection(env)
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18765"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "unused"
    assert env["ANTHROPIC_MODEL"] == argv[argv.index("--model") + 1] == esperado
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == "gpt-5.6-luna[1m]"
    assert env["ENABLE_TOOL_SEARCH"] == "false"
    assert env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] == "272000"
    assert env["CLAUDE_CODE_DISABLE_NONSTREAMING_FALLBACK"] == "1"
    assert "--model=opus" not in argv and "--effort" not in argv and "high" not in argv
    if codigo:
        assert "CLAUDE_CODE_EFFORT_LEVEL" not in env
        log = (g.ESTADO / "boot.log").read_text()
        assert f"Usando {esperado}" in log
        assert "falha ao iniciar claude-code-proxy.service" in log
    else:
        assert env["CLAUDE_CODE_EFFORT_LEVEL"] == "xhigh"


@pytest.mark.parametrize("pronto", [True, False])
def test_largada_codex_espera_healthz_apos_start(g, monkeypatch, largada, executar_largada, pronto):
    rodar, api = largada
    conexao_card = api.return_value
    conexao_card.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", motor_familia="codex-proxy", state_model="gpt-6.2-sol[1m]",
    ))
    proxy = Mock()
    proxy.getresponse.side_effect = (
        [ConnectionRefusedError, Mock(status=503), Mock(status=200)] if pronto else TimeoutError
    )

    def conectar(host, porta, timeout):
        if porta == 8002:
            return conexao_card
        assert host == "127.0.0.1" and porta == 18765 and 0 < timeout <= 1
        assert rodar.call_args == call(["systemctl", "--user", "start", "claude-code-proxy.service"])
        return proxy

    agora = 0

    def dormir(segundos):
        nonlocal agora
        agora += segundos

    api.side_effect = conectar
    monkeypatch.setattr(g, "time", Mock(wraps=g.time, monotonic=lambda: agora, sleep=dormir))
    argv, _ = executar_largada()

    assert argv[argv.index("--model") + 1] == "gpt-6.2-sol[1m]"
    assert proxy.request.call_args_list == [call("GET", "/healthz")] * (3 if pronto else 10)
    assert agora == (2 if pronto else 10)
    log = g.ESTADO / "boot.log"
    if pronto:
        assert not log.exists()
    else:
        assert "não respondeu com sucesso a /healthz em 10s" in log.read_text()


@pytest.mark.parametrize("modo", [None, 0o644, 0o600])
def test_largada_opencode_sem_chave_preserva_env_e_flags(g, monkeypatch, largada, executar_largada, modo):
    _, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, dict(
        tmux_session="canario", motor_familia="opencode", state_model="deepseek-v4.1-flash[1m]",
    ))
    if modo is not None:
        g.OPENCODE_ENV.write_text(f"ANTHROPIC_API_KEY={uuid.uuid4().hex}\n" if modo == 0o644 else "# sem chave\n")
        g.OPENCODE_ENV.chmod(modo)
    chave_local = uuid.uuid4().hex
    monkeypatch.setenv("ANTHROPIC_API_KEY", chave_local)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:18765")
    g.AGENTES["canario"]["flags"] = ["--model=opus", "--effort", "high"]

    argv, env = executar_largada()

    if env.get("ANTHROPIC_API_KEY") != chave_local:
        pytest.fail("A credencial local deve ser preservada")
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18765"
    assert "--model=opus" in argv and argv[argv.index("--effort") + 1] == "high"
    assert "credencial do OpenCode indisponível" in (g.ESTADO / "boot.log").read_text()


@pytest.mark.parametrize("troca_id", [str(uuid.UUID(int=123)), None, "-" * 36])
@patch.dict(os.environ, {"FROTA_TROCA_ID": "herdado-de-outro-boot"}, clear=True)
def test_largada_limita_uuid_ao_ambiente_do_claude(g, monkeypatch, largada, troca_id):
    rodar, api = largada
    api.return_value.getresponse.return_value = resposta_card(200, {"tmux_session": "canario"})
    if troca_id is not None:
        os.environ["COCKPIT_LANCADOR_TROCA_ID"] = troca_id
    monkeypatch.setattr(g.sys, "argv", ["agentes.py", "ligar", "canario"])
    if troca_id == "-" * 36:
        with pytest.raises(ValueError, match="id da troca de motor inválido"):
            g.main()
        rodar.assert_not_called()
        return

    g.main()
    argv = rodar.call_args.args[0]
    monkeypatch.setattr(g.sys, "argv", argv[argv.index("--exec") - 1:])
    executar = Mock()
    monkeypatch.setattr(g.os, "execve", executar)
    g.main()
    _, claude_argv, env = executar.call_args.args
    assert env.get("FROTA_TROCA_ID") == troca_id
    assert "COCKPIT_LANCADOR_TROCA_ID" not in env
    assert claude_argv == ["/bin/true", "--dangerously-skip-permissions", "--channels",
                           "plugin:telegram@claude-plugins-official"]


@pytest.mark.parametrize("acao", ["desligar", "relancar"])
def test_desligar_e_relancar_nao_matam_sessao_de_fora(g, monkeypatch, acao):
    processo(g, 16, "tmux-spawn-abc.scope", MANUAL)
    falso = Tmux(16)
    monkeypatch.setattr(g, "tmux", falso)
    with pytest.raises(ValueError, match="por fora do cockpit"):
        getattr(g, acao)(g.AGENTES["canario"])
    assert not any(c[0] in {"kill-session", "send-keys"} for c in falso.chamadas)


def test_enviar_recusa_sessao_de_fora(g, monkeypatch):
    processo(g, 17, "tmux-spawn-abc.scope", MANUAL)
    falso = Tmux(17)
    monkeypatch.setattr(g, "tmux", falso)
    with pytest.raises(ValueError, match="por fora do cockpit"):
        g.enviar(g.AGENTES["canario"], "compactar", forcar=True)
    assert not any(c[0] == "send-keys" for c in falso.chamadas)


def test_estado_marca_fora_e_nao_troca_a_conversa_salva(g, monkeypatch):
    processo(g, 18, "tmux-spawn-abc.scope", MANUAL)
    monkeypatch.setattr(g, "tmux", Tmux(18))
    monkeypatch.setattr(g, "processo_claude", lambda pid: (4242, {"sessionId": "conversa-manual", "status": "idle"}))
    monkeypatch.setattr(g, "idade_processo", lambda pid: 5)
    e = g.estado(g.AGENTES["canario"], detalhar=False)
    assert e["ligado"] is True and e["fora"] is True
    assert not (g.ESTADO / "canario.session").exists()


def test_estado_do_cockpit_nao_e_fora_e_grava_a_conversa(g, monkeypatch):
    processo(g, 19, f"cockpit-tmux-canario-{HEX}.scope", MANUAL)
    monkeypatch.setattr(g, "tmux", Tmux(19))
    monkeypatch.setattr(g, "processo_claude", lambda pid: (4242, {"sessionId": "conversa-boa", "status": "idle"}))
    monkeypatch.setattr(g, "idade_processo", lambda pid: 5)
    e = g.estado(g.AGENTES["canario"], detalhar=False)
    assert e["fora"] is False
    assert (g.ESTADO / "canario.session").read_text().strip() == "conversa-boa"


def test_estado_desligado_nao_e_fora(g, monkeypatch):
    monkeypatch.setattr(g, "tmux", Tmux(None))
    e = g.estado(g.AGENTES["canario"], detalhar=False)
    assert e["ligado"] is False and e["fora"] is False


@pytest.mark.skipif(not shutil.which("tmux"), reason="sem tmux")
def test_tmux_real_aberto_a_mao_e_de_fora(g, monkeypatch):
    # Servidor tmux de verdade, num socket descartável, como o canario foi aberto.
    monkeypatch.setattr(g, "PROC", Path("/proc"))
    a = g.AGENTES["canario"]
    subprocess.run(["tmux", "-L", a["socket"], "-f", "/dev/null", "new-session", "-d", "-s", a["sessao"],
                    "sleep", "30"], check=True, timeout=10)
    try:
        assert g.do_cockpit(a) is False
        with pytest.raises(ValueError, match="por fora do cockpit"):
            g.ligar(a)
        assert g.ligado(a)  # a trava não derruba a sessão
    finally:
        subprocess.run(["tmux", "-L", a["socket"], "kill-server"], timeout=10)


@pytest.mark.parametrize("texto, esperado", [
    ("\x1b[2msugestão\x1b[0m", ""),
    ("\x1b[2m\x1b[37msugestão\x1b[22mdigitado", "digitado"),
    ("\x1b[32mtexto\x1b[0m\x1b[2m sugerido", "texto"),
    ("\x1b[38;2;0;22;2mtexto\x1b[0m", "texto"),
    ("\x1b[2m \x1b[0;7mx\x1b[0m", "x"),
    ("\x1b[2m \x1b[22;1mx", "x"),
    ("\x1b[2m \x1b[mx", "x"),
    ("\ncontinuação", None),
])
def test_prompt_texto_esmaecido(g, texto, esperado):
    regua = "\x1b[2m──────\x1b[0m"
    assert g.prompt_texto(f"{regua}\n\x1b[35m❯\x1b[0m {texto}\n{regua}") == esperado


def vigia(g, nome):
    spec = importlib.util.spec_from_file_location(nome, PASTA / f"{nome}.py")
    modulo = importlib.util.module_from_spec(spec)
    with patch.dict("sys.modules", agentes=g):
        spec.loader.exec_module(modulo)
    return modulo


@pytest.mark.parametrize("depois, resultado", [(0, "reconectado"), (1, "continua parado")])
def test_telegram_parado(g, monkeypatch, depois, resultado):
    tg = vigia(g, "telegram_parado")
    a = g.AGENTES["canario"]
    env = Path(a["state_dir"]) / ".env"
    env.parent.mkdir()
    env.write_text("TELEGRAM_BOT_TOKEN=teste")
    env.chmod(0o600)
    marca = g.ESTADO / "canario.tg-parado"
    comando = "/mcp reconnect plugin:telegram:telegram"
    teclas = []

    def tmux(a, operacao, *args):
        saida = {"list-panes": "%0\t123", "display-message": "123"}.get(operacao, "")
        if operacao == "capture-pane":
            assert "-e" in args
            texto = comando if teclas else "\x1b[2msugestão\x1b[0m"
            saida = f"────\n❯ {texto}\n────"
        if operacao == "send-keys":
            teclas.append(args[-1])
        return subprocess.CompletedProcess(args, 0, saida, "")

    monkeypatch.setattr(g, "tmux", tmux)
    monkeypatch.setattr(g, "processo_claude", lambda pid: (pid, {"status": "idle"}))
    monkeypatch.setattr(g, "telegram_pid", Mock(side_effect=AssertionError))
    dormir = Mock()
    monkeypatch.setattr(tg.time, "sleep", dormir)
    inicio = tg.time.time()
    agora = Mock(return_value=inicio)
    monkeypatch.setattr(tg.time, "time", agora)
    consulta = Mock(side_effect=[1, 2, 3, 4, depois])
    tg.cuidar(a, consulta)
    agora.return_value = inicio + 59
    tg.cuidar(a, consulta)
    assert float(marca.read_text()) == inicio
    assert not teclas
    agora.return_value = inicio + 60
    tg.cuidar(a, consulta)
    assert consulta.call_args_list == [call("teste")] * 5
    assert teclas == [comando, "Enter"]
    dormir.assert_called_with(20)
    assert marca.exists() == bool(depois)
    assert f"telegram parado pendentes=4 → {resultado}" in (g.ESTADO / "reconnect.log").read_text()
    tg.cuidar(a, lambda token: 1)
    ultima = (g.ESTADO / "canario.tg-reconnect").stat().st_mtime
    agora.return_value = ultima + 299
    tg.cuidar(a, lambda token: 1)
    assert teclas == [comando, "Enter"]
    teclas.clear()
    agora.return_value = ultima + 300
    tg.cuidar(a, lambda token: 1)
    assert teclas == [comando, "Enter"]
    tg.cuidar(a, lambda token: 0)
    assert not marca.exists()


def test_fila_presa_enxerga_a_tela_do_agente(g, monkeypatch):
    # "=sessao" serve a has-session, mas capture-pane/send-keys pedem pane: com ele a
    # fila_presa lia tela vazia e nunca agia (achado em 19/12).
    if not shutil.which("tmux"):
        pytest.skip("sem tmux")
    a = g.AGENTES["canario"]
    subprocess.run(["tmux", "-L", a["socket"], "new-session", "-d", "-s", a["sessao"],
                    "printf 'ola-fila'; sleep 30"], check=True)
    try:
        spec = importlib.util.spec_from_file_location("fila_presa_teste", PASTA / "fila_presa.py")
        fila = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(__import__("sys").modules, "agentes", g)
        spec.loader.exec_module(fila)
        import time
        time.sleep(0.3)
        assert "ola-fila" in fila.tela(a)
    finally:
        subprocess.run(["tmux", "-L", a["socket"], "kill-server"])


@pytest.mark.parametrize("nome", ["telegram_parado", "fila_presa"])
def test_timer_ignora_sessao_de_fora(g, monkeypatch, nome):
    modulo = vigia(g, nome)
    monkeypatch.setattr(g, "tmux", Tmux(123))
    with patch.object(modulo, "cuidar") as cuidar:
        modulo.main()
        cuidar.assert_not_called()
        monkeypatch.setattr(g, "do_cockpit", lambda a: True)
        modulo.main()
        cuidar.assert_called_once_with(g.AGENTES["canario"])


@pytest.mark.parametrize("caso", ["ocupado", "texto", "trava", "ambiguo", "zerou"])
def test_telegram_desiste_sem_espera_tecla_ou_log(g, monkeypatch, caso):
    tg = vigia(g, "telegram_parado")
    g.ESTADO.mkdir()
    marca = g.ESTADO / "canario.tg-parado"
    marca.write_text("0")
    monkeypatch.setattr(g, "ler_env_arquivo", lambda _: {"TELEGRAM_BOT_TOKEN": "teste"})
    status = "busy" if caso == "ocupado" else "idle"
    monkeypatch.setattr(g, "processo_claude", lambda pid: (pid, {"status": status}))
    if caso == "trava":
        monkeypatch.setattr(g.fcntl, "flock", Mock(side_effect=BlockingIOError))
    pane = "" if caso == "ambiguo" else "%0\t123"
    texto = "x" if caso == "texto" else ""
    saidas = {"list-panes": pane, "display-message": "123", "capture-pane": f"────\n❯ {texto}\n────"}
    monkeypatch.setattr(g, "tmux", lambda a, op, *args: subprocess.CompletedProcess(args, 0, saidas[op]))
    monkeypatch.setattr(tg.time, "sleep", Mock(side_effect=AssertionError))
    tg.cuidar(g.AGENTES["canario"], Mock(side_effect=[1, int(caso != "zerou")]))
    assert marca.exists() == (caso != "zerou")
    assert not (g.ESTADO / "reconnect.log").exists()


@pytest.mark.parametrize("caso", ["ocupado", "pane", "claude", "sessao", "turno", "texto", "fila", "ok"])
def test_fila_revalida_antes_do_escape(g, monkeypatch, tmp_path, caso):
    fila = vigia(g, "fila_presa")
    arquivo = tmp_path / "fila.jsonl"
    arquivo.write_text('{"type":"queue-operation","operation":"enqueue","timestamp":"2020-01-01T00:00:00Z"}\n')
    os.utime(arquivo, (1, 1))
    monkeypatch.setattr(g, "arquivo_sessao", lambda sid: arquivo)
    monkeypatch.setattr(fila.time, "sleep", lambda _: None)
    teclas = []

    def tmux(a, op, *args):
        dentro = (g.ESTADO / "canario.lock").exists()
        if op == "display-message":
            if dentro and caso == "fila":
                arquivo.write_text("{}\n")
            saida = "124" if dentro and caso == "pane" else "123"
        elif op == "capture-pane":
            texto = "x" if dentro and caso == "texto" else ""
            saida = f"────\n❯ {texto}\n────"
        else:
            assert op == "send-keys" and dentro
            teclas.append(args[-1])
            saida = ""
        return subprocess.CompletedProcess(args, 0, saida)

    monkeypatch.setattr(g, "tmux", tmux)
    inicial = {"sessionId": "a", "status": "busy" if caso == "ocupado" else "idle"}
    atual = {"sessionId": "b" if caso == "sessao" else "a", "status": "busy" if caso == "turno" else "idle"}
    monkeypatch.setattr(g, "processo_claude", Mock(side_effect=[(10, inicial), (11 if caso == "claude" else 10, atual)]))
    fila.cuidar(g.AGENTES["canario"])
    assert teclas == (["Escape"] if caso == "ok" else [])
