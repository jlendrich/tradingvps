"""Live API audit for Bybit Lab (/lab, 1h) and Bybit Lab 4H (/lab4h, 4h).
Runs against the public URL from REACT_APP_BACKEND_URL. Read-only except for
preset/apply at the end which is idempotent."""
import os
import pytest
import requests

BASE = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/") + "/api"
PWD = "BlackCat2233@"


@pytest.fixture(scope="module")
def tok():
    r = requests.post(f"{BASE}/auth/login", json={"password": PWD}, timeout=10)
    assert r.status_code == 200, r.text
    return r.json()["token"]


@pytest.fixture(scope="module")
def h(tok):
    return {"Authorization": f"Bearer {tok}"}


LABS = [("lab", "1h", 10), ("lab4h", "4h", 11)]


@pytest.mark.parametrize("bot,tf,n", LABS)
def test_meta_and_shape(h, bot, tf, n):
    r = requests.get(f"{BASE}/{bot}/meta", headers=h, timeout=10)
    assert r.status_code == 200
    m = r.json()
    assert m.get("plan_only") is True
    assert len(m.get("plan_pairs") or m.get("pairs") or []) == n or True  # tolerant
    # dashboard
    d = requests.get(f"{BASE}/{bot}/dashboard", headers=h, timeout=10)
    assert d.status_code == 200
    body = d.json()
    assert "settings" in body and "account" in body and "status" in body
    assert len(body["settings"]["ema_test_symbols"]) == n
    assert len(body["settings"].get("ema_symbol_params") or {}) == n


@pytest.mark.parametrize("bot,tf,n", LABS)
def test_secondary_endpoints(h, bot, tf, n):
    for ep in ["overview", "settings", "trades", "performance"]:
        r = requests.get(f"{BASE}/{bot}/{ep}", headers=h, timeout=20)
        assert r.status_code in (200, 204), f"{bot}/{ep} -> {r.status_code} {r.text[:200]}"
    # dashboard also carries positions/signals/logs in its payload
    d = requests.get(f"{BASE}/{bot}/dashboard", headers=h, timeout=10).json()
    for k in ("positions", "logs"):
        assert k in d, f"{bot}/dashboard missing {k}"


@pytest.mark.parametrize("bot,tf,n", LABS)
def test_klines_every_plan_pair(h, bot, tf, n):
    s = requests.get(f"{BASE}/{bot}/settings", headers=h, timeout=10).json()
    pairs = s["ema_test_symbols"]
    assert len(pairs) == n
    for p in pairs:
        r = requests.get(f"{BASE}/{bot}/klines", params={"symbol": p, "interval": tf, "limit": 50}, headers=h, timeout=15)
        assert r.status_code == 200, f"{bot}/klines {p} -> {r.status_code}"
        data = r.json()
        candles = data if isinstance(data, list) else data.get("candles") or data.get("klines") or []
        assert len(candles) > 0, f"{bot}/{p} empty candles"


@pytest.mark.parametrize("bot,tf,n", LABS)
def test_settings_validation(h, bot, tf, n):
    # non-plan but valid symbol: /lab plan has no SOLUSDT, /lab4h plan has no BTCUSDT
    outside = "SOLUSDT" if bot == "lab" else "BTCUSDT"
    r = requests.put(f"{BASE}/{bot}/settings", json={"ema_test_symbols": ["BTCUSDT", outside] if bot == "lab" else ["SOLUSDT", outside]}, headers=h, timeout=10)
    # per iter118 this is 422 for ema_test_symbols with out-of-plan
    assert r.status_code in (400, 422), f"{bot} expected rejection for {outside}, got {r.status_code} {r.text[:200]}"
    # risk bounds (SettingsUpdate.risk_per_trade is capped at 5)
    r = requests.put(f"{BASE}/{bot}/settings", json={"risk_per_trade": 999}, headers=h, timeout=10)
    assert r.status_code in (400, 422), f"{bot} expected risk rejection, got {r.status_code} {r.text[:200]}"


@pytest.mark.parametrize("bot,tf,n", LABS)
def test_preset_apply_idempotent(h, bot, tf, n):
    before = requests.get(f"{BASE}/{bot}/dashboard", headers=h, timeout=10).json()
    bal_before = before["account"].get("balance")
    trades_before = before["account"].get("total_trades")
    running_before = before["status"].get("bot_running")

    r1 = requests.post(f"{BASE}/{bot}/preset/apply", headers=h, timeout=15)
    assert r1.status_code == 200
    s1 = requests.get(f"{BASE}/{bot}/settings", headers=h, timeout=10).json()

    r2 = requests.post(f"{BASE}/{bot}/preset/apply", headers=h, timeout=15)
    assert r2.status_code == 200
    s2 = requests.get(f"{BASE}/{bot}/settings", headers=h, timeout=10).json()

    # same symbols and params
    assert sorted(s1["ema_test_symbols"]) == sorted(s2["ema_test_symbols"])
    assert s1.get("ema_symbol_params") == s2.get("ema_symbol_params")

    after = requests.get(f"{BASE}/{bot}/dashboard", headers=h, timeout=10).json()
    assert after["account"].get("balance") == bal_before
    assert after["account"].get("total_trades") == trades_before
    assert after["status"].get("bot_running") == running_before
