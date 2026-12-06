"""Iter 113 · 4-year background backtests on every bot: job start, polling, result shape, 404, cache reuse."""
import os
import time
from datetime import datetime, timezone

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
NOW = datetime.now(timezone.utc)


@pytest.fixture(scope="module")
def client():
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"password": "BlackCat2233@"})
    if r.status_code != 200:
        pytest.skip("login failed")
    s.headers.update({"Authorization": f"Bearer {r.json()['token']}"})
    return s


def _poll(client, prefix, body, limit=600):
    t0 = time.time()
    r = client.post(f"{BASE_URL}/api{prefix}/backtest?raw=1", json=body, timeout=60)  # query string bypasses the conftest sync wrapper
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "running" and isinstance(d["job_id"], str) and d["job_id"]
    progresses = set()
    while time.time() - t0 < limit:
        time.sleep(3)
        j = client.get(f"{BASE_URL}/api{prefix}/backtest-jobs/{d['job_id']}", timeout=30)
        assert j.status_code == 200, j.text
        j = j.json()
        assert set(j) == {"id", "status", "progress", "result", "error"}
        progresses.add(j["progress"])
        if j["status"] != "running":
            return j, time.time() - t0, progresses
    pytest.fail(f"timeout {prefix} {body} last={j}")


def _years(iso):
    return (NOW - datetime.fromisoformat(iso.replace("Z", "+00:00"))).days / 365


def _check(j, min_candles):
    assert j["status"] == "done", j
    r = j["result"]
    print({k: r.get(k) for k in ("symbol", "timeframe", "total_trades", "return_pct", "period_start", "period_end", "candles")}, len(r["equity_curve"]))
    assert 3.8 < _years(r["period_start"]) <= 4.05
    assert _years(r["period_end"]) < 0.05
    assert r["candles"] >= min_candles
    assert len(r["equity_curve"]) <= 1501
    assert "trades" in r and "return_pct" in r


# Unknown job id → 404 Spanish message on every bot prefix
@pytest.mark.parametrize("prefix", ["", "/fx", "/pepper", "/lab", "/lab4h", "/cripto2"])
def test_unknown_job_404(client, prefix):
    r = client.get(f"{BASE_URL}/api{prefix}/backtest-jobs/doesnotexist")
    assert r.status_code == 404
    assert "Backtest no encontrado" in r.json()["detail"]


# Invalid params still rejected synchronously
def test_invalid_params_400(client):
    r = client.post(f"{BASE_URL}/api/backtest", json={"symbol": "NOPE", "strategy": "ema_test", "timeframe": "1h", "risk_per_trade": 1, "leverage": 5})
    assert r.status_code in (400, 422)


# HotForex EURUSD 1h (cached Dukascopy) – ~25k candles
def test_fx_eurusd_1h(client):
    j, dt, _ = _poll(client, "/fx", {"symbol": "EURUSD", "strategy": "ema_test", "timeframe": "1h", "risk_per_trade": 1, "leverage": 30})
    _check(j, 20_000)
    print("fx 1h secs", dt)


# Pepperstone EURUSD 15m (cached) – forced ema_test
def test_pepper_eurusd_15m(client):
    j, dt, _ = _poll(client, "/pepper", {"symbol": "EURUSD", "strategy": "ema_test", "timeframe": "15m", "risk_per_trade": 1, "leverage": 30})
    _check(j, 80_000)
    assert j["result"]["strategy"] == "ema_test"
    print("pepper 15m secs", dt)


# Main bot BTCUSDT 1h: first run downloads, second must reuse cache and be faster
def test_main_btc_1h_and_cache_reuse(client):
    body = {"symbol": "BTCUSDT", "strategy": "ema_test", "timeframe": "1h", "risk_per_trade": 1, "leverage": 5}
    j1, dt1, prog = _poll(client, "", body, 900)
    _check(j1, 33_000)
    j2, dt2, _ = _poll(client, "", body)
    _check(j2, 33_000)
    print("main 1h first", dt1, "second", dt2, "progress samples", list(prog)[:5])
    assert dt2 <= max(dt1 * 0.6, 15)


# Lab bots BTCUSDT 1h (cache now warm)
@pytest.mark.parametrize("prefix,symbol", [("/lab", "BTCUSDT"), ("/lab4h", "SOLUSDT"), ("/cripto2", "BTCUSDT")])  # the labs only accept the pairs of their plan
def test_lab_bots_btc_1h(client, prefix, symbol):
    j, dt, _ = _poll(client, prefix, {"symbol": symbol, "strategy": "ema_test", "timeframe": "1h", "risk_per_trade": 1, "leverage": 5}, 900)
    _check(j, 33_000)
    print(prefix, "secs", dt)
