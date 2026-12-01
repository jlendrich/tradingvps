"""Iter137 extra — diagnostic default hours, bot isolation (first line / slug / db), bounds on all 3 endpoints."""
import pytest

PATHS = [("/api/diagnostic", "bybit", "Bybit"), ("/api/fx/diagnostic", "hotforex", "HotForex"), ("/api/pepper/diagnostic", "pepperstone", "Pepperstone")]


@pytest.mark.parametrize("path,slug,name", PATHS)
def test_default_48_and_isolation(app_client, path, slug, name):
    r = app_client.get(path)
    assert r.status_code == 200, r.text
    assert f"diagnostico-{slug}-48h-" in r.headers["content-disposition"]
    lines = r.text.splitlines()
    assert lines[0].startswith("# DIAGNÓSTICO") and name in lines[0]
    assert f"- slug: {slug}" in r.text and "- ventana_horas: 48" in r.text
    others = [n for _, _, n in PATHS if n != name]
    for o in others:
        assert o not in lines[0]


@pytest.mark.parametrize("path", [p for p, _, _ in PATHS])
@pytest.mark.parametrize("hours,code", [(5, 422), (337, 422), (6, 200), ("abc", 422)])
def test_bounds(app_client, path, hours, code):
    assert app_client.get(path, params={"hours": hours}).status_code == code


@pytest.mark.parametrize("path", [p for p, _, _ in PATHS])
def test_no_auth(app_client, path):
    h = app_client.headers.pop("Authorization")
    try:
        assert app_client.get(path).status_code == 401
    finally:
        app_client.headers["Authorization"] = h
