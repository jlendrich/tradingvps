"""Iter137 — downloadable diagnostic .txt for Bybit (/api/diagnostic), HotForex (/api/fx/diagnostic) and Pepperstone (/api/pepper/diagnostic)."""
import re
import pytest

SECTIONS = [f"# {i}. " for i in range(1, 10)]


@pytest.mark.parametrize("path,slug,name", [("/api/diagnostic", "bybit", "Bybit"), ("/api/fx/diagnostic", "hotforex", "HotForex"),
                                            ("/api/pepper/diagnostic", "pepperstone", "Pepperstone")])
def test_diagnostic_txt(app_client, path, slug, name):
    r = app_client.get(path, params={"hours": 24})
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("text/plain") and "utf-8" in r.headers["content-type"]
    assert re.fullmatch(rf'attachment; filename="diagnostico-{slug}-24h-\d{{4}}-\d{{2}}-\d{{2}}_\d{{2}}-\d{{2}}\.txt"', r.headers["content-disposition"])
    text = r.text
    assert name in text.splitlines()[0]
    pos = [text.index(s) for s in SECTIONS]
    assert pos == sorted(pos)
    assert "ÚLTIMAS 24H" in text and "- ventana_horas: 24" in text


def test_diagnostic_default_and_bounds(app_client):
    assert 'diagnostico-bybit-48h-' in app_client.get("/api/diagnostic").headers["content-disposition"]
    assert app_client.get("/api/diagnostic", params={"hours": 5}).status_code == 422
    assert app_client.get("/api/fx/diagnostic", params={"hours": 337}).status_code == 422
    assert app_client.get("/api/pepper/diagnostic", params={"hours": 336}).status_code == 200


def test_diagnostic_requires_auth(app_client):
    h = app_client.headers.pop("Authorization")
    try:
        assert app_client.get("/api/diagnostic").status_code == 401
    finally:
        app_client.headers["Authorization"] = h
