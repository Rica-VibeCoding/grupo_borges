"""A cota do DeepSeek (OpenCode Go) e do Codex chega pronta da operadora: só muda o vocabulário."""
from routers.cotas import janelas_do_codex, janelas_do_go

GO_VIVO = {"usage": {
    "rolling": {"status": "ok", "percent": 0, "resetsAt": "2026-12-06T23:25:39.000Z"},
    "weekly": {"status": "ok", "percent": 15, "resetsAt": "2026-12-07T00:00:00.000Z"},
    "monthly": {"status": "ok", "percent": 18, "resetsAt": "2026-12-19T03:01:57.000Z"},
}}

CODEX_VIVO = {"ordinaryUsageAllowed": True, "rateLimits": {
    "limitId": "codex", "primary": {"usedPercent": 12, "windowDurationMins": 10080, "resetsAt": 1797133297},
    "secondary": None, "planType": "prolite",
}}


def test_go_vira_tres_janelas_com_a_semana_primeiro():
    janelas = janelas_do_go(GO_VIVO)
    assert [j["rotulo"] for j in janelas] == ["7d", "5h", "Mês"]
    assert janelas[0]["cota"] == 0.15
    assert janelas[0]["reset"] == 1796601600.0


def test_go_sem_usage_nao_inventa_janela():
    assert janelas_do_go({"type": "error"}) == []


def test_codex_le_a_semana_e_o_plano():
    janelas, plano = janelas_do_codex(CODEX_VIVO)
    assert janelas == [{"rotulo": "7d", "cota": 0.12, "reset": 1797133297}]
    assert plano == "prolite"


def test_codex_poe_a_semana_antes_das_5h():
    resultado = {"rateLimits": {
        "primary": {"usedPercent": 40, "windowDurationMins": 300, "resetsAt": 1},
        "secondary": {"usedPercent": 20, "windowDurationMins": 10080, "resetsAt": 2},
    }}
    janelas, _ = janelas_do_codex(resultado)
    assert [j["rotulo"] for j in janelas] == ["7d", "5h"]


def test_leitura_vazia_nao_fica_no_cache(monkeypatch):
    from routers import cotas
    monkeypatch.setattr(cotas, "_cache", None)
    monkeypatch.setattr(cotas, "get_settings", lambda: type("S", (), {"cotas_origem": "http://vps"})())
    respostas = iter([[], [{"id": "codex"}]])
    monkeypatch.setattr(cotas, "_ler_da_origem", lambda origem: next(respostas))
    assert cotas._ler_provedores() == []
    assert cotas._ler_provedores() == [{"id": "codex"}]
