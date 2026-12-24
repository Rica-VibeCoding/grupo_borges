#!/usr/bin/env python3
"""Uma página, um processo, uma porta. Estado Linux e agentes sem bibliotecas externas."""
import ipaddress
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import math
from pathlib import Path
import shutil
import subprocess
import threading
import time
from urllib.parse import parse_qs

from agentes import AGENTES, CONFIG, PASTA, enviar, estado, rodar
import contas_claude
from maquinas import Falha, IDENT, Maquinas

INTERVALO = 3
# Sem ninguém olhando, a VPS mede a cada 15 s: a coleta de 3 s custava 4,5% de um núcleo o dia todo.
# Nas máquinas de mesa fica em 3 s, onde a régua de "Chrome parado" foi medida.
INTERVALO_SEM_PLATEIA = 15 if CONFIG.get("frota_vps", False) else INTERVALO
PLATEIA_S = 90  # o cockpit pergunta de 30 em 30 s
TRAVA = threading.Lock()
PEDIDO = threading.Condition()
ULTIMO_PEDIDO = -math.inf
FOTO = {"maquina": [], "agentes": [], "atualizado": None}
GPU = None
_GPU_EM = None
if CONFIG.get("frota_vps", False):
    from frota import MaquinasFrota
    MAQUINAS = MaquinasFrota(agentes=AGENTES.values())
else:
    MAQUINAS = Maquinas(agentes=AGENTES.values())


def ip_tailscale():
    try:
        r = rodar(["tailscale", "ip", "-4"], timeout=5)
        if r.returncode == 0:
            for linha in r.stdout.split():
                ip = ipaddress.IPv4Address(linha)
                if ip in ipaddress.ip_network("100.64.0.0/10"):
                    return str(ip)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return CONFIG["ip_tailscale"]  # Se não estiver atribuído, o bind falha; não abre outra interface.


def tempo(segundos):
    s = int(segundos)
    dias, s = divmod(s, 86400)
    horas, s = divmod(s, 3600)
    minutos = s // 60
    return (f"{dias}d " if dias else "") + f"{horas}h {minutos}min"


def temperatura():
    valores = []
    for base in Path("/sys/class/thermal").glob("thermal_zone*"):
        try:
            tipo = (base / "type").read_text().strip().lower()
            t = int((base / "temp").read_text()) / 1000
            if -20 < t < 150:
                valores.append((any(v in tipo for v in ("cpu", "pkg", "x86")), t))
        except (OSError, ValueError):
            pass
    if not valores:
        for arq in Path("/sys/class/hwmon").glob("hwmon*/temp*_input"):
            try:
                t = int(arq.read_text()) / 1000
                if -20 < t < 150:
                    valores.append((False, t))
            except (OSError, ValueError):
                pass
    preferidos = [t for cpu, t in valores if cpu] or [t for _, t in valores]
    return max(preferidos) if preferidos else None


def amostrar_gpu():
    global GPU, _GPU_EM
    if _GPU_EM is not None and time.monotonic() - _GPU_EM < 30:
        return
    valor = None
    try:
        r = subprocess.run([
            "nvidia-smi", "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu",
            "--format=csv,noheader,nounits",
        ], capture_output=True, text=True, timeout=5, check=True)
        campos = ("pct", "vram_usado_mb", "vram_total_mb", "temperatura_c")
        primeira = r.stdout.partition("\n")[0].split(",")
        valores = [None if v.strip() in {"N/A", "[N/A]"} else float(v) for v in primeira]
        if any(v is not None for v in valores) and all(v is None or math.isfinite(v) for v in valores):
            valor = dict(zip(campos, valores, strict=True))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    GPU = valor
    _GPU_EM = time.monotonic()


def bateria():
    resultados = []
    traducao = {"Charging": "carregando", "Discharging": "em uso",
                "Full": "cheia", "Not charging": "sem carregar", "Unknown": "estado desconhecido"}
    for base in Path("/sys/class/power_supply").glob("*"):
        try:
            if (base / "type").read_text().strip() != "Battery":
                continue
            if (base / "present").exists() and (base / "present").read_text().strip() == "0":
                continue
            capacidade = max(0, min(100, int((base / "capacity").read_text())))
            status = (base / "status").read_text().strip()
            resultados.append((base.name, capacidade, traducao.get(status, "estado desconhecido")))
        except (OSError, ValueError):
            pass
    return resultados


def maquina(cpu_pct):
    mem = {}
    for linha in Path("/proc/meminfo").read_text().splitlines():
        k, v = linha.split(":", 1)
        mem[k] = int(v.split()[0])
    ram = mem["MemTotal"] - mem["MemAvailable"]
    disco = shutil.disk_usage("/")
    up = float(Path("/proc/uptime").read_text().split()[0])
    campos = [
        {"nome": "CPU", "valor": "—" if cpu_pct is None else f"{cpu_pct:.0f}%", "pct": cpu_pct},
        {"nome": "RAM", "valor": f"{ram / 2**20:.1f} / {mem['MemTotal'] / 2**20:.1f} GiB",
         "pct": 100 * ram / mem["MemTotal"]},
        {"nome": "Disco /", "valor": f"{(disco.total - disco.free) / 2**30:.1f} / {disco.total / 2**30:.1f} GiB",
         "pct": 100 * (disco.total - disco.free) / disco.total},
        {"nome": "Ligada há", "valor": tempo(up), "pct": None},
    ]
    t = temperatura()
    if t is not None:
        campos.append({"nome": "Temperatura", "valor": f"{t:.0f} °C", "pct": None})
    for nome, pct, status in bateria():
        campos.append({"nome": "Bateria " + nome, "valor": f"{pct}% · {status}", "pct": pct, "bateria": True})
    return campos


def alguem_olhou():
    global ULTIMO_PEDIDO
    with PEDIDO:
        agora = time.monotonic()
        if agora - ULTIMO_PEDIDO > PLATEIA_S:
            PEDIDO.notify_all()  # quem abre a tela não espera a volta lenta terminar
        ULTIMO_PEDIDO = agora


def esperar(inicio):
    with PEDIDO:
        agora = time.monotonic()
        intervalo = INTERVALO if agora - ULTIMO_PEDIDO <= PLATEIA_S else INTERVALO_SEM_PLATEIA
        PEDIDO.wait(max(0.2, intervalo - (agora - inicio)))


def amostrar_recursos():
    # Consulta de agentes pode demorar: não atrasa os deltas de CPU.
    while True:
        inicio = time.monotonic()
        try:
            MAQUINAS.amostrar()
        except (OSError, ValueError) as exc:
            print(f"Coleta dos scopes: {exc}", flush=True)
        esperar(inicio)


def coletar():
    while True:
        inicio = time.monotonic()
        agentes, erro = [], None
        try:
            campos = maquina(MAQUINAS.cpu_total())
        except (OSError, ValueError, KeyError) as exc:
            campos, erro = [], "Não foi possível ler o estado da máquina."
            print(f"Coleta da máquina: {exc}", flush=True)
        amostrar_gpu()  # A consulta pode levar mais que o timeout da API de resumo.
        # A VPS usa o cockpit para operar os agentes; aqui só mede as sessões.
        for a in (() if CONFIG.get("frota_vps", False) else AGENTES.values()):
            try:
                e = estado(a)
                # A página não precisa de PID, pane ou caminhos internos.
                e.pop("pid", None); e.pop("pane", None)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                e = {"id": a["id"], "nome": a["nome"], "ligado": None,
                     "status": "desconhecido", "tokens": None, "modelo": None,
                     "segundos": None, "janela": CONFIG["janela_tokens"],
                     "erro": "Não foi possível consultar o agente."}
                print(f"Coleta de {a['id']}: {exc}", flush=True)
            agentes.append(e)
        with TRAVA:
            FOTO.update(maquina=campos, agentes=agentes, atualizado=time.time(), erro=erro)
        esperar(inicio)


class Servidor(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class H(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(40)

    def responder(self, codigo, dados, tipo="application/json; charset=utf-8"):
        if isinstance(dados, dict):
            dados = json.dumps(dados, ensure_ascii=False)
        corpo = dados.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'unsafe-inline'; "
                         "style-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
                         "frame-ancestors 'none'; form-action 'self'")
        self.end_headers()
        self.wfile.write(corpo)

    def host_valido(self):
        hosts = self.headers.get_all("Host", [])
        return hosts == [self.server.autoridade]

    def maquina_api(self):
        try:
            MAQUINAS.autorizar(self.headers.get_all("Authorization", []))
            if self.command == "GET":
                if self.path == "/api/maquina/conta":
                    return self.responder(200, contas_claude.listar_contas())
                if self.path.endswith("/resumo"):
                    return self.responder(200, MAQUINAS.resumo(MAQUINAS.cpu_total(), temperatura(), gpu=GPU))
                return self.responder(200, MAQUINAS.abertos())
            if self.headers.get_content_type() != "application/json":
                return self.responder(415, {"mensagem": "Formato de pedido inválido."})
            tamanhos = self.headers.get_all("Content-Length", [])
            if len(tamanhos) != 1 or self.headers.get("Transfer-Encoding"):
                raise ValueError("Tamanho de pedido inválido.")
            tamanho = int(tamanhos[0])
            if not 1 <= tamanho <= 1024:
                raise ValueError("Pedido muito grande ou vazio.")
            bruto = self.rfile.read(tamanho)
            if len(bruto) != tamanho:
                raise ValueError("Pedido incompleto.")
            dados = json.loads(bruto)
            if self.path == "/api/maquina/conta/ativa":
                if (not isinstance(dados, dict) or dados.keys() != {"conta_id"}
                        or not isinstance(dados["conta_id"], str)
                        or not IDENT.fullmatch(dados["conta_id"])):
                    raise ValueError("Informe somente um conta_id válido.")
                return self.responder(200, contas_claude.trocar_conta(dados["conta_id"]))
            if (not isinstance(dados, dict) or dados.keys() != {"id"}
                    or not isinstance(dados["id"], str) or not IDENT.fullmatch(dados["id"])):
                raise ValueError("Informe somente um id válido.")
            return self.responder(200, MAQUINAS.fechar(dados["id"]))
        except (Falha, contas_claude.FalhaConta) as exc:
            return self.responder(exc.status, {"mensagem": exc.mensagem})
        except (ValueError, UnicodeError) as exc:
            return self.responder(400, {"mensagem": str(exc)})
        except (OSError, subprocess.SubprocessError):
            return self.responder(503, {"mensagem": "Não foi possível consultar a máquina."})

    def do_GET(self):
        if not self.host_valido():
            return self.responder(403, {"mensagem": "Host recusado. Use o IP Tailscale e a porta do painel."})
        alguem_olhou()
        if self.path in {"/api/maquina/resumo", "/api/maquina/abertos", "/api/maquina/conta"}:
            return self.maquina_api()
        if self.path == "/":
            return self.responder(200, (PASTA / "painel.html").read_text(), "text/html; charset=utf-8")
        if self.path == "/api/estado":
            with TRAVA:
                foto = FOTO.copy()
            return self.responder(200, foto)
        self.responder(404, {"mensagem": "Página não encontrada."})

    def do_POST(self):
        if self.path in {"/api/maquina/fechar", "/api/maquina/conta/ativa"}:
            if not self.host_valido():
                return self.responder(403, {"mensagem": "Host recusado. Use o IP Tailscale e a porta do painel."})
            return self.maquina_api()
        # Origin é obrigatório no POST; comparar só Origin com Host permitiria DNS rebinding.
        if not self.host_valido() or self.headers.get_all("Origin", []) != ["http://" + self.server.autoridade]:
            return self.responder(403, {"mensagem": "Origem recusada. Abra o painel pelo IP Tailscale."})
        if self.path != "/api/acao":
            return self.responder(404, {"mensagem": "Ação não encontrada."})
        try:
            MAQUINAS.autorizar(self.headers.get_all("Authorization", []))
        except Falha as exc:
            return self.responder(exc.status, {"mensagem": exc.mensagem})
        if CONFIG.get("frota_vps", False):
            return self.responder(403, {"mensagem": "Use o cockpit para operar a frota."})
        if self.headers.get_content_type() != "application/x-www-form-urlencoded":
            return self.responder(415, {"mensagem": "Formato de pedido inválido."})
        try:
            tamanhos = self.headers.get_all("Content-Length", [])
            if len(tamanhos) != 1 or self.headers.get("Transfer-Encoding"):
                raise ValueError("Tamanho de pedido inválido.")
            tamanho = int(tamanhos[0])
            if not 1 <= tamanho <= 1024:
                raise ValueError("Pedido muito grande ou vazio.")
            bruto = self.rfile.read(tamanho)
            if len(bruto) != tamanho:
                raise ValueError("Pedido incompleto.")
            params = parse_qs(bruto.decode("utf-8"), keep_blank_values=True, strict_parsing=True, max_num_fields=3)
            if not {"agente", "acao"} <= params.keys() or not params.keys() <= {"agente", "acao", "forcar"}:
                raise ValueError("Campos inválidos.")
            if any(len(v) != 1 for v in params.values()):
                raise ValueError("Campos repetidos.")
            nome, acao = params["agente"][0], params["acao"][0]
            forcar = params.get("forcar", ["0"])[0]
            if nome not in AGENTES or acao not in {"ligar", "desligar", "compactar", "nova"} or forcar not in {"0", "1"}:
                raise ValueError("Agente, ação ou forcar inválido.")
        except (ValueError, UnicodeError) as exc:
            return self.responder(400, {"mensagem": str(exc)})
        try:
            if acao in {"ligar", "desligar"}:
                # Mesmo CLI que o boot usa: não existe uma segunda lógica de subir.
                r = rodar([str(PASTA / "agente.sh"), acao, nome], timeout=35)
                if r.returncode:
                    return self.responder(409, {"mensagem": r.stderr.strip() or "Ação não concluída."})
                mensagem = r.stdout.strip()
            else:
                mensagem = enviar(AGENTES[nome], acao, forcar == "1")
            self.responder(200, {"mensagem": mensagem})
        except ValueError as exc:
            self.responder(409, {"mensagem": str(exc)})
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Ação {acao}/{nome}: {exc}", flush=True)
            self.responder(503, {"mensagem": "Falha ao executar a ação. Consulte o journal do painel."})

    def log_message(self, *_):
        pass


if __name__ == "__main__":
    host, porta = ip_tailscale(), CONFIG["porta"]
    servidor = Servidor((host, porta), H)
    servidor.autoridade = f"{host}:{porta}"
    threading.Thread(target=amostrar_recursos, name="recursos", daemon=True).start()
    threading.Thread(target=coletar, name="coleta", daemon=True).start()
    print(f"Cockpit em http://{host}:{porta}", flush=True)
    servidor.serve_forever()
