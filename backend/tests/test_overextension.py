"""Hard over-extension filter (overextension.py): 3 blocks × LONG/SHORT, wired before any AI call in Bybit and HotForex; Pepperstone and Labs untouched."""
import os
import sys
import asyncio
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import load_dotenv  # noqa: E402
load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

import overextension  # noqa: E402


def frame(last3=None, last_close=None, ema=100.0, wide=False, side_mirror=False):
    """24 alternating candles around 100 (range 99–101, ATR 1, EMA20 100) + optional last 3 closed candles + the forming candle."""
    rows = []
    for i in range(24):
        o, c = (99.8, 100.2) if i % 2 == 0 else (100.2, 99.8)
        rows.append({"open": o, "high": 101.0, "low": 99.0, "close": c})
    if wide:  # one old spike widens the 20-candle range so only the run rule can trigger
        rows[-15]["low" if side_mirror else "high"] = 89.0 if side_mirror else 111.0
    for o, c in (last3 or []):
        rows.append({"open": o, "high": max(o, c) + 0.05, "low": min(o, c) - 0.05, "close": c})
    if last_close is not None:
        rows[-1]["close"] = last_close
    rows.append({"open": rows[-1]["close"], "high": rows[-1]["close"], "low": rows[-1]["close"], "close": rows[-1]["close"]})  # forming
    df = pd.DataFrame(rows)
    df["atr"], df["ema20"] = 1.0, 100.0
    df.loc[len(df) - 2, "ema20"] = ema
    return df


# ---------- unit: 3 blocks × 2 sides ----------
class TestRangeBlock:
    def test_long_top_of_range(self):
        r = overextension.check(frame(last_close=100.8), "long")  # (100.8-99)/2 = 90 %
        assert r.startswith("Descartada por sobreextensión:") and "90% del rango de 20 velas" in r

    def test_long_at_82_blocked_81_ok(self):
        assert "rango" in overextension.check(frame(last_close=99 + 2 * 0.82), "long")
        assert overextension.check(frame(last_close=99 + 2 * 0.80), "long") == ""

    def test_short_bottom_of_range(self):
        r = overextension.check(frame(last_close=99.2), "short")  # 10 %
        assert "10% del rango de 20 velas" in r

    def test_short_at_18_blocked_20_ok(self):
        assert "rango" in overextension.check(frame(last_close=99 + 2 * 0.18), "short")
        assert overextension.check(frame(last_close=99 + 2 * 0.20), "short") == ""

    def test_opposite_side_not_blocked(self):
        assert overextension.check(frame(last_close=100.8), "short") == ""
        assert overextension.check(frame(last_close=99.2), "long") == ""


class TestEmaBlock:
    def test_long_far_above_ema(self):
        r = overextension.check(frame(last_close=100.2, ema=98.2), "long")  # 2.0 ATR above, 60 % of range
        assert "a 2.00 ATR por encima de la EMA20" in r and "rango" not in r

    def test_long_at_1_8_ok(self):
        assert overextension.check(frame(last_close=100.2, ema=98.4), "long") == ""

    def test_short_far_below_ema(self):
        r = overextension.check(frame(last_close=99.8, ema=101.9), "short")  # 2.1 ATR below, 40 %
        assert "a 2.10 ATR por debajo de la EMA20" in r and "rango" not in r

    def test_short_close_to_ema_ok(self):
        assert overextension.check(frame(last_close=99.8, ema=101.5), "short") == ""


class TestRunBlock:
    def test_long_three_green_over_1_5_atr(self):
        df = frame(last3=[(99.2, 99.8), (99.8, 100.4), (100.4, 101.0)], wide=True)  # +1.8 ATR, range 99–111 → 17 %
        r = overextension.check(df, "long")
        assert "3 velas alcistas seguidas sin retroceso (+1.80 ATR)" in r and "rango" not in r and "EMA20" not in r

    def test_long_three_green_small_ok(self):
        assert overextension.check(frame(last3=[(99.6, 99.9), (99.9, 100.2), (100.2, 100.5)], wide=True), "long") == ""

    def test_long_with_pause_candle_ok(self):
        assert overextension.check(frame(last3=[(99.0, 99.9), (99.9, 99.7), (99.7, 100.9)], wide=True), "long") == ""

    def test_short_three_red_over_1_5_atr(self):
        df = frame(last3=[(100.8, 100.2), (100.2, 99.6), (99.6, 99.0)], wide=True, side_mirror=True)  # −1.8 ATR, range 89–101 → 83 %
        r = overextension.check(df, "short")
        assert "3 velas bajistas seguidas sin retroceso (-1.80 ATR)" in r and "rango" not in r and "EMA20" not in r

    def test_short_with_pause_candle_ok(self):
        assert overextension.check(frame(last3=[(101.0, 100.1), (100.1, 100.3), (100.3, 99.1)], wide=True, side_mirror=True), "short") == ""


def test_uses_closed_candles_only():
    df = frame(last_close=100.0)
    df.loc[len(df) - 1, ["close", "high"]] = [150.0, 150.0]  # forming candle spikes: ignored
    assert overextension.check(df, "long") == ""


# ---------- integration: blocked before the AI in Bybit and HotForex; Pepperstone and Labs untouched ----------
class _Coll:
    def __init__(self):
        self.docs = []

    async def insert_one(self, d):
        self.docs.append(d)

        class R:
            inserted_id = f"id{len(self.docs)}"
        return R()

    async def update_one(self, *a, **k):
        return None


SIG = lambda side, price: {"strategy": "trend_ema", "side": side, "price": price, "sl": price - 2 if side == "long" else price + 2,  # noqa: E731
                           "tp": price + 4 if side == "long" else price - 4, "score": 3, "reasons": ["t"], "indicators": {"atr": 1.0}, "key_ts": 1, "atr": 1.0}


def _fx_engine(ema_only=False):
    from fx import engine_signals as es

    class Fake(es.SignalsMixin):
        pass
    e = Fake()
    e.signal_keys, e.db, e.news, e.live = set(), type("DB", (), {"signals": _Coll()})(), None, False
    e.market = type("M", (), {"tickers": {"EURUSD": {"price": 100.8, "change_pct": 0.1}}})()
    e.profile = type("P", (), {"ai_kind": "fx", "ema_only": ema_only, "rules_only": True})()
    e.logs, e.opened = [], []

    async def log(*a, **k): e.logs.append(a)
    async def tg(*a, **k): pass
    async def acc(): return {"equity": 10000, "balance": 10000, "available": 10000, "daily_pnl_pct": 0}
    async def blocks(*a, **k): return None, None, []
    async def gates(*a, **k): return None, None, 1.0, {}
    async def d1(*a, **k): return 0
    async def open_position(*a, **k):
        e.opened.append(a)
        return None, "test-no-open"
    async def entry_guard(*a, **k): return ""
    e.log, e.tg, e.account_summary, e._blocks, e._market_gates, e.open_position, e._d1_trend = log, tg, acc, blocks, gates, open_position, d1
    e._entry_guard = entry_guard
    return e


@pytest.fixture
def no_ai(monkeypatch):
    """Any AI call fails the test: the filter must act before it."""
    import ai_funnel
    import ai_rules
    from fx import engine_signals as es
    calls = []

    async def boom(*a, **k):
        calls.append(a)
        return {"violates": False, "decision": "APROBADA", "confidence": 90, "risk": "BAJO", "reasoning": "x"}

    async def rules(*a, **k):
        calls.append("rules")
        return [{"id": "r1", "text": "regla"}]

    async def shadow(*a, **k):
        return None
    monkeypatch.setattr(ai_funnel, "rules_check", boom)
    monkeypatch.setattr(ai_funnel, "rules_check_retry", boom)
    monkeypatch.setattr(es, "evaluate_signal", boom)
    monkeypatch.setattr(ai_rules, "active", rules)
    monkeypatch.setattr(es, "open_shadow", shadow)
    return calls


@pytest.mark.parametrize("side,df_kw", [("long", {"last_close": 100.8}), ("short", {"last_close": 99.2}), ("long", {"last_close": 100.2, "ema": 98.0}),
                                        ("short", {"last_close": 99.8, "ema": 102.0}), ("long", {"last3": [(99.2, 99.8), (99.8, 100.4), (100.4, 101.0)], "wide": True}),
                                        ("short", {"last3": [(100.8, 100.2), (100.2, 99.6), (99.6, 99.0)], "wide": True, "side_mirror": True})])
def test_hotforex_blocks_before_ai(no_ai, side, df_kw):
    from fx.models import FxSettings
    e = _fx_engine()
    df = frame(**df_kw)
    asyncio.run(e._handle_signal("EURUSD", SIG(side, float(df.iloc[-2]["close"])), FxSettings(ai_enabled=True, price_action_block=False), df, 0, "4h"))
    doc = e.db.signals.docs[0]
    assert doc["ai_decision"] == "SOBREEXTENSION" and "Descartada por sobreextensión:" in doc["note"]
    assert no_ai == [] and e.opened == []
    assert any("Descartada por sobreextensión:" in a[1] and a[0] == "FILTER" for a in e.logs)


def test_pepperstone_not_affected(no_ai, monkeypatch):
    """Pepperstone (EMA cross only): its signals never reach the filter; even a forced _handle_signal is not blocked by it."""
    from fx.models import FxSettings
    import overextension as ox
    called = []
    monkeypatch.setattr(ox, "check", lambda *a, **k: called.append(a) or "Descartada por sobreextensión: test")
    e = _fx_engine(ema_only=True)
    df = frame(last_close=100.8)
    asyncio.run(e._handle_signal("EURUSD", SIG("long", 100.8), FxSettings(ai_enabled=True, price_action_block=False), df, 0, "4h"))
    assert called == [] and all(d["ai_decision"] != "SOBREEXTENSION" for d in e.db.signals.docs)
    assert e.followups is False


def test_pepperstone_scan_never_calls_handle_signal():
    import inspect
    from fx import engine_signals as es
    src = inspect.getsource(es.SignalsMixin.scan_once)
    assert "normal and not ema_only" in src and "followup and not ema_only" in src


def _bybit_engine(lab=False):
    import engine as eng_mod
    import lab as lab_mod
    cls = lab_mod.LabEngine if lab else eng_mod.TradingEngine
    e = cls.__new__(cls)
    e.signal_keys, e.live, e.bybit = set(), False, {"down_since": None}
    e.db = type("DB", (), {"signals": _Coll()})()
    e.market = type("M", (), {"tickers": {"SOLUSDT": {"price": 100.8, "change_pct": 1.0}}})()
    e.logs, e.opened = [], []

    async def log(*a, **k): e.logs.append(a)
    async def tg(*a, **k): pass
    async def acc(): return {"equity": 1000, "balance": 1000, "available": 1000, "daily_pnl_pct": 0, "daily_paused": False}
    async def open_docs(): return []
    async def d1(*a, **k): return 0
    async def open_position(*a, **k):
        e.opened.append(a)
        return None
    e.log, e.tg, e.account_summary, e._open_and_pending, e._d1_trend, e.open_position = log, tg, acc, open_docs, d1, open_position
    e._slot_block = lambda *a, **k: None
    return e


@pytest.mark.parametrize("side,df_kw", [("long", {"last_close": 100.8}), ("short", {"last_close": 99.2}), ("long", {"last_close": 100.2, "ema": 98.0}),
                                        ("short", {"last_close": 99.8, "ema": 102.0}), ("long", {"last3": [(99.2, 99.8), (99.8, 100.4), (100.4, 101.0)], "wide": True}),
                                        ("short", {"last3": [(100.8, 100.2), (100.2, 99.6), (99.6, 99.0)], "wide": True, "side_mirror": True})])
def test_bybit_blocks_before_ai(no_ai, monkeypatch, side, df_kw):
    import engine as eng_mod
    import ai_advisor
    from models import Settings

    async def nobal():
        return None

    async def shadow(*a, **k):
        return None
    monkeypatch.setattr(ai_advisor, "balance_block", nobal)
    monkeypatch.setattr(eng_mod, "open_shadow", shadow)
    monkeypatch.setattr(eng_mod.price_action, "late_entry", lambda *a, **k: None)
    e = _bybit_engine()
    df = frame(**df_kw)
    e.market.tickers["SOLUSDT"]["price"] = float(df.iloc[-2]["close"])
    asyncio.run(e._handle_signal("SOLUSDT", SIG(side, float(df.iloc[-2]["close"])), Settings(), df, 0, "4h"))
    doc = e.db.signals.docs[0]
    assert doc["ai_decision"] == "SOBREEXTENSION" and doc["note"].startswith("Descartada por sobreextensión:")
    assert no_ai == [] and e.opened == []
    assert any(a[0] == "FILTER" and "Descartada por sobreextensión:" in a[1] for a in e.logs)


def test_bybit_clean_signal_goes_on(no_ai, monkeypatch):
    import engine as eng_mod
    import ai_advisor
    from models import Settings

    async def nobal():
        return None

    async def shadow(*a, **k):
        return None
    monkeypatch.setattr(ai_advisor, "balance_block", nobal)
    monkeypatch.setattr(eng_mod, "open_shadow", shadow)
    monkeypatch.setattr(eng_mod.price_action, "late_entry", lambda *a, **k: None)
    e = _bybit_engine()
    df = frame(last_close=100.2)
    e.market.tickers["SOLUSDT"]["price"] = 100.2
    asyncio.run(e._handle_signal("SOLUSDT", SIG("long", 100.2), Settings(), df, 0, "4h"))
    assert all(d.get("ai_decision") != "SOBREEXTENSION" for d in e.db.signals.docs)
    assert no_ai  # reached the learned-rules (AI) stage


def test_labs_not_filtered():
    assert _bybit_engine(lab=True).overext_filter is False and _bybit_engine().overext_filter is True
