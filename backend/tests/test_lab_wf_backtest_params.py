"""Lab/Lab4H: after applying Walk-Forward 4Y preset, the backtest job's result['params'] reflects per-pair EMA params + sessions/weekdays."""
import os
import time

import pytest
import requests

BASE_URL = (os.environ.get("REACT_APP_BACKEND_URL") or "http://localhost:8001").rstrip("/")


@pytest.fixture(scope="module")
def client():
    s = requests.Session()
    r = s.post(f"{BASE_URL}/api/auth/login", json={"password": "BlackCat2233@"})
    if r.status_code != 200:
        pytest.skip("login failed")
    s.headers.update({"Authorization": f"Bearer {r.json()['token']}"})
    return s


def _poll(client, prefix, body, limit=900):
    t0 = time.time()
    r = client.post(f"{BASE_URL}/api{prefix}/backtest?raw=1", json=body, timeout=60)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "running" and d.get("job_id")
    while time.time() - t0 < limit:
        time.sleep(4)
        j = client.get(f"{BASE_URL}/api{prefix}/backtest-jobs/{d['job_id']}", timeout=30).json()
        if j["status"] != "running":
            return j, time.time() - t0
    pytest.fail(f"timeout {prefix} {body}")


@pytest.mark.parametrize(
    "prefix,symbol,tf,expected",
    [
        ("/lab", "ETHUSDT", "1h", {
            "ema_sl_atr": 2.0,
            "ema27_touch_close_on": True,
            "ema27_close_candle_on": False,
            "ema_trail_on": True,
            "ema_trail_atr": 1.5,
            "weekdays_only": True,
            "per_symbol": True,
        }),
        ("/lab4h", "BNBUSDT", "4h", {
            "ema_sl_atr": 1.5,
            "ema27_touch_close_on": True,
            "ema27_close_candle_on": False,
            "ema27_safety_close_on": True,
            "weekdays_only": False,
            "per_symbol": True,
        }),
    ],
)
def test_backtest_uses_pair_params(client, prefix, symbol, tf, expected):
    # Make sure the preset is applied so the per-pair params are in place.
    r = client.post(f"{BASE_URL}/api{prefix}/preset/apply", timeout=30)
    assert r.status_code == 200, r.text
    j, dt = _poll(client, prefix, {"symbol": symbol, "strategy": "ema_test", "timeframe": tf, "risk_per_trade": 1, "leverage": 5}, limit=900)
    assert j["status"] == "done", j
    params = j["result"].get("params") or {}
    print(prefix, symbol, "secs", dt, "params=", {k: params.get(k) for k in expected})
    for k, v in expected.items():
        assert params.get(k) == v, f"{prefix} {symbol} params[{k}]={params.get(k)!r} expected {v!r}"
    assert params.get("sessions_allowed") == ["london", "newyork"]
