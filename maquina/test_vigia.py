"""Rondas com relógio, processos, tmux, Telegram e Avisos de mentira."""
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

LOGIN = """  Login
  Browser didn't open? Use the URL below to sign in (c to copy)
https://claude.ai/oauth/authorize?teste
  Paste code here if prompted
  >
  esc to cancel
"""
VAZIO = "──────\n❯ {}\n──────"
TEXTO = VAZIO.format("rascunho")
LIMITE = "Usage limit reached\n❯ 1. Buy extra credits"
SPINNER = "✻ Herding… (14m 15s · ↓ 35.2k tokens)\nesc to interrupt"
ENQUEUE = '{"type":"queue-operation","operation":"enqueue","timestamp":"2020-01-01T00:00:00Z"}\n'


class Vigia(unittest.TestCase):
    def substituir(self, obj, nome, valor):
        p = patch.object(obj, nome, valor)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.pasta = Path(tmp.name)
        self.a = dict(id="canario", sessao="canario", socket="borges-canario", nome="Canário",
                      cwd=tmp.name, flags=[], boot=False)
        config = self.pasta / "agentes.json"
        config.write_text(json.dumps(dict(ip_tailscale="100.64.0.1", porta=8787, janela_tokens=200000,
                                          claude="/bin/true", path="/bin", agentes=[self.a])))
        with patch.dict(os.environ, COCKPIT_MAQUINA_CONFIG=str(config)), patch.dict(sys.modules):
            self.v = importlib.import_module("vigia")
        v = self.v
        self.a = v.ag.AGENTES["canario"]
        self.substituir(v.ag, "ESTADO", self.pasta)
        self.substituir(v, "CARIMBO", self.pasta / "carimbo.json")
        self.origem = self.substituir(v.ag, "do_cockpit", Mock(return_value=True))
        self.arquivo = self.pasta / "a.jsonl"
        self.substituir(v.ag, "arquivo_sessao", lambda sid: self.arquivo if self.arquivo.exists() else None)
        self.substituir(v.ag, "tmux", self.tmux)
        self.dados = dict(status="idle", sessionId="a")
        self.processo = self.substituir(v.ag, "processo_claude", Mock(return_value=(10, self.dados)))
        self.substituir(v.time, "sleep", Mock())
        self.agora = self.substituir(v.time, "time", Mock(return_value=1800000000))
        self.aviso = self.substituir(v, "avisar", Mock(return_value="registrado"))
        self.ressuscitar = self.substituir(v, "ressuscitar", Mock(return_value="acionado"))
        self.consulta = self.substituir(v.tg, "consultar", Mock(return_value=2))
        self.teclas = []
        self.tela = VAZIO.format("")
        self.pane = "%0\t123"
        self.depois = None

    def tmux(self, a, op, *args):
        saida = ""
        if op == "list-panes":
            saida = self.pane
        else:
            self.assertIn("%0", args)
            if op == "capture-pane":
                self.assertIn("-e", args)
                saida = self.tela
            else:
                self.assertEqual(op, "send-keys")
                self.teclas.append(args[-1])
                if "-l" in args:
                    self.tela = self.depois or VAZIO.format(args[-1])
                elif args[-1] == "Enter":
                    self.tela = VAZIO.format("")
        return subprocess.CompletedProcess(args, 0, saida)

    def ciclo(self, segundos=30):
        self.agora.return_value += segundos
        self.v.ronda(self.a, self.v.cuidar)

    def provas(self):
        return [json.loads(p.read_text()) for p in sorted((self.pasta / "vigia").glob("*.json"))]

    def fila(self, texto=ENQUEUE):
        self.arquivo.write_text(texto)
        os.utime(self.arquivo, (1, 1))

    def telegram(self):
        self.a["state_dir"] = str(self.pasta)
        env = self.pasta / ".env"
        env.write_text("TELEGRAM_BOT_TOKEN=segredo")
        env.chmod(0o600)
        self.ciclo()

    def test_login_prioritario_e_aviso_unico(self):
        self.fila()
        self.tela = LOGIN
        for _ in range(3):
            self.ciclo()
        self.assertEqual(self.teclas, ["Escape"])
        self.aviso.assert_called_once()
        self.assertEqual([p["passo"] for p in self.provas()], ["Escape", "avisar"])
        self.assertEqual(self.provas()[0]["tela_antes"], LOGIN)
        self.assertFalse(self.v.login(LOGIN + TEXTO))

    def test_login_reconfirma_tela_e_identidade_sem_exigir_status(self):
        inicial = ("%0", 123, 10, "a", "busy")
        atual = (*inicial[:-1], None)
        for identidade, tela in ((atual, LIMITE), (("%0", 123, 11, "a", None), LOGIN),
                                 (atual, "\n" + LOGIN)):
            with patch.object(self.v, "observar", side_effect=[(inicial, LOGIN), (identidade, tela),
                                                              (identidade, tela)]):
                self.ciclo()
        self.assertEqual(self.teclas, ["Escape"])
        self.assertEqual([p["resultado"] for p in self.provas()], ["mudou", "mudou", "Escape enviado"])

    def test_fila_fim_idades_e_rearme(self):
        detectar = self.v.fila_presa
        self.assertFalse(detectar([ENQUEUE], 1577836800, 1577836844))
        self.assertTrue(detectar([ENQUEUE], 1577836800, 1577836845))
        self.assertFalse(detectar([ENQUEUE], 1577836801, 1577836845))
        self.assertFalse(detectar(['{}', ENQUEUE], 1, 1800000000))
        self.assertFalse(detectar([ENQUEUE.replace("enqueue", "dequeue"), ENQUEUE], 1, 1800000000))
        self.fila()
        self.tela = TEXTO
        self.ciclo()
        self.assertFalse(self.provas())
        self.tela = VAZIO.format("")
        self.ciclo()
        self.ciclo()
        self.fila("{}")
        self.ciclo()
        self.fila()
        self.ciclo()
        self.assertEqual(self.teclas, ["Escape", "Escape"])
        self.aviso.assert_called_once()

    def test_fila_modal_ou_desconhecida(self):
        self.fila()
        for tela in (LIMITE, "diálogo desconhecido"):
            self.tela = tela
            self.ciclo()
            self.ciclo()
            self.fila("{}")
            self.ciclo()
            self.fila()
        self.assertFalse(self.teclas)
        self.assertEqual(self.aviso.call_count, 2)
        self.assertEqual(self.provas()[0]["tela_depois"], LIMITE)

    def test_revalida_fila_e_sessao(self):
        self.fila()
        for caso in ("pane", "claude", "sessao", "turno", "texto", "fila"):
            with self.subTest(caso=caso):
                self.pane = "%0\t123"
                self.tela = VAZIO.format("")
                def mudou(pid):
                    self.processo.side_effect = None
                    if caso == "pane":
                        self.pane = "%0\t124"
                    if caso == "texto":
                        self.tela = TEXTO
                    if caso == "fila":
                        self.fila("{}")
                    return (10, self.dados)
                self.processo.side_effect = mudou
                self.processo.return_value = (11 if caso == "claude" else 10,
                    dict(status="busy" if caso == "turno" else "idle", sessionId="b" if caso == "sessao" else "a"))
                self.ciclo()
                self.assertFalse(self.teclas)

    def test_telegram_escada_e_zerou(self):
        self.telegram()
        self.ciclo(59)
        self.assertFalse(self.teclas)
        self.ciclo(1)
        self.ciclo()
        self.ciclo()
        self.ciclo()
        self.assertEqual(self.teclas, ["/reload-plugins", "Enter", "/mcp reconnect all", "Enter"])
        self.aviso.assert_called_once()
        self.consulta.return_value = 0
        self.ciclo()
        self.assertNotIn("segredo", (self.pasta / "canario.vigia.json").read_text())

    def test_telegram_reconsulta_e_confere_editor(self):
        self.telegram()
        self.consulta.side_effect = [2, 0]
        self.ciclo(60)
        self.consulta.side_effect = None
        self.ciclo()
        for tela in (LIMITE, TEXTO, SPINNER, VAZIO.format("") + "\n" + LIMITE):
            self.tela = tela
            self.ciclo(60)
        self.assertFalse(self.teclas)
        self.tela = VAZIO.format("")
        self.depois = LIMITE
        self.ciclo(60)
        self.assertEqual(self.teclas, ["/reload-plugins"])

    def test_fora_busy_ambiguo_trava(self):
        self.tela = LOGIN
        self.origem.return_value = False
        self.ciclo()
        self.origem.return_value = True
        self.dados["status"] = "busy"
        self.tela = VAZIO.format("")
        self.telegram()
        self.consulta.assert_not_called()
        self.fila()
        self.ciclo()
        self.tela = LOGIN
        self.dados["status"] = "idle"
        with self.v.ag.trava(self.a):
            self.ciclo()
        self.pane = ""
        self.ciclo()
        self.assertFalse(self.teclas)

    def test_spinner_cadencia_e_escada(self):
        self.dados["status"] = "busy"
        self.tela = SPINNER
        self.ciclo()
        for _ in range(65):
            self.ciclo()
        self.assertEqual(self.teclas, ["Escape", "Escape"])
        self.ressuscitar.assert_called_once()
        self.aviso.assert_called_once()
        self.assertEqual([p["passo"] for p in self.provas()], ["Escape", "Escape", "ressuscitar", "avisar"])

    def test_spinner_progresso_diario_modal(self):
        detectar = self.v.sessao.travada
        anterior = detectar({}, SPINNER, None, 0)
        mais = SPINNER.replace("35.2", "36")
        self.assertEqual(detectar(anterior, mais, 600, 300)["strikes"], 0)
        self.assertEqual(detectar(anterior, mais, 601, 300)["strikes"], 1)
        self.tela = SPINNER + "\n" + LIMITE
        for _ in range(8):
            self.ciclo(300)
        self.assertFalse(self.teclas)
        self.ressuscitar.assert_not_called()
        self.aviso.assert_called_once()

    def test_sumiu_e_carimbo(self):
        self.origem.return_value = None
        self.ciclo()
        self.ciclo(300)
        self.origem.return_value = True
        self.ciclo()
        self.v.CARIMBO.write_text('{"canario":1,"outro":2}')
        self.origem.return_value = None
        self.ciclo()
        self.ciclo(300)
        self.origem.return_value = True
        self.ciclo()
        self.assertEqual(json.loads(self.v.CARIMBO.read_text()), {"outro": 2})
        self.origem.return_value = None
        self.ciclo()
        self.ciclo(299)
        self.ressuscitar.assert_not_called()
        self.ciclo(1)
        self.ciclo(300)
        self.ressuscitar.assert_called_once_with(self.a, "sessao-ausente", "ausente em dois ciclos do vigia")

    def test_patch_unico_por_maquina(self):
        ativo = self.substituir(self.v.tg, "server_ativo", Mock(return_value=None))
        self.telegram()
        self.v.main()
        self.v.main()
        self.aviso.assert_called_once()
        server = self.pasta / "server.ts"
        ativo.return_value = server
        server.write_text("attempt >= 20, 60000")
        self.v.main()
        server.write_text("attempt >= 20, 60000, POLLING_BUDGET")
        self.v.main()
        self.assertEqual(self.aviso.call_count, 2)

    def test_outra_conta_exige_unit_e_usa_socket_cadastrado(self):
        dono = dict(usuario="outro", unit="agente.service", cwd="/home/outro/agente")
        self.substituir(self.v, "OUTRA_CONTA", {"canario": dono})
        saidas = ["42", "0::/system.slice/agente.service", self.pane, "", '{"status":"idle"}', SPINNER]
        rodar = self.substituir(self.v.ag, "rodar", Mock(side_effect=[
            subprocess.CompletedProcess([], 0, s) for s in saidas]))
        self.assertEqual(self.v.observar(self.a)[1], SPINNER)
        self.assertEqual(rodar.call_args.args[0][:7], ["sudo", "-n", "-u", "outro", "tmux", "-L", "borges-canario"])

    def test_erro_isolado_e_aviso_recusado_nao_marca_incidente(self):
        self.fila()
        self.tela = LIMITE
        self.aviso.side_effect = [RuntimeError("segredo"), "registrado", "registrado"]
        outro = dict(self.a, id="outro", sessao="outro")
        self.substituir(self.v.ag, "AGENTES", {"canario": self.a, "outro": outro})
        with patch("sys.stderr") as log:
            self.v.main()
        self.assertNotIn("segredo", str(log.mock_calls))
        self.assertEqual(self.aviso.call_count, 2)
        self.v.main()
        self.assertEqual(self.aviso.call_count, 3)
        self.assertEqual(self.provas()[0]["resultado"], "RuntimeError")

    def test_poller_prefere_versao_viva_e_semver_no_disco(self):
        tg = self.v.tg
        self.substituir(tg, "PLUGIN", self.pasta)
        for versao in ("0.0.9", "0.0.10"):
            (self.pasta / versao).mkdir()
        with patch.object(tg.subprocess, "run") as ps:
            ps.return_value.stdout = "bun --cwd /claude-plugins-official/telegram/0.0.9"
            self.assertEqual(tg.server_ativo(), self.pasta / "0.0.9/server.ts")
            ps.return_value.stdout = ""
            self.assertEqual(tg.server_ativo(), self.pasta / "0.0.10/server.ts")
        self.assertEqual(len(tg.patch_perdido("POLLING_BUDGET")), 3)

    def test_sessao_da_frota_vps_conta_como_do_cockpit(self):
        a = dict(self.a, sessao="caseiro", socket="borges-caseiro")
        ligar = "0::/user.slice/user@1002.service/app.slice/cockpit-ligar-caseiro.service"
        boot = ["tmux", "-S", f"/tmp/tmux-{os.getuid()}/borges-caseiro", "new-session", "-d", "-s", "caseiro", "-c", "/x"]
        self.assertTrue(self.v.boot_da_vps(a, ligar, ["tmux"]))
        self.assertTrue(self.v.boot_da_vps(a, "0::/system.slice/cron.service", boot))
        self.assertFalse(self.v.boot_da_vps(a, "0::/user.slice/x.scope", ["tmux", "-L", "borges-caseiro"]))
        self.assertFalse(self.v.boot_da_vps(a, "0::/app.slice/cockpit-ligar-daniel.service", boot[:6] + ["daniel"]))

    def test_login_reconhece_o_menu_de_metodo(self):
        menu = ("❯ /login\n  ⎿  Login interrupted\n" + "▔" * 50 + "\n  Login\n\n"
                "  Your login expired. Sign in again to continue.\n\n  Select login method:\n\n"
                "  ❯ 1. Claude account with subscription · Individual, Team, or Enterprise\n\n"
                "    2. Anthropic Console account · API usage billing\n\n"
                "    3. 3rd-party platform · Bedrock, Microsoft Foundry, Google Vertex AI\n\n"
                "  esc to cancel\n\n")
        self.assertTrue(self.v.login(menu))
        self.assertFalse(self.v.login(menu.replace("esc to cancel", "") + "────\n❯ \n────\n"))
