"""Contrato de energia: todos os efeitos são registrados por um executor falso."""

from __future__ import annotations

import asyncio
import base64

import httpx
import pytest
from fastapi import FastAPI

from routers import energia as energia_router
from services import energia

HOSTS = {
    "arsenal": "ricardo@100.91.105.22",
    "pc": "RicardoBorges@100.118.54.91",
    "note": "ricardo@100.116.209.95",
}
SCRIPT_PC = "/home/clawd/repos/ze_claude/ze-shared/.claude/skills/ligar-maquinas/scripts/pc.sh"
PS_LINUX = """chrome /opt/google/chrome/chrome --user-data-dir=/home/ricardo/.config/ze-chrome
chrome /opt/google/chrome/chrome --user-data-dir=/home/ricardo/.config/ze-chrome
chrome /opt/google/chrome/chrome --user-data-dir=/home/ricardo/.config/ze-chrome-sobral
chrome /opt/google/chrome/chrome --type=renderer --user-data-dir=/home/ricardo/.config/ze-chrome
chrome /opt/google/chrome/chrome
chrome /opt/google/chrome/chrome --type=gpu-process
chrome_crashpad /opt/google/chrome/chrome_crashpad_handler
sh /bin/sh -c echo chrome
"""


def ssh(maquina, comando):
    # Expectativa independente dos montadores do serviço.
    return (
        "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
        "-o", "StrictHostKeyChecking=yes", HOSTS[maquina], comando,
    )


def pc(acao):
    return (
        "systemd-run", "--user", "--collect", "--property=Type=exec",
        "--property=RuntimeMaxSec=600s", SCRIPT_PC, acao,
    )


def powershell_pc(script):
    codigo = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return ssh("pc", f"powershell -NoProfile -NonInteractive -EncodedCommand {codigo}")


ROTA_QWEN = "/api/energia/pc/qwen"
LER_QWEN = powershell_pc(
    "$p=@(Get-Process -Name llama-server -ErrorAction SilentlyContinue).Count; "
    "$t=(Get-ScheduledTask -TaskName QwenServidor -ErrorAction SilentlyContinue).State; "
    "try { $s=(Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 -Uri http://127.0.0.1:8082/health).StatusCode } "
    "catch { $s=0 }; Write-Output ('{0} {1} {2}' -f $p,$t,$s)"
)
LIGAR_QWEN = powershell_pc("Start-ScheduledTask -TaskName QwenServidor")
DESLIGAR_QWEN = powershell_pc(
    "Stop-ScheduledTask -TaskName QwenServidor; "
    "Stop-Process -Name llama-server -Force -ErrorAction SilentlyContinue"
)


class ExecutorFalso:
    def __init__(self):
        self.chamadas = []
        self.ligadas = dict.fromkeys((host.split("@")[1] for host in HOSTS.values()), False)
        self.respostas = {}

    async def __call__(self, pedido):
        self.chamadas.append(pedido)
        await asyncio.sleep(0)
        resposta = self.respostas.get(pedido.argumentos)
        if isinstance(resposta, Exception):
            raise resposta
        if resposta is not None:
            return resposta
        if pedido.tipo == "tcp":
            return energia.Resultado(codigo=0 if self.ligadas[pedido.argumentos[0]] else 1)
        return energia.Resultado()

    def ligar(self, maquina):
        self.ligadas[HOSTS[maquina].split("@")[1]] = True

    @property
    def comandos(self):
        return [pedido for pedido in self.chamadas if pedido.tipo == "comando"]


@pytest.fixture
def bancada(monkeypatch):
    executor = ExecutorFalso()
    agora = [100.0]
    async def sem_painel(maquina):
        raise RuntimeError("painel fora")

    servico = energia.ServicoEnergia(executor=executor, relogio=lambda: agora[0], ler_abertos=sem_painel)
    monkeypatch.setattr(energia, "servico", servico)
    return executor, agora, servico


@pytest.fixture
async def cliente(bancada):
    app = FastAPI()
    app.include_router(energia_router.router, prefix="/api/energia")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://cockpit.test"
    ) as client:
        yield client


async def test_lista_contrato_hosts_timeout_e_cache(cliente, bancada):
    executor, agora, _ = bancada
    executor.ligar("pc")
    resposta = await cliente.get("/api/energia")
    assert resposta.status_code == 200
    assert resposta.json() == [
        {"id": "arsenal", "nome": "Arsenal", "ligado": False,
         "ligar": {"pode": False, "motivo": "falta a tomada"}, "em_andamento": None, "conferido": True},
        {"id": "pc", "nome": "PC", "ligado": True,
         "ligar": {"pode": True, "motivo": None}, "em_andamento": None, "conferido": True},
        {"id": "note", "nome": "Note", "ligado": False,
         "ligar": {"pode": False, "motivo": "liga só na mão"}, "em_andamento": None, "conferido": True},
    ]
    assert executor.chamadas == [
        energia.Execucao("tcp", ("100.91.105.22", "22"), 3.0),
        energia.Execucao("tcp", ("100.118.54.91", "22"), 3.0),
        energia.Execucao("tcp", ("100.116.209.95", "22"), 3.0),
    ]
    agora[0] += 14.9
    assert (await cliente.get("/api/energia")).json() == resposta.json()
    assert len(executor.chamadas) == 3
    agora[0] = 115.0
    await cliente.get("/api/energia")
    assert len(executor.chamadas) == 6


async def test_leituras_simultaneas_compartilham_cache(cliente, bancada):
    respostas = await asyncio.gather(*(cliente.get("/api/energia") for _ in range(8)))
    assert all(resposta.status_code == 200 for resposta in respostas)
    assert len(bancada[0].chamadas) == 3


@pytest.mark.parametrize("maquina", ["vps", "outra", "PC", "arsenal;poweroff", "100.91.105.22"])
@pytest.mark.parametrize("rota", ["impacto", "ligar", "desligar"])
async def test_allowlist_antes_de_qualquer_efeito(cliente, bancada, maquina, rota):
    caminho = f"/api/energia/{maquina}/{rota}"
    resposta = (
        await cliente.get(caminho) if rota == "impacto"
        else await cliente.post(caminho, json={"confirmo": True})
    )
    assert resposta.status_code == 404
    assert resposta.json() == {"detail": "máquina desconhecida"}
    assert bancada[0].chamadas == []


@pytest.mark.parametrize("corpo", [None, {}, {"confirmo": False}, {"confirmo": 1},
                                   {"confirmo": "true"}, {"confirmo": None},
                                   {"confirmo": True, "host": "injetado"}])
async def test_desligar_exige_true_literal(cliente, bancada, corpo):
    resposta = await cliente.post("/api/energia/arsenal/desligar", json=corpo)
    assert resposta.status_code == 422
    assert bancada[0].chamadas == []


@pytest.mark.parametrize("maquina", HOSTS)
async def test_ligar_ja_ligada_nao_chama_executor(cliente, bancada, maquina):
    executor, _, _ = bancada
    executor.ligar(maquina)
    await cliente.get("/api/energia")
    executor.chamadas.clear()
    resposta = await cliente.post(f"/api/energia/{maquina}/ligar")
    assert resposta.status_code == 200
    assert resposta.json() == {"mensagem": "já está ligada", "em_andamento": None}
    assert executor.chamadas == []


async def test_ligar_ja_ligada_sem_cache_so_verifica_tcp(cliente, bancada):
    executor, _, _ = bancada
    executor.ligar("pc")
    assert (await cliente.post("/api/energia/pc/ligar")).status_code == 200
    assert executor.chamadas == [energia.Execucao("tcp", ("100.118.54.91", "22"), 3.0)]


@pytest.mark.parametrize("maquina,motivo", [("arsenal", "falta a tomada"), ("note", "liga só na mão")])
async def test_ligar_sem_caminho(cliente, bancada, maquina, motivo):
    resposta = await cliente.post(f"/api/energia/{maquina}/ligar")
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": motivo}
    assert bancada[0].comandos == []


@pytest.mark.parametrize("maquina", HOSTS)
async def test_desligar_desligada(cliente, bancada, maquina):
    resposta = await cliente.post(f"/api/energia/{maquina}/desligar", json={"confirmo": True})
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": "já está desligada"}
    assert bancada[0].comandos == []


@pytest.mark.parametrize("maquina", ["arsenal", "note"])
async def test_desligar_linux_comando_exato_e_estado(cliente, bancada, maquina):
    executor, _, _ = bancada
    executor.ligar(maquina)
    resposta = await cliente.post(f"/api/energia/{maquina}/desligar", json={"confirmo": True})
    assert resposta.status_code == 202
    assert resposta.json() == {"mensagem": "pedido de desligar enviado", "em_andamento": "desligando"}
    assert executor.comandos == [
        energia.Execucao("comando", ssh(maquina, "sudo -n systemctl poweroff"), 10.0)
    ]
    estados = (await cliente.get("/api/energia")).json()
    assert next(e for e in estados if e["id"] == maquina)["em_andamento"] == "desligando"


@pytest.mark.parametrize("acao", ["ligar", "desligar"])
async def test_pc_systemd_comando_exato_sem_bloquear_por_tres_minutos(cliente, bancada, acao):
    executor, agora, _ = bancada
    if acao == "desligar":
        executor.ligar("pc")
    resposta = await cliente.post(f"/api/energia/pc/{acao}", json={"confirmo": True})
    assert resposta.status_code == 202
    andamento = "ligando" if acao == "ligar" else "desligando"
    assert resposta.json()["em_andamento"] == andamento
    assert executor.comandos == [energia.Execucao("comando", pc(acao), 10.0)]
    estados = (await cliente.get("/api/energia")).json()
    assert next(e for e in estados if e["id"] == "pc")["em_andamento"] == andamento
    executor.ligadas["100.118.54.91"] = acao == "ligar"
    agora[0] += 15
    # A primeira leitura vencida devolve o valor velho e revalida; a seguinte já vê.
    await cliente.get("/api/energia")
    await asyncio.gather(*bancada[2]._sondas.values())
    estados = (await cliente.get("/api/energia")).json()
    assert next(e for e in estados if e["id"] == "pc")["em_andamento"] is None


async def test_acao_simultanea_nao_duplica_comando_e_andamento_expira(cliente, bancada):
    executor, agora, _ = bancada
    respostas = await asyncio.gather(*(cliente.post("/api/energia/pc/ligar") for _ in range(8)))
    assert all(resposta.status_code == 202 for resposta in respostas)
    assert len(executor.comandos) == 1
    agora[0] += 600
    estados = (await cliente.get("/api/energia")).json()
    assert next(e for e in estados if e["id"] == "pc")["em_andamento"] is None


async def test_impacto_arsenal_conta_perfis_e_pessoal_e_sessoes(cliente, bancada):
    executor = bancada[0]
    executor.respostas.update({
        ssh("arsenal", energia.TMUX): energia.Resultado(
            stdout="cockpit-tmux-tara-c8aedcfc.scope loaded active running x\n"
                   "cockpit-tmux-fluyt-pos-93fd0872.scope loaded active running x\n"
                   "cockpit-tmux-tara-0475e3f0.scope loaded active running x\n"
                   "--\ntara\tTara\n"
        ),
        ssh("arsenal", "ps -eo comm=,args="): energia.Resultado(stdout=PS_LINUX),
        ssh("arsenal", energia.SESSOES_GRAFICAS): energia.Resultado(stdout="tty\nwayland\n"),
    })
    resposta = await cliente.get("/api/energia/arsenal/impacto")
    assert resposta.status_code == 200
    assert resposta.json() == {
        "agentes": ["Fluyt Pos", "Tara"], "chromes": 3, "em_uso": True,
        "aviso": "O Rica pode estar usando esta máquina agora.",
    }
    assert executor.chamadas == [
        energia.Execucao("comando", ssh("arsenal", comando), 10.0)
        for comando in (
            energia.TMUX, "ps -eo comm=,args=",
            '''sessions=$(loginctl list-sessions --no-legend --no-pager) || exit 1
while read -r session rest; do
    if [ -n "$session" ]; then
        loginctl show-session "$session" -p Type --value || exit 1
    fi
done <<EOF
$sessions
EOF''',
        )
    ]


async def test_arsenal_sem_agentes_mantem_aviso(cliente, bancada):
    bancada[0].respostas[ssh("arsenal", energia.TMUX)] = energia.Resultado(stdout="")
    resposta = await cliente.get("/api/energia/arsenal/impacto")
    assert resposta.status_code == 200
    assert resposta.json() == {
        "agentes": [], "chromes": 0, "em_uso": False,
        "aviso": "O Rica pode estar usando esta máquina agora.",
    }


@pytest.mark.parametrize("tipo", ["x11", "wayland", "tty", ""])
async def test_note_impacto_sem_agentes(cliente, bancada, tipo):
    executor = bancada[0]
    executor.respostas[ssh("note", "ps -eo comm=,args=")] = energia.Resultado(stdout=PS_LINUX)
    executor.respostas[ssh("note", energia.SESSOES_GRAFICAS)] = energia.Resultado(stdout=tipo)
    resposta = await cliente.get("/api/energia/note/impacto")
    assert resposta.status_code == 200
    assert resposta.json() == {
        "agentes": [], "chromes": 3, "em_uso": tipo in {"x11", "wayland"}, "aviso": None,
    }
    assert all(p.argumentos[-1] != energia.TMUX for p in executor.comandos)


@pytest.mark.parametrize("logado", [True, False])
async def test_pc_impacto_query_user_chrome_e_comandos_exatos(cliente, bancada, logado):
    executor = bancada[0]
    executor.respostas[ssh("pc", "query user")] = (
        energia.Resultado(stdout=" USERNAME SESSIONNAME ID STATE IDLE TIME LOGON TIME\n"
                               ">Ricardo console 1 Active none 11/05/2026 09:00\n")
        if logado else energia.Resultado(codigo=1, stderr="No User exists for *")
    )
    chrome = energia.CHROMES_WINDOWS
    executor.respostas[ssh("pc", chrome)] = energia.Resultado(stdout="2\r\n")
    resposta = await cliente.get("/api/energia/pc/impacto")
    assert resposta.status_code == 200
    assert resposta.json() == {
        "agentes": [], "chromes": 2, "em_uso": logado,
        "aviso": "O Rica pode estar usando esta máquina agora." if logado else None,
    }
    assert executor.chamadas == [
        energia.Execucao("comando", ssh("pc", comando), 10.0) for comando in ("query user", chrome)
    ]


@pytest.mark.parametrize("falha,motivo", [
    (TimeoutError(), "a máquina não respondeu a tempo"),
    (FileNotFoundError(), "não foi possível executar o comando de energia"),
    (energia.Resultado(255, stderr="Permission denied (publickey)."),
     "o acesso por SSH foi recusado; confira a chave e a permissão"),
    (energia.Resultado(255, stderr="Connection refused"),
     "não foi possível conectar à máquina por SSH"),
    (energia.Resultado(255, stderr="Connection timed out"), "a máquina não respondeu a tempo"),
    (energia.Resultado(255, stderr="Host key verification failed."),
     "a identidade SSH da máquina precisa ser conferida"),
    (energia.Resultado(1, stderr="sudo: a password is required"),
     "falta permissão para desligar esta máquina sem senha"),
    (energia.Resultado(255, stderr="erro técnico privado"),
     "não foi possível consultar ou comandar a máquina por SSH"),
])
@pytest.mark.parametrize("rota", ["impacto", "desligar"])
async def test_erro_ssh_vira_motivo_legivel(cliente, bancada, falha, motivo, rota):
    executor, _, servico = bancada
    executor.ligar("arsenal")
    comando = energia.TMUX if rota == "impacto" else "sudo -n systemctl poweroff"
    executor.respostas[ssh("arsenal", comando)] = falha
    resposta = (
        await cliente.get("/api/energia/arsenal/impacto") if rota == "impacto"
        else await cliente.post("/api/energia/arsenal/desligar", json={"confirmo": True})
    )
    assert resposta.status_code == 502
    assert resposta.json() == {"mensagem": motivo}
    assert servico._andamento == {}


async def test_systemd_falhou_nao_marca_ligando(cliente, bancada):
    executor, _, servico = bancada
    executor.respostas[pc("ligar")] = energia.Resultado(1, stderr="Failed to connect to bus")
    resposta = await cliente.post("/api/energia/pc/ligar")
    assert resposta.status_code == 502
    assert resposta.json() == {"mensagem": "não foi possível iniciar o controle da tomada do PC"}
    assert servico._andamento == {}


@pytest.mark.parametrize("falha", [TimeoutError(), ConnectionRefusedError()])
async def test_tcp_falha_e_desligado(cliente, bancada, falha):
    bancada[0].respostas[("100.91.105.22", "22")] = falha
    resposta = await cliente.get("/api/energia")
    assert resposta.status_code == 200
    assert resposta.json()[0]["ligado"] is False


async def test_host_do_cliente_nao_entra_no_comando(cliente, bancada):
    bancada[0].ligar("note")
    resposta = await cliente.post(
        "/api/energia/note/desligar?host=atacante", json={"confirmo": True}
    )
    assert resposta.status_code == 202
    assert bancada[0].comandos == [
        energia.Execucao("comando", ssh("note", "sudo -n systemctl poweroff"), 10.0)
    ]


async def test_servico_tambem_recusa_ids_fora_da_allowlist(bancada):
    executor, _, servico = bancada
    for maquina in ("vps", "desconhecida"):
        for operacao in (servico.impacto(maquina), servico.acionar(maquina, "ligar")):
            with pytest.raises(energia.FalhaEnergia) as falha:
                await operacao
            assert falha.value.status == 404
    assert executor.chamadas == []


async def test_router_registrado_na_api_real(bancada):
    from main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://cockpit.test",
        headers={"Tailscale-User-Login": "rica@teste"},
    ) as client:
        assert (await client.get("/api/energia")).status_code == 200
        assert (await client.get(ROTA_QWEN)).status_code == 200
        assert (await client.post(f"{ROTA_QWEN}/ligar")).status_code == 409
        assert (await client.post(f"{ROTA_QWEN}/desligar", json={"confirmo": True})).status_code == 409


async def test_pc_query_user_com_codigo_1_e_usuario_logado(cliente, bancada):
    executor = bancada[0]
    executor.respostas[ssh("pc", "query user")] = energia.Resultado(
        codigo=1,
        stdout=" USERNAME              SESSIONNAME        ID  STATE   IDLE TIME  LOGON TIME\n"
               " ricardoborges         console             1  Ativo       nenhum   05/11/2026 13:29\n",
    )
    executor.respostas[ssh("pc", energia.CHROMES_WINDOWS)] = energia.Resultado(
        stdout="4\r\n"
    )
    resposta = await cliente.get("/api/energia/pc/impacto")
    assert resposta.status_code == 200
    assert resposta.json()["em_uso"] is True
    assert resposta.json()["aviso"] == "O Rica pode estar usando esta máquina agora."


async def test_arsenal_conta_chromes_pela_lista_do_painel(cliente, bancada):
    from types import SimpleNamespace as N

    executor, _, servico = bancada

    async def lista(maquina):
        return N(itens=[
            N(grupo="seus", rotulo="Chrome pessoal"), N(grupo="agente", rotulo="Chrome do Fluyt Com"),
            N(grupo="agente", rotulo="Chrome do Teste"), N(grupo="seus", rotulo="VS Code"),
            N(grupo="protegido", rotulo="Agente Estúdio"),
        ])

    servico._ler_abertos = lista
    executor.respostas[ssh("arsenal", energia.TMUX)] = energia.Resultado(stdout="")
    executor.respostas[ssh("arsenal", energia.SESSOES_GRAFICAS)] = energia.Resultado(stdout="tty")
    resposta = await cliente.get("/api/energia/arsenal/impacto")
    assert resposta.json()["chromes"] == 3
    assert all(c.argumentos[-1] != energia.CHROMES_LINUX for c in executor.chamadas)


@pytest.mark.skipif(
    not energia.os.path.isdir("/home/clawd/repos/ze_claude"), reason="só na VPS, onde mora o script"
)
def test_script_da_tomada_do_pc_existe_na_vps():
    # O pc.sh saiu do pavan para a skill ligar-maquinas em 04/12 e o Desligar PC
    # do Abertos ficou apontando para o caminho velho (Rica, 06/12).
    assert energia.os.path.isfile(energia.PC_SCRIPT), energia.PC_SCRIPT


async def test_qwen_com_pc_desligado_nao_usa_ssh(cliente, bancada):
    resposta = await cliente.get(ROTA_QWEN)
    assert resposta.status_code == 200
    assert resposta.json() == {"estado": "pc_desligado", "em_andamento": None, "conferido": True}
    resposta = await cliente.post(f"{ROTA_QWEN}/ligar")
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": "o PC está desligado; ligue o PC antes do Qwen"}
    assert bancada[0].comandos == []


@pytest.mark.parametrize("saida,estado", [
    ("1 Running 200", "ligado"), ("0  200", "ligado"),
    ("1 Running 0", "ligando"), ("1 Ready 503", "ligando"), ("0 Running 0", "ligando"),
    ("0 Ready 0", "desligado"), ("0  0", "desligado"),
])
async def test_qwen_interpreta_estado(cliente, bancada, saida, estado):
    executor, _, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout=f"{saida}\r\n")
    resposta = await cliente.get(ROTA_QWEN)
    assert resposta.status_code == 200
    assert resposta.json() == {"estado": estado, "em_andamento": None, "conferido": True}
    assert executor.comandos == [energia.Execucao("comando", LER_QWEN, 10.0)]


async def test_qwen_cache_de_15_segundos(cliente, bancada):
    executor, agora, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="1 Running 0")
    assert (await cliente.get(ROTA_QWEN)).json()["estado"] == "ligando"
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="1 Running 200")
    agora[0] += 14.9
    assert (await cliente.get(ROTA_QWEN)).json()["estado"] == "ligando"
    assert len(executor.comandos) == 1
    agora[0] = 115.0
    assert (await cliente.get(ROTA_QWEN)).json()["estado"] == "ligado"
    assert len(executor.comandos) == 2


async def test_qwen_ligar_comando_exato_e_andamento(cliente, bancada):
    executor, agora, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="0 Ready 0")
    resposta = await cliente.post(f"{ROTA_QWEN}/ligar")
    assert resposta.status_code == 202
    assert resposta.json() == {"mensagem": "pedido de ligar o Qwen enviado", "em_andamento": "ligando"}
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": "ligando", "em_andamento": "ligando", "conferido": True}
    assert executor.comandos == [
        energia.Execucao("comando", comando, 10.0) for comando in (LER_QWEN, LIGAR_QWEN, LER_QWEN)
    ]
    resposta = await cliente.post(f"{ROTA_QWEN}/desligar", json={"confirmo": True})
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": "aguarde o Qwen terminar de ligar"}
    assert len(executor.comandos) == 3
    agora[0] += 15
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="1 Running 200")
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": "ligado", "em_andamento": None, "conferido": True}


@pytest.mark.parametrize("saida,status,mensagem,andamento", [
    ("1 Running 200", 200, "o Qwen já está ligado", None),
    ("1 Running 0", 202, "o Qwen está ligando", "ligando"),
])
async def test_qwen_ligar_ja_ligado_ou_subindo(cliente, bancada, saida, status, mensagem, andamento):
    executor, _, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout=saida)
    await cliente.get(ROTA_QWEN)
    executor.chamadas.clear()
    resposta = await cliente.post(f"{ROTA_QWEN}/ligar")
    assert resposta.status_code == status
    assert resposta.json() == {"mensagem": mensagem, "em_andamento": andamento}
    assert (await cliente.get(ROTA_QWEN)).json()["em_andamento"] == andamento
    assert executor.chamadas == []


@pytest.mark.parametrize("corpo", [None, {}, {"confirmo": False}, {"confirmo": 1}, {"confirmo": "true"}])
async def test_qwen_desligar_exige_true_literal(cliente, bancada, corpo):
    resposta = await cliente.post(f"{ROTA_QWEN}/desligar", json=corpo)
    assert resposta.status_code == 422
    assert bancada[0].chamadas == []


async def test_qwen_desligar_comando_exato_e_andamento(cliente, bancada):
    executor, agora, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="1 Running 200")
    resposta = await cliente.post(f"{ROTA_QWEN}/desligar", json={"confirmo": True})
    assert resposta.status_code == 202
    assert resposta.json() == {"mensagem": "pedido de desligar o Qwen enviado", "em_andamento": "desligando"}
    assert executor.comandos == [
        energia.Execucao("comando", comando, 10.0) for comando in (LER_QWEN, DESLIGAR_QWEN)
    ]
    codigo = executor.comandos[-1].argumentos[-1].split()[-1]
    script = base64.b64decode(codigo).decode("utf-16-le")
    assert "Stop-ScheduledTask -TaskName QwenServidor" in script
    assert "Stop-Process -Name llama-server" in script
    assert all(termo not in script.lower() for termo in ("pkill", "taskkill", "-id"))

    executor.respostas[LER_QWEN] = energia.Resultado(stdout="1 Running 0")
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": "ligando", "em_andamento": "desligando", "conferido": True}
    resposta = await cliente.post(f"{ROTA_QWEN}/ligar")
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": "aguarde o Qwen terminar de desligar"}
    assert len(executor.comandos) == 3
    agora[0] += 15
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="0 Ready 0")
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": "desligado", "em_andamento": None, "conferido": True}


async def test_qwen_desligar_ja_desligado(cliente, bancada):
    executor, _, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="0 Ready 0")
    resposta = await cliente.post(f"{ROTA_QWEN}/desligar", json={"confirmo": True})
    assert resposta.status_code == 409
    assert resposta.json() == {"mensagem": "o Qwen já está desligado"}
    assert [pedido.argumentos for pedido in executor.comandos] == [LER_QWEN]


@pytest.mark.parametrize("acao,comando,saida,estado,andamento", [
    ("ligar", LIGAR_QWEN, "0 Ready 0", "desligado", "ligando"),
    ("desligar", DESLIGAR_QWEN, "1 Running 200", "ligado", "desligando"),
])
async def test_qwen_acoes_simultaneas_e_expiracao(cliente, bancada, acao, comando, saida, estado, andamento):
    executor, agora, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout=saida)
    respostas = await asyncio.gather(*(
        cliente.post(f"{ROTA_QWEN}/{acao}", json={"confirmo": True}) for _ in range(8)
    ))
    assert all(resposta.status_code == 202 for resposta in respostas)
    assert all(resposta.json()["em_andamento"] == andamento for resposta in respostas)
    assert [pedido.argumentos for pedido in executor.comandos] == [LER_QWEN, comando, LER_QWEN]
    agora[0] += 600
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": estado, "em_andamento": None, "conferido": True}


async def test_qwen_limpa_cache_e_andamento_quando_pc_desliga(cliente, bancada):
    executor, agora, servico = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="0 Ready 0")
    await cliente.get("/api/energia")
    agora[0] += 10
    assert (await cliente.post(f"{ROTA_QWEN}/ligar")).status_code == 202
    assert (await cliente.get(ROTA_QWEN)).json()["em_andamento"] == "ligando"
    agora[0] += 5
    executor.ligadas["100.118.54.91"] = False
    executor.chamadas.clear()
    assert (await cliente.get(ROTA_QWEN)).json() == {"estado": "pc_desligado", "em_andamento": None, "conferido": True}
    assert executor.comandos == []
    assert servico._cache_qwen is None
    assert servico._andamento == {}


@pytest.mark.parametrize("falha,motivo", [
    (energia.Resultado(codigo=255, stderr="Permission denied"),
     "o acesso por SSH foi recusado; confira a chave e a permissão"),
    (energia.Resultado(stdout="ilegível"), "não foi possível ler o estado do Qwen"),
])
async def test_qwen_falha_na_leitura_vira_502(cliente, bancada, falha, motivo):
    executor, _, _ = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = falha
    resposta = await cliente.get(ROTA_QWEN)
    assert resposta.status_code == 502
    assert resposta.json() == {"mensagem": motivo}


async def test_qwen_falha_na_acao_nao_marca_andamento(cliente, bancada):
    executor, _, servico = bancada
    executor.ligar("pc")
    executor.respostas[LER_QWEN] = energia.Resultado(stdout="0 Ready 0")
    executor.respostas[LIGAR_QWEN] = energia.Resultado(codigo=255, stderr="Permission denied")
    resposta = await cliente.post(f"{ROTA_QWEN}/ligar")
    assert resposta.status_code == 502
    assert resposta.json() == {"mensagem": "o acesso por SSH foi recusado; confira a chave e a permissão"}
    assert servico._andamento == {}


async def test_leitura_devolve_o_ultimo_valor_e_revalida_uma_vez_por_maquina(cliente, bancada):
    executor, agora, servico = bancada
    executor.ligar("pc")
    await cliente.get("/api/energia")
    agora[0] += 60  # o limite do valor vencido
    solta = asyncio.Event()
    sondas = []

    async def lento(pedido):
        sondas.append(pedido.argumentos[0])
        await solta.wait()
        return energia.Resultado(codigo=1)

    servico._executor = lento
    async with asyncio.timeout(0.3):
        primeira = (await cliente.get("/api/energia")).json()
        segunda = (await cliente.get("/api/energia")).json()
    assert [m["ligado"] for m in primeira] == [False, True, False]
    assert segunda == primeira
    assert len(sondas) == 3
    solta.set()
    await asyncio.gather(*servico._sondas.values())
    assert [m["ligado"] for m in (await cliente.get("/api/energia")).json()] == [False] * 3


async def test_leitura_sem_valor_conhecido_diz_que_nao_sabe(cliente, bancada, monkeypatch):
    executor, _, servico = bancada
    monkeypatch.setattr(energia, "ESPERA_SEM_VALOR", 0.01)
    solta = asyncio.Event()

    async def lento(pedido):
        await solta.wait()
        return energia.Resultado()

    servico._executor = lento
    servico._andamento["pc"] = (10_000, "desligando")
    async with asyncio.timeout(0.3):
        estados, *_ = [r.json() for r in await asyncio.gather(
            *(cliente.get("/api/energia") for _ in range(50))
        )]
        qwen = (await cliente.get(ROTA_QWEN)).json()
    assert [m["conferido"] for m in estados] == [False] * 3
    # Sem resposta ainda não é prova de que desligou.
    assert estados[1]["em_andamento"] == "desligando"
    assert qwen["conferido"] is False
    solta.set()
    await asyncio.gather(*servico._sondas.values())
    assert all(m["conferido"] for m in (await cliente.get("/api/energia")).json())


async def test_valor_com_mais_de_60_s_nao_e_servido(cliente, bancada, monkeypatch):
    executor, agora, servico = bancada
    monkeypatch.setattr(energia, "ESPERA_SEM_VALOR", 0.01)
    executor.ligar("pc")
    await cliente.get("/api/energia")
    agora[0] += 61
    executor.ligadas["100.118.54.91"] = False
    # Sonda que responde a tempo: vale o estado de agora, não o de antes.
    estados = (await cliente.get("/api/energia")).json()
    assert (estados[1]["ligado"], estados[1]["conferido"]) == (False, True)

    agora[0] += 61
    solta = asyncio.Event()

    async def lento(pedido):
        await solta.wait()
        return energia.Resultado()

    servico._executor = lento
    estados = (await cliente.get("/api/energia")).json()
    assert [m["conferido"] for m in estados] == [False] * 3
    assert (await cliente.get(ROTA_QWEN)).json()["conferido"] is False
    assert executor.comandos == []
    solta.set()
    await asyncio.gather(*servico._sondas.values())


async def test_acionar_confere_de_verdade_e_ignora_o_valor_velho(cliente, bancada):
    executor, agora, _ = bancada
    executor.ligar("pc")
    await cliente.get("/api/energia")
    agora[0] += 60
    executor.ligadas["100.118.54.91"] = False
    resposta = await cliente.post("/api/energia/pc/desligar", json={"confirmo": True})
    assert resposta.status_code == 409
    assert executor.comandos == []
