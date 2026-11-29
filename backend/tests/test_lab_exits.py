"""Bybit Labs: EMA-cross exits as in Pepperstone · partial N % at +N×ATR, trailing N×ATR from the entry, breakeven at +N×ATR (each its own toggle)."""
import asyncio
import requests
import pytest
import pandas as pd
from types import SimpleNamespace
from bson import ObjectId

from models import Position, Settings
from risk import trade_rules, FEE_RATE

API = "http://localhost:8001"


class _Col:
    def __init__(self):
        self.sets, self.incs = [], []

    async def update_one(self, q, u, **k):
        if "$set" in u:
            self.sets.append(u["$set"])
        if "$inc" in u:
            self.incs.append(u["$inc"])
        return SimpleNamespace(modified_count=1)

    async def find_one_and_update(self, *a, **k):
        return {"_id": 1}


def _lab():
    import lab
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.db = SimpleNamespace(positions=_Col(), account=_Col())
    e.logs, e.closed = [], []

    async def log(*a): e.logs.append(a)
    async def tg(*a, **k): pass
    async def close(pid, price, reason): e.closed.append((price, reason))
    e.log, e.tg, e.close_position = log, tg, close
    return e


def _pos(**k):
    return Position(**{"id": str(ObjectId()), "symbol": "SOLUSDT", "side": "long", "strategy": "ema_test", "entry_price": 100.0, "qty": 10.0, "leverage": 3, "margin": 333.0,
                       "sl": 94.0, "tp": 0.0, "initial_sl": 94.0, "atr": 2.0, "fees": 0.5, "mark_price": 100.0, "exit_mode": "cross", **k})


def R(**k):
    return trade_rules(Settings(**k))


@pytest.fixture(autouse=True)
def _claim(monkeypatch):
    import maintenance

    async def ok(*a, **k):
        return True
    monkeypatch.setattr(maintenance, "claim_partial", ok)


def run(e, p, price, rules):
    asyncio.run(e._manage_paper_position(p, price, rules))
    return e.db.positions.sets[-1] if e.db.positions.sets else {}


def test_all_off_only_safety_sl():
    e = _lab()
    u = run(e, _pos(), 110, R())
    assert "sl" not in u and not u.get("partial_done") and e.db.account.incs == []


def test_partial_pct_at_atr_without_moving_stop():
    e = _lab()
    u = run(e, _pos(), 103.1, R(ema_partial_on=True, ema_partial_pct=30, ema_partial_at_atr=1.5))  # +1.55 ATR
    assert u["partial_done"] and abs(u["qty"] - 7.0) < 1e-9 and "sl" not in u
    assert e.db.account.incs and any("cerrado 30%" in a[1] for a in e.logs)


def test_partial_not_before_level():
    e = _lab()
    u = run(e, _pos(), 102.9, R(ema_partial_on=True, ema_partial_pct=30, ema_partial_at_atr=1.5))
    assert not u.get("partial_done")


def test_partial_skipped_on_min_lot():
    e = _lab()
    u = run(e, _pos(qty=0.1, symbol="SOLUSDT"), 104, R(ema_partial_on=True, ema_partial_pct=30, ema_partial_at_atr=1.0))  # 0.03 < SOL min lot 0.1
    assert u["partial_done"] and "qty" not in u and any("omitido" in a[1] for a in e.logs)


def test_breakeven_entry_plus_fees():
    e = _lab()
    u = run(e, _pos(), 102.1, R(ema_be_on=True, ema_be_atr=1.0))
    assert abs(u["sl"] - 100 * (1 + 2 * FEE_RATE)) < 1e-9 and u["breakeven"] and any("breakeven" in a[1] for a in e.logs)


def test_trailing_from_entry_and_never_back():
    e = _lab()
    u = run(e, _pos(), 100.5, R(ema_trail_on=True, ema_trail_atr=2.0))  # 100.5 − 4 = 96.5 > SL 94 → tightens from the first moment
    assert abs(u["sl"] - 96.5) < 1e-9
    u2 = run(e, _pos(sl=96.5), 99.0, R(ema_trail_on=True, ema_trail_atr=2.0))  # price back: stop stays
    assert "sl" not in u2


def test_short_mirror():
    e = _lab()
    u = run(e, _pos(side="short", sl=106.0, initial_sl=106.0), 96.9, R(ema_partial_on=True, ema_partial_pct=50, ema_partial_at_atr=1.5, ema_be_on=True, ema_be_atr=1.0))
    assert u["partial_done"] and abs(u["qty"] - 5.0) < 1e-9 and abs(u["sl"] - 100 * (1 - 2 * FEE_RATE)) < 1e-9


def test_stop_hit_reason():
    e = _lab()
    run(e, _pos(sl=100 * (1 + 2 * FEE_RATE), breakeven=True), 100.0, R())
    assert e.closed == [(100 * (1 + 2 * FEE_RATE), "BREAKEVEN")]
    e = _lab()
    run(e, _pos(sl=97.0, breakeven=True), 96.9, R())
    assert e.closed == [(97.0, "TRAILING")]
    e = _lab()
    run(e, _pos(), 93.9, R())
    assert e.closed == [(94.0, "SL")]


def test_old_combined_setting_ignored_in_labs():
    e = _lab()
    u = run(e, _pos(), 104, R(ema_test_partial_enabled=True, ema_test_partial_atr=1.5))
    assert not u.get("partial_done") and "sl" not in u


def test_backtest_ema_exits_flag():
    import backtest
    n = 260
    close = [100 + i * 0.5 if i < 240 else 100 + 240 * 0.5 - (i - 240) * 3 for i in range(n)]  # rally then a sharp drop
    df = pd.DataFrame({"ts": [i * 3600_000 for i in range(n)], "open": close, "high": [c + 0.3 for c in close], "low": [c - 0.3 for c in close], "close": close,
                       "atr": [2.0] * n, "ema9": close, "ema21": [c - 1 for c in close], "ema10": close, "ema20": close, "ema27": [c - 2 for c in close]})
    sig = {215: {"side": "long", "strategy": "ema_test", "price": close[215], "sl": close[215] - 6, "tp": close[215] + 1000, "atr": 2.0}}
    rules = R(ema_trail_on=True, ema_trail_atr=1.0)
    a = backtest.simulate(df, sig, 1, 3, rules, 1000, "SOLUSDT", start=210, close_exit_ema=True, ema_exits=True)
    b = backtest.simulate(df, sig, 1, 3, rules, 1000, "SOLUSDT", start=210, close_exit_ema=True)
    ra, rb = [t["reason"] for t in a["trades"]], [t["reason"] for t in b["trades"]]
    assert ra and ra[0] in ("TRAILING", "BREAKEVEN", "SL") and a["trades"][0]["pnl"] > 0  # trailing locked the rally
    assert not rb or b["trades"][0]["pnl"] < a["trades"][0]["pnl"]


def test_lab_settings_roundtrip():
    t = requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    h = {"Authorization": f"Bearer {t}"}
    for prefix in ("/api/lab", "/api/lab4h"):
        s = requests.get(f"{API}{prefix}/settings", headers=h).json()
        assert {"ema_partial_on", "ema_partial_pct", "ema_partial_at_atr", "ema_trail_on", "ema_trail_atr", "ema_be_on", "ema_be_atr"} <= set(s)
        r = requests.put(f"{API}{prefix}/settings", json={"ema_partial_on": True, "ema_partial_pct": 40, "ema_partial_at_atr": 1.2, "ema_trail_on": True, "ema_trail_atr": 2.5,
                                                          "ema_be_on": True, "ema_be_atr": 0.8}, headers=h)
        assert r.status_code == 200, r.text
        s2 = requests.get(f"{API}{prefix}/settings", headers=h).json()
        assert s2["ema_partial_pct"] == 40 and s2["ema_trail_atr"] == 2.5 and s2["ema_be_atr"] == 0.8
        requests.put(f"{API}{prefix}/settings", json={k: s[k] for k in ("ema_partial_on", "ema_partial_pct", "ema_partial_at_atr", "ema_trail_on", "ema_trail_atr", "ema_be_on", "ema_be_atr")}, headers=h)


def test_migration_carries_old_setting():
    import migrations

    class Coll:
        def __init__(self, doc):
            self.doc, self.set = doc, None

        async def find_one(self, q):
            return self.doc

        async def update_one(self, q, u):
            self.set = u["$set"]
    db = {"lab_settings": Coll({"ema_test_partial_enabled": True, "ema_test_partial_atr": 1.2}), "lab4h_settings": Coll({})}
    asyncio.run(migrations._lab_exits(None, db))
    assert db["lab_settings"].set == {"ema_partial_on": True, "ema_partial_pct": 50.0, "ema_partial_at_atr": 1.2, "ema_be_on": True, "ema_be_atr": 1.2, "ema_test_partial_enabled": False}
    assert db["lab4h_settings"].set is None
