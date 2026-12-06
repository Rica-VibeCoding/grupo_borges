"""A matriz do cockpit acompanha o seletor do Codex e a saída do proxy."""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services import motor_catalog, proxy_catalog

SAIDA = """codex: claude-opus-5-5, gpt-5.6-luna, gpt-5.6-sol, gpt-5.6-terra, gpt-6-astra, gpt-6-astra-fast, gpt-6-luna, gpt-6.1-terra, gpt-6.2-sol, opus
kimi: k3, gpt-6.2-astra
"""


def entrada(slug, *esforcos, visibilidade="list"):
    return {
        "slug": slug, "visibility": visibilidade, "display_name": slug.upper(),
        "supported_reasoning_levels": [{"effort": effort} for effort in esforcos],
    }


def test_cruza_o_cache_visivel_com_o_rail_sem_corte_por_geracao(tmp_path, monkeypatch):
    cache = tmp_path / "models_cache.json"
    cache.write_text(json.dumps({"models": [
        entrada("gpt-6.2-sol", "low", "max", "ultra"),
        entrada("gpt-6.1-terra", "max", "ultra"),
        entrada("gpt-6-astra", "high", "max", "ultra"),
        entrada("gpt-6-luna", "low", "max"),
        entrada("gpt-5.6-luna", "max"),
        entrada("gpt-5.6-sol", "max", visibilidade="hide"),
        entrada("gpt-5.6-terra", "max", visibilidade="hide"),
        entrada("gpt-6.2-astra", "max"),
        entrada("opus", "max"),
    ]}))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setattr(proxy_catalog, "_ler_do_binario", lambda: proxy_catalog._ids_do_rail(SAIDA))

    sol, terra, astra, luna, luna_anterior = proxy_catalog.catalogo(forcar=True)

    assert sol.modelo == "gpt-6.2-sol[1m]"
    assert sol.nome == "GPT-6.2-SOL"
    assert sol.recomendado
    assert sol.esforcos == ("low", "max", "ultra")
    assert sol.esforcos_aplicaveis == ("low", "max")
    assert not terra.recomendado
    assert astra.modelo == "gpt-6-astra[1m]"
    assert "ultra" not in luna.esforcos
    assert luna_anterior.modelo == "gpt-5.6-luna[1m]"

    cache.write_text(json.dumps({"models": [entrada("gpt-6-astra", "max")]}))
    assert proxy_catalog.listar_modelos() == ("gpt-6-astra[1m]",)


def test_se_as_fontes_falham_o_catalogo_nao_inventa_modelos(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    assert proxy_catalog.catalogo(forcar=True) == ()
    (tmp_path / "models_cache.json").write_text("{")
    monkeypatch.setattr(proxy_catalog, "_ler_do_binario", lambda: {"gpt-6-astra"})
    assert proxy_catalog.catalogo(forcar=True) == ()
    assert proxy_catalog._ids_do_rail("kimi: k3\n") == set()


def test_catalogos_fixos():
    assert [(m.modelo, m.modelo_resolvido) for m in motor_catalog.catalogo("anthropic")] == [
        ("fable", "claude-fable-5-2"),
        ("opus", "claude-opus-5-5"),
        ("sonnet", "claude-sonnet-5-5"),
        ("haiku", "claude-haiku-5-5"),
    ]
    [opencode] = motor_catalog.catalogo("opencode")
    assert opencode.modelo == "deepseek-v4.1-flash[1m]"
    assert opencode.esforcos == ("low", "high", "max")


def test_e_do_rail_separa_id_vivo_do_residuo_do_cli():
    assert proxy_catalog.e_do_rail("gpt-6-astra[1m]")
    assert not proxy_catalog.e_do_rail("codex-gpt-5-6-sol")
    assert not proxy_catalog.e_do_rail(None)
