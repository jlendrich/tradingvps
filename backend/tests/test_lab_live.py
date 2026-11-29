"""Bybit Lab (1h): own Bybit sub-account connection + paper ⇄ REAL; Lab 4H stays paper. Live EMA exits with a fake broker."""
import asyncio
import requests
import pytest
from types import SimpleNamespace
from bson import ObjectId

from models import Position, Settings
from risk import trade_rules, FEE_RATE

API = "http://localhost:8001"


@pytest.fixture(scope="module")
def h():
    t = requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_lab_has_own_config_and_starts_paper(h):
    c = requests.get(f"{API}/api/lab/config", headers=h)
    assert c.status_code == 200, c.text
    d = c.json()
    assert d["trading_mode"] == "paper" and "bybit_envs" in d and "password_hash" not in d and "telegram_bot_token" not in d
    st = requests.get(f"{API}/api/lab/dashboard", headers=h).json()["status"]
    assert st["mode"] == "PAPER" and st["live_capable"] is True and st["paper_only"] is False


def test_lab4h_stays_paper(h):
    assert requests.get(f"{API}/api/lab4h/config", headers=h).status_code == 404
    assert requests.get(f"{API}/api/lab4h/mode", headers=h).status_code == 404
    st = requests.get(f"{API}/api/lab4h/dashboard", headers=h).json()["status"]
    assert st["mode"] == "PAPER" and st["live_capable"] is False


def test_keys_saved_masked_and_separate_from_main(h):
    main_before = requests.get(f"{API}/api/config", headers=h).json()["bybit_api_key"]
    r = requests.put(f"{API}/api/lab/config", json={"bybit_api_key": "LABKEY123456789", "bybit_api_secret": "LABSECRET123456789", "bybit_env": "testnet"}, headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["bybit_configured"] and d["bybit_api_key"].endswith("6789") and d["bybit_api_key"].startswith("••") and d["bybit_env"] == "testnet"
    assert requests.get(f"{API}/api/config", headers=h).json()["bybit_api_key"] == main_before
    m = requests.get(f"{API}/api/lab/mode", headers=h).json()
    assert {x["key"]: x["ok"] for x in m["checks"]}["keys"] is True and m["can_go_live"] is False  # not verified


def test_invalid_keys_rejected_by_bybit(h):
    r = requests.post(f"{API}/api/lab/bybit/test", json={}, headers=h, timeout=40)
    assert r.status_code == 424


def test_cannot_go_live_without_verification(h):
    r = requests.post(f"{API}/api/lab/mode", json={"mode": "live", "confirm": "REAL"}, headers=h)
    assert r.status_code in (409, 400)
    assert requests.get(f"{API}/api/lab/dashboard", headers=h).json()["status"]["mode"] == "PAPER"


def test_clear_keys(h):
    r = requests.put(f"{API}/api/lab/config", json={"clear_bybit": True, "bybit_env": "mainnet"}, headers=h)
    assert r.status_code == 200 and r.json()["bybit_configured"] is False


# ---- REAL exits (fake broker)
class _Broker:
    def __init__(self):
        self.calls = []

    async def lot(self, s):
        return (0.1, 0.1)

    async def close(self, s, side, qty):
        self.calls.append(("close", qty))
        return {"exit": 104.0, "fee": 0.2}

    async def set_stop(self, s, sl, tp=None):
        self.calls.append(("stop", round(sl, 6)))


def _lab():
    import lab
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.broker, e.logs, e._partial_fail = _Broker(), [], {}

    async def log(*a): e.logs.append(a)
    async def tg(*a, **k): pass
    e.log, e.tg = log, tg
    return e


def _pos(**k):
    return Position(**{"id": str(ObjectId()), "symbol": "SOLUSDT", "side": "long", "strategy": "ema_test", "entry_price": 100.0, "qty": 10.0, "leverage": 3, "margin": 333.0,
                       "sl": 94.0, "tp": 0.0, "initial_sl": 94.0, "atr": 2.0, "fees": 0.5, "mark_price": 100.0, "exit_mode": "cross", "live": True, **k})


def test_live_partial_and_breakeven_and_trailing():
    e, upd = _lab(), {}
    rules = trade_rules(Settings(ema_partial_on=True, ema_partial_pct=40, ema_partial_at_atr=1.5, ema_be_on=True, ema_be_atr=1.0))
    asyncio.run(e._ema_partial_live(_pos(), 104.0, rules, upd))
    assert ("close", 4.0) in e.broker.calls and abs(upd["qty"] - 6.0) < 1e-9 and upd["partial_done"]
    assert ("stop", round(100 * (1 + 2 * FEE_RATE), 6)) in e.broker.calls and upd["breakeven"]
    e, upd = _lab(), {}
    asyncio.run(e._ema_partial_live(_pos(), 101.0, trade_rules(Settings(ema_trail_on=True, ema_trail_atr=2.0)), upd))
    assert e.broker.calls == [("stop", 97.0)] and upd["sl"] == 97.0


def test_live_all_off_sends_nothing():
    e, upd = _lab(), {}
    asyncio.run(e._ema_partial_live(_pos(), 110.0, trade_rules(Settings()), upd))
    assert e.broker.calls == [] and upd == {}


def test_live_trailing_min_step_and_partial_backoff():
    import time as _t
    e, upd = _lab(), {}
    asyncio.run(e._ema_partial_live(_pos(sl=97.0), 101.02, trade_rules(Settings(ema_trail_on=True, ema_trail_atr=2.0)), upd))  # 97.02 vs 97.0 = 0.02 % → no amend
    assert e.broker.calls == [] and "sl" not in upd
    e, upd = _lab(), {}
    p = _pos()
    e._partial_fail[p.id] = _t.time()
    asyncio.run(e._ema_partial_live(p, 104.0, trade_rules(Settings(ema_partial_on=True, ema_partial_pct=40, ema_partial_at_atr=1.5)), upd))
    assert e.broker.calls == [] and "partial_done" not in upd


def test_live_partial_uses_exchange_size():
    e, upd = _lab(), {"qty": 5.0}
    asyncio.run(e._ema_partial_live(_pos(), 104.0, trade_rules(Settings(ema_partial_on=True, ema_partial_pct=40, ema_partial_at_atr=1.5)), upd))
    assert ("close", 2.0) in e.broker.calls and abs(upd["qty"] - 3.0) < 1e-9
