"""EMA-cross: candle colour entry rule, EMA27-touch close / partial, Lab SL N×ATR + sessions, Lab REAL exchange panel."""
import asyncio
import requests
import pytest
import pandas as pd
from types import SimpleNamespace
from bson import ObjectId

import ema27_touch
from strategies import ema_test, candle_colour_ok
from models import Position, Settings
from risk import trade_rules

API = "http://localhost:8001"


def _cross_df(up: bool, green: bool):
    rows = []
    for i in range(30):
        rows.append({"ts": i * 3600_000, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0, "atr": 1.0, "adx": 30.0,
                     "ema9": 99.0 if up else 101.0, "ema21": 100.0, "ema27": 100.0})
    for r in rows:
        r.update({k: 100.0 for k in ("ema10", "ema20", "ema50", "ema200", "rsi", "macd_hist", "vol_ratio", "bb_up", "bb_mid", "bb_low")})
    a = rows[-1]
    a["ema9"] = 101.0 if up else 99.0
    a["open"], a["close"] = (99.5, 100.5) if green else (100.5, 99.5)
    return pd.DataFrame(rows)


class TestCandleColour:
    def test_long_needs_green(self):
        assert ema_test(_cross_df(True, True), 29)["side"] == "long"
        assert ema_test(_cross_df(True, False), 29) is None

    def test_short_needs_red(self):
        assert ema_test(_cross_df(False, False), 29)["side"] == "short"
        assert ema_test(_cross_df(False, True), 29) is None

    def test_doji_rejected(self):
        assert not candle_colour_ok({"open": 1, "close": 1}, True) and not candle_colour_ok({"open": 1, "close": 1}, False)

    def test_confirmed_entry_also_needs_colour(self):
        df = _cross_df(True, False)
        assert ema_test(df, 29, params={"ema_test_confirm": {"adx": 20, "dist_atr": 5, "bars": 3}}) is None
        df = _cross_df(True, True)
        assert ema_test(df, 29, params={"ema_test_confirm": {"adx": 20, "dist_atr": 5, "bars": 3}})["side"] == "long"


R = lambda **k: {**ema27_touch.DEFAULTS, **k}  # noqa: E731


class TestDecide:
    def test_close_long_beyond_ema27_with_profit(self):
        r = R(ema27_touch_close_on=True, ema27_touch_close_atr=0.5)
        assert ema27_touch.decide(r, "long", 104.4, 105.0, 1.0, 10, False) == "close"   # 105 − 0.5
        assert ema27_touch.decide(r, "long", 104.6, 105.0, 1.0, 10, False) is None      # touched, not 0.5 ATR beyond
        assert ema27_touch.decide(r, "long", 104.4, 105.0, 1.0, -1, False) is None      # PnL ≤ 0

    def test_close_short_mirror(self):
        r = R(ema27_touch_close_on=True, ema27_touch_close_atr=1.0)
        assert ema27_touch.decide(r, "short", 96.0, 95.0, 1.0, 5, False) == "close"
        assert ema27_touch.decide(r, "short", 95.5, 95.0, 1.0, 5, False) is None

    def test_partial_on_touch_once(self):
        r = R(ema27_touch_partial_on=True)
        assert ema27_touch.decide(r, "long", 104.99, 105.0, 1.0, 3, False) == "partial"
        assert ema27_touch.decide(r, "long", 104.99, 105.0, 1.0, 3, True) is None
        assert ema27_touch.decide(r, "long", 105.2, 105.0, 1.0, 3, False) is None
        assert ema27_touch.decide(r, "short", 95.1, 95.0, 1.0, 3, False) == "partial"

    def test_off_does_nothing(self):
        assert ema27_touch.decide(R(), "long", 90, 105, 1, 50, False) is None

    def test_candle_close_rule_disabled_by_touch_close(self):
        assert ema27_touch.candle_close_rule_on(Settings()) is True
        assert ema27_touch.candle_close_rule_on(Settings(ema27_touch_close_on=True)) is False


class _Col:
    def __init__(self):
        self.sets = []

    async def update_one(self, q, u, **k):
        self.sets.append(u.get("$set"))


def _engine():
    e = SimpleNamespace(db=SimpleNamespace(positions=_Col()), ema27={"SOLUSDT": 105.0}, logs=[], closed=[], partials=[])

    async def log(*a): e.logs.append(a)
    async def close(pid, price, reason): e.closed.append(reason)
    async def part(pid, pct):
        e.partials.append(pct)
        return {"rest_qty": 5.0}
    e.log, e.close_position, e.close_partial = log, close, part
    return e


def _pos(**k):
    return Position(**{"id": str(ObjectId()), "symbol": "SOLUSDT", "side": "long", "strategy": "ema_test", "entry_price": 100.0, "qty": 10.0, "leverage": 3, "margin": 333.0,
                       "sl": 94.0, "tp": 0.0, "initial_sl": 94.0, "atr": 1.0, "fees": 0.5, "mark_price": 100.0, "exit_mode": "cross", **k})


def test_apply_close_and_partial():
    e = _engine()
    assert asyncio.run(ema27_touch.apply(e, _pos(), 104.4, R(ema27_touch_close_on=True), {}, 40.0)) is True
    assert e.closed == [ema27_touch.TOUCH_CLOSE_REASON]
    e, upd = _engine(), {"qty": 10.0}
    p = _pos()
    assert asyncio.run(ema27_touch.apply(e, p, 104.9, R(ema27_touch_partial_on=True, ema27_touch_partial_pct=30), upd, 40.0)) is False
    assert e.partials == [30] and upd == {"touch_partial_done": True} and p.qty == 5.0


def test_apply_partial_min_lot_marks_done():
    e, upd = _engine(), {}

    async def part(pid, pct):
        raise ValueError("lote mínimo")
    e.close_partial = part
    asyncio.run(ema27_touch.apply(e, _pos(), 104.9, R(ema27_touch_partial_on=True), upd, 40.0))
    assert upd == {"touch_partial_done": True} and any("omitido" in a[1] for a in e.logs)


def test_lab_paper_uses_touch(monkeypatch):
    import lab
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.db, e.ema27, e.logs, e.closed = SimpleNamespace(positions=_Col(), account=_Col()), {"SOLUSDT": 105.0}, [], []

    async def log(*a): e.logs.append(a)
    async def close(pid, price, reason): e.closed.append(reason)
    e.log, e.close_position = log, close
    asyncio.run(e._manage_paper_position(_pos(), 104.4, trade_rules(Settings(ema27_touch_close_on=True, ema27_touch_close_atr=0.5))))
    assert e.closed == [ema27_touch.TOUCH_CLOSE_REASON]


def test_lab_backtest_touch_close():
    import backtest
    n = 260
    close = [100 + min(i, 240) * 0.5 - max(0, i - 240) * 1.5 for i in range(n)]
    df = pd.DataFrame({"ts": [i * 3600_000 for i in range(n)], "open": close, "high": [c + 0.3 for c in close], "low": [c - 0.3 for c in close], "close": close,
                       "atr": [2.0] * n, "ema9": close, "ema21": [c - 1 for c in close], "ema10": close, "ema20": close, "ema27": [212.0] * n})
    sig = {215: {"side": "long", "strategy": "ema_test", "price": close[215], "sl": close[215] - 30, "tp": close[215] + 1000, "atr": 2.0}}
    a = backtest.simulate(df, sig, 1, 3, trade_rules(Settings(ema27_touch_close_on=True, ema27_touch_close_atr=0.5)), 1000, "SOLUSDT", start=210, close_exit_ema=True, ema_exits=True)
    b = backtest.simulate(df, sig, 1, 3, trade_rules(Settings()), 1000, "SOLUSDT", start=210, close_exit_ema=True, ema_exits=True)
    assert a["trades"][0]["reason"] == ema27_touch.TOUCH_CLOSE_REASON and a["trades"][0]["pnl"] > 0
    assert b["trades"][0]["reason"] != ema27_touch.TOUCH_CLOSE_REASON


@pytest.fixture(scope="module")
def h():
    t = requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_lab_settings_sl_sessions_touch(h):
    s = requests.get(f"{API}/api/lab/settings", headers=h).json()
    assert s["sessions_allowed"] == ["london", "newyork"] and s["ema_sl_atr"] == 2.0  # Walk-Forward 4Y preset, neutral global fallback
    keys = ("ema_sl_atr", "sessions_allowed", "ema27_touch_close_on", "ema27_touch_close_atr", "ema27_touch_partial_on", "ema27_touch_partial_pct")
    r = requests.put(f"{API}/api/lab/settings", json={"ema_sl_atr": 2.5, "sessions_allowed": ["london", "newyork", "bogus"], "ema27_touch_close_on": True,
                                                      "ema27_touch_close_atr": 0.8, "ema27_touch_partial_on": True, "ema27_touch_partial_pct": 40}, headers=h)
    assert r.status_code == 200, r.text
    s2 = requests.get(f"{API}/api/lab/settings", headers=h).json()
    assert s2["ema_sl_atr"] == 2.5 and s2["sessions_allowed"] == ["london", "newyork"] and s2["ema27_touch_close_atr"] == 0.8 and s2["ema27_touch_partial_pct"] == 40
    meta = requests.get(f"{API}/api/lab/meta", headers=h).json()
    assert [x["id"] for x in meta["session_list"]] == ["sydney", "tokyo", "london", "newyork"] and "sessions" not in meta
    requests.put(f"{API}/api/lab/settings", json={k: s[k] for k in keys}, headers=h)


@pytest.mark.parametrize("prefix", ["/api/pepper", "/api/fx"])
def test_fx_touch_settings(h, prefix):
    s = requests.get(f"{API}{prefix}/settings", headers=h).json()
    assert s["ema27_touch_close_on"] is False and s["ema27_touch_partial_pct"] == 50
    assert requests.put(f"{API}{prefix}/settings", json={"ema27_touch_partial_pct": 100}, headers=h).status_code == 422


def test_lab_exchange_panel_paper(h):
    d = requests.get(f"{API}/api/lab/exchange", headers=h).json()
    assert d["mode"] == "paper" and d["connected"] is False and "configured" in d
    assert requests.get(f"{API}/api/lab4h/exchange", headers=h).status_code == 200  # Lab 4H is live-capable too


def test_lab_sessions_block(monkeypatch):
    import engine as eng
    import lab
    e = lab.LabEngine.__new__(lab.LabEngine)
    assert e.sessions_filter is True and eng.TradingEngine.sessions_filter is False
    monkeypatch.setattr(eng, "in_sessions_clock", lambda allowed, now=None, **kw: False)
    inserted, logs = [], []

    class Sig:
        async def find_one(self, *a, **k): return None
        async def insert_one(self, d):
            inserted.append(d)
    e.signal_keys, e.db, e.live, e.bybit, e.ai_gate = set(), SimpleNamespace(signals=Sig()), False, {"down_since": None}, False

    async def acc(): return {"equity": 1000, "daily_paused": False}
    async def opened(): return []
    async def log(*a): logs.append(a)
    e.account_summary, e._open_and_pending, e.log = acc, opened, log
    sig = {"side": "long", "price": 100, "sl": 97, "tp": 106, "score": 3, "reasons": ["x"], "indicators": {}, "key_ts": 1}
    asyncio.run(e._handle_test_signal("SOLUSDT", sig, Settings(sessions_allowed=["london"]), None))
    assert inserted and "fuera de las sesiones permitidas" in inserted[0]["note"]


def test_safety_decide_long_short():
    on = R(ema27_safety_close_on=True, ema27_safety_close_atr=0.5)
    assert ema27_touch.decide(on, "long", 104.5, 105.0, 1.0, -3.0, False) == "safety"
    assert ema27_touch.decide(on, "long", 104.6, 105.0, 1.0, -3.0, False) is None  # not yet N×ATR beyond
    assert ema27_touch.decide(on, "long", 104.5, 105.0, 1.0, 3.0, False) is None   # positive PnL: not the safety rule
    assert ema27_touch.decide(R(), "long", 104.0, 105.0, 1.0, -3.0, False) is None  # off
    assert ema27_touch.decide(on, "short", 105.5, 105.0, 1.0, -3.0, False) == "safety"
    assert ema27_touch.decide(on, "short", 105.4, 105.0, 1.0, -3.0, False) is None
    both = R(ema27_safety_close_on=True, ema27_touch_close_on=True)
    assert ema27_touch.decide(both, "long", 104.4, 105.0, 1.0, 2.0, False) == "close"
    assert ema27_touch.decide(both, "long", 104.4, 105.0, 1.0, -2.0, False) == "safety"


def test_safety_apply_and_lab_paper():
    e = _engine()
    assert asyncio.run(ema27_touch.apply(e, _pos(), 104.4, R(ema27_safety_close_on=True), {}, -5.0)) is True
    assert e.closed == [ema27_touch.SAFETY_CLOSE_REASON] and any("seguridad" in a[1] for a in e.logs)
    import lab
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.db, e.ema27, e.logs, e.closed = SimpleNamespace(positions=_Col(), account=_Col()), {"SOLUSDT": 99.0}, [], []

    async def log(*a): e.logs.append(a)
    async def close(pid, price, reason): e.closed.append(reason)
    e.log, e.close_position = log, close
    asyncio.run(e._manage_paper_position(_pos(), 98.4, trade_rules(Settings(ema27_safety_close_on=True, ema27_safety_close_atr=0.5))))
    assert e.closed == [ema27_touch.SAFETY_CLOSE_REASON]


def test_backtests_safety_close():
    import backtest
    n = 260
    close = [100 + min(i, 240) * 0.5 - max(0, i - 240) * 1.5 for i in range(n)]
    df = pd.DataFrame({"ts": [i * 3600_000 for i in range(n)], "open": close, "high": [c + 0.3 for c in close], "low": [c - 0.3 for c in close], "close": close,
                       "atr": [2.0] * n, "ema9": close, "ema21": [c - 1 for c in close], "ema10": close, "ema20": close, "ema27": [205.0] * n})
    sig = {215: {"side": "long", "strategy": "ema_test", "price": close[215], "sl": close[215] - 30, "tp": close[215] + 1000, "atr": 2.0}}
    a = backtest.simulate(df, sig, 1, 3, trade_rules(Settings(ema27_safety_close_on=True, ema27_safety_close_atr=0.5)), 1000, "SOLUSDT", start=210, close_exit_ema=False, ema_exits=True)
    assert a["trades"][0]["reason"] == ema27_touch.SAFETY_CLOSE_REASON and a["trades"][0]["pnl"] < 0


@pytest.mark.parametrize("prefix", ["/api/lab", "/api/cripto2", "/api/lab4h", "/api/pepper", "/api/fx"])
def test_safety_settings_roundtrip(h, prefix):
    s = requests.get(f"{API}{prefix}/settings", headers=h).json()
    assert s["ema27_safety_close_on"] is False and s["ema27_safety_close_atr"] == 0.5
    assert requests.put(f"{API}{prefix}/settings", json={"ema27_safety_close_on": True, "ema27_safety_close_atr": 1.2}, headers=h).status_code == 200
    s2 = requests.get(f"{API}{prefix}/settings", headers=h).json()
    assert s2["ema27_safety_close_on"] is True and s2["ema27_safety_close_atr"] == 1.2
    assert requests.put(f"{API}{prefix}/settings", json={"ema27_safety_close_atr": 11}, headers=h).status_code == 422
    requests.put(f"{API}{prefix}/settings", json={"ema27_safety_close_on": False, "ema27_safety_close_atr": 0.5}, headers=h)
