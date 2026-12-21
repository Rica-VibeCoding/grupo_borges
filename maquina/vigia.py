#!/usr/bin/env python3
"""Uma ronda, no máximo uma intervenção por agente."""
import fcntl
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import agentes as ag
from vigia_fila import fila_presa
from vigia_login import login
import vigia_sessao as sessao
import vigia_telegram as tg

PASTAS = [Path.home() / base / "ze_claude/ze-shared/scripts" for base in ("repos", "Projetos", "")]
SCRIPTS = next((p for p in PASTAS if p.is_dir()), PASTAS[0])
CARIMBO = Path.home() / ".claude/channels/.desligados-de-proposito.json"
OUTRA_CONTA = {}  # sessão -> {usuario, cwd, unit}, vazio desde a saída do Fred


def gravar(destino, dados):
    destino.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=destino.parent, delete=False) as f:
        tmp = Path(f.name)
        try:
            json.dump(dados, f, ensure_ascii=False, indent=1)
            f.flush()
            tmp.replace(destino)
        finally:
            tmp.unlink(missing_ok=True)


def deliberado(a, viva):
    if not CARIMBO.exists():
        return False
    with CARIMBO.with_suffix(".lock").open("a") as trava:
        fcntl.flock(trava, fcntl.LOCK_EX)
        dados = ag.json_ler(CARIMBO)
        nomes = {a["id"], a["sessao"]}.intersection(dados)
        if viva and nomes:
            for nome in nomes:
                del dados[nome]
            gravar(CARIMBO, dados)
        return bool(nomes)


def como(dono, *args):
    return ag.rodar(["sudo", "-n", "-u", dono["usuario"], *args])


def tmux(a, *args):
    dono = OUTRA_CONTA.get(a["sessao"])
    if dono:
        return como(dono, "tmux", "-L", a["socket"], *args)
    return ag.tmux(a, *args)


def boot_da_vps(a, cgroup, args):
    # Na VPS a frota sobe pelo Ligar do cockpit (unit cockpit-ligar-<sessão>) ou pelo
    # subir-frota.sh (tmux -S .../borges-<sessão>); o do_cockpit só conhece o lançador local.
    if cgroup.endswith(f"/cockpit-ligar-{a['sessao']}.service"):
        return True
    socket = f"/tmp/tmux-{os.getuid()}/{a['socket']}"
    return args[:7] == ["tmux", "-S", socket, "new-session", "-d", "-s", a["sessao"]]


def origem(a):
    dono = OUTRA_CONTA.get(a["sessao"])
    if not dono:
        dentro = ag.do_cockpit(a)
        if dentro is False and ag.CONFIG.get("frota_vps", False):
            r = ag.tmux(a, "display-message", "-p", "-t", ag.alvo(a), "#{pid}")
            try:
                pid = int(r.stdout.strip())
                cgroup = (ag.PROC / str(pid) / "cgroup").read_text().strip().splitlines()[-1]
                args = [os.fsdecode(v) for v in (ag.PROC / str(pid) / "cmdline").read_bytes().split(b"\0")]
            except (OSError, ValueError, IndexError):
                return False
            return boot_da_vps(a, cgroup, args)
        return dentro
    r = tmux(a, "display-message", "-p", "-t", ag.alvo(a), "#{pid}")
    if r.returncode:
        return None if r.returncode == 1 and "sudo:" not in r.stderr else False
    grupo = como(dono, "cat", f"/proc/{int(r.stdout)}/cgroup")
    return grupo.stdout.strip().endswith("/" + dono["unit"])


def observar(a):
    if origem(a) is not True:
        raise ValueError("sessão substituída")
    dono = OUTRA_CONTA.get(a["sessao"])
    if dono:
        r = tmux(a, "list-panes", "-s", "-t", ag.alvo(a), "-F", "#{pane_id}\t#{pane_pid}")
        pane, pai = r.stdout.strip().split("\t")
        filhos = como(dono, "pgrep", "-P", str(int(pai))).stdout.split()
        for pid in [pai, *filhos]:
            registro = f"/home/{dono['usuario']}/.claude/sessions/{int(pid)}.json"
            r = como(dono, "cat", registro)
            if not r.returncode:
                dados = json.loads(r.stdout)
                break
        else:
            raise ValueError("Claude ausente")
    else:
        pane, pai = ag.pane_vigia(a, silencioso=True) or (None, None)
        if not pane:
            raise ValueError("pane ambíguo")
        pid, dados = ag.processo_claude(int(pai))
        if not pid:
            raise ValueError("Claude ausente")
    r = tmux(a, "capture-pane", "-p", "-e", "-t", pane)
    if r.returncode or not r.stdout:
        raise ValueError("pane indisponível")
    return (pane, pai, pid, dados.get("sessionId"), dados.get("status")), r.stdout


def diario(a, sid):
    dono = OUTRA_CONTA.get(a["sessao"])
    if dono:
        projeto = re.sub(r"[/_]", "-", dono["cwd"])
        pasta = f"/home/{dono['usuario']}/.claude/projects/{projeto}"
        r = como(dono, "find", pasta, "-maxdepth", "1", "-name", "*.jsonl", "-printf", "%T@\n")
        return None, max(map(float, r.stdout.split()), default=None)
    arquivo = ag.arquivo_sessao(sid)
    return arquivo, arquivo.stat().st_mtime if arquivo else None


def avisar(agente, texto):
    pasta = str(SCRIPTS / "resumo")
    if pasta not in sys.path:
        sys.path.insert(0, pasta)
    from resumo import registrar_evento
    if not registrar_evento(agente, "vigia", texto, nivel="urgente", tipo="falha"):
        raise RuntimeError("aviso recusado")
    return "aviso registrado"


def ressuscitar(a, modo, detalhe):
    script = SCRIPTS / "ressuscitar.sh"
    if not script.is_file():
        return "ressuscitador ausente"
    subprocess.Popen(["bash", str(script), a["sessao"], modo, detalhe],
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return "ressuscitador acionado"


def agir(a, sintoma, passo, executar, antes="", **extras):
    resultado = depois = ""
    try:
        resultado = executar()
        return resultado
    except Exception as exc:
        resultado = type(exc).__name__
        raise
    finally:
        if antes:
            try:
                depois = observar(a)[1]
            except Exception:
                depois = "pane indisponível"
        nome = f"{time.time_ns()}-{a['id']}.json"
        gravar(ag.ESTADO / "vigia" / nome, dict(
            agente=a["id"], sintoma=sintoma, passo=passo, resultado=resultado,
            tela_antes=antes[-4000:], tela_depois=depois[-4000:], **extras))


def reconfirmar(a, identidade, tela, sintoma):
    atual, nova = observar(a)
    if atual[:-1] != identidade[:-1]:
        return False
    if sintoma == "login":
        return login(ag.ANSI.sub("", nova))
    return nova == tela and (sintoma == "travada" or atual[-1] == identidade[-1] == "idle")


def enviar(a, identidade, tela, sintoma, comando, arquivo=None, presos=None):
    def tecla(*args):
        if tmux(a, "send-keys", "-t", identidade[0], *args).returncode:
            raise OSError("falha no tmux")

    if arquivo:
        info = arquivo.stat()
        if fila_presa(ag.linhas_reversas(arquivo), info.st_mtime, time.time()) != presos:
            return "mudou"
    if not reconfirmar(a, identidade, tela, sintoma):
        return "mudou"
    if arquivo and arquivo.stat().st_mtime_ns != info.st_mtime_ns:
        return "mudou"
    if comando == "Escape":
        tecla("Escape")
        if arquivo:
            time.sleep(8)
            return "destravou" if arquivo.stat().st_size != info.st_size else "continua presa"
        time.sleep(0.25)
        return "Escape enviado"
    if comando not in tg.COMANDOS or not editor(tela, ""):
        return "mudou"
    tecla("-l", comando)
    time.sleep(0.25)
    atual, nova = observar(a)
    if atual != identidade or not editor(nova, comando):
        return "envio interrompido"
    tecla("Enter")
    time.sleep(0.25)
    return "comando enviado"


def editor(tela, texto):
    limpa = ag.ANSI.sub("", tela)
    # Um menu sob um editor antigo também pode ter o cursor ❯.
    return (not re.search(r"(?m)^\s*❯", limpa.rsplit("────", 1)[-1])
            and not sessao.modal(limpa) and not sessao.SPINNER.search(limpa)
            and not login(limpa) and ag.prompt_texto(tela) == texto)


def cuidar(a, estado):
    agora = time.time()
    viva = origem(a)
    if viva is False:
        estado.clear()
        return
    carimbo = deliberado(a, viva)
    if viva is None:
        novo = sessao.ausente(estado, carimbo, agora)
        estado.clear()
        estado.update(novo)
        if novo and agora - novo["sumiu"] >= sessao.CICLO and origem(a) is None and not deliberado(a, False):
            agir(a, "sessao-ausente", "ressuscitar",
                 lambda: ressuscitar(a, "sessao-ausente", "ausente em dois ciclos do vigia"))
            estado.clear()
        return

    identidade, tela = observar(a)
    pane, pai, pid, sid, status = identidade
    chave = [pane, pai, pid, sid]
    if estado.get("sessao") != chave:
        estado.clear()
    estado.update(viva=True, sessao=chave)
    limpa = ag.ANSI.sub("", tela)
    ocioso = status == "idle"
    spinner = sessao.SPINNER.search(limpa)
    formulario = login(limpa)
    arquivo, mtime = diario(a, sid) if spinner or (ocioso and not formulario) else (None, None)
    parado = agora - mtime if mtime is not None else None
    anterior = estado.get("travada", {})
    travada = sessao.travada(anterior, limpa, parado, agora)
    estado["travada"] = travada
    presos = fila_presa(ag.linhas_reversas(arquivo), mtime, agora) if arquivo and ocioso and not spinner else []
    if not presos or estado.get("fila", {}).get("inicio") != presos[-1]["timestamp"]:
        estado.pop("fila", None)
    if not formulario:
        estado.pop("login", None)
    if not ocioso or spinner or formulario or presos:
        estado.pop("telegram", None)

    def alerta(incidente, sintoma, texto):
        if not incidente.get("avisado"):
            agir(a, sintoma, "avisar", lambda: avisar(a["id"], texto), tela, sessao=sid, presos=presos)
            incidente["avisado"] = True

    def tecla(incidente, sintoma, comando, fila=None):
        resultado = agir(a, sintoma, comando, lambda: enviar(a, identidade, tela, sintoma, comando, fila, presos),
                         tela, sessao=sid, status_cc=status, presos=presos)
        if resultado != "mudou":
            incidente["passos"] = incidente.get("passos", 0) + 1

    if formulario:
        incidente = estado.setdefault("login", {})
        if not incidente.get("passos"):
            tecla(incidente, "login", "Escape")
        else:
            alerta(incidente, "login", "Tela de login continua aberta após Escape.")
        return
    if spinner:
        n = travada["strikes"]
        modal = sessao.modal(limpa)
        if modal and n:
            alerta(travada, "modal", f"Sessão parada em diálogo que exige decisão. {modal}")
        elif n >= 6:
            alerta(travada, "travada", "Spinner sem progresso por seis ciclos.")
        elif n in (2, 3) and travada != anterior:
            tecla(travada, "travada", "Escape")
        elif n == 4 and travada != anterior and reconfirmar(a, identidade, tela, "travada"):
            detalhe = (f"spinner ativo, diário parado há {int(parado)}s" if parado and parado > 600
                       else "spinner sem progresso há 4 ciclos")
            agir(a, "travada", "ressuscitar", lambda: ressuscitar(a, "travada-sem-progresso", detalhe), tela)
        return
    if not ocioso:
        return
    if presos:
        incidente = estado.setdefault("fila", {"inicio": presos[-1]["timestamp"]})
        if editor(tela, ""):
            if incidente.get("passos"):
                alerta(incidente, "fila", "Fila continua presa após Escape.")
            else:
                tecla(incidente, "fila", "Escape", arquivo)
        elif sessao.modal(limpa) or not ag.prompt_texto(tela):
            alerta(incidente, "fila", "Fila presa com tela bloqueante. Confira o pane.")
        return
    if not a.get("state_dir") or a["sessao"] in OUTRA_CONTA:
        return
    token = ag.ler_env_arquivo(Path(a["state_dir"]) / ".env").get("TELEGRAM_BOT_TOKEN", "").strip("\"'")
    if not token:
        return
    incidente = tg.parado(estado.get("telegram", {}), token, tg.consultar(token), agora)
    estado["telegram"] = incidente
    if not incidente or agora - incidente["desde"] < 60:
        return
    pendentes = tg.consultar(token)
    if pendentes < incidente["pendentes"]:
        estado["telegram"] = tg.parado(incidente, token, pendentes, agora)
        return
    passo = incidente.get("passos", 0)
    if passo >= len(tg.COMANDOS):
        alerta(incidente, "telegram", f"Telegram com {pendentes} pendentes após reload e reconexão.")
    elif editor(tela, ""):
        tecla(incidente, "telegram", tg.COMANDOS[passo])


def patch_poller(a, estado):
    server = tg.server_ativo()
    try:
        fonte = server.read_text() if server else None
    except OSError:
        fonte = None
    motivos = tg.patch_perdido(fonte)
    if not motivos:
        estado.clear()
    elif not estado.get("avisado"):
        texto = f"Patch do poller perdido em {server}. " + ", ".join(motivos)
        agir(a, "patch", "avisar", lambda: avisar("frota", texto))
        estado["avisado"] = True


def ronda(a, verificar):
    try:
        with ag.trava(a):
            caminho = ag.ESTADO / (a["id"] + ".vigia.json")
            estado = ag.json_ler(caminho)
            try:
                verificar(a, estado)
            finally:
                gravar(caminho, estado)
    except Exception as exc:
        # Erros HTTP podem incluir o token.
        print(f"{a['id']}: {type(exc).__name__}", file=sys.stderr)


def main():
    for a in ag.AGENTES.values():
        ronda(a, cuidar)
    if any(a.get("state_dir") for a in ag.AGENTES.values()):
        ronda({"id": "_poller"}, patch_poller)


if __name__ == "__main__":
    main()
