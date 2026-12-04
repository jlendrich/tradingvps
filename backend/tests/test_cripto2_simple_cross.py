"""Cripto Bot 2: entry on any new EMA9/21 cross (live forming candle or last closed), fixed USDT size, SL at N×R."""
import asyncio
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

import lab
import strategies
from indicators import build_df
from models import Settings

API = "http://localhost:8001"


_BASE = build_df([[i * 300_000, 100 + (i % 3), 101 + (i % 3), 99 + (i % 3), 100 + (i % 3), 10] for i in range(260)]).iloc[-3:].reset_index(drop=True)


def _df(e9, e21, opens=None, closes=None):
    n = len(e9)
    base = pd.concat([_BASE.iloc[[-1]]] * n, ignore_index=True)
    closes = closes or [100.0] * n
    over = {"ts": [i * 300_000 for i in range(n)], "open": opens or closes, "high": [c + 1 for c in closes], "low": [c - 1 for c in closes],
            "close": closes, "atr": [1.0] * n, "ema9": e9, "ema21": e21, "adx": [5.0] * n}
    for k, v in over.items():
        base[k] = v
    return base


def test_simple_cross_ignores_colour_and_adx():
    # long cross on a RED candle with ADX 5: the classic test rejects it, Cripto Bot 2 opens
    df = _df([99, 101], [100, 100], opens=[100, 102], closes=[100, 100.5])
    assert strategies.simple_cross(df, 1)["side"] == "long"
    assert strategies.ema_test(df, 1) is None
    df = _df([101, 99], [100, 100], opens=[100, 99], closes=[100, 100.5])  # short cross on a green candle
    assert strategies.simple_cross(df, 1)["side"] == "short"


def test_simple_cross_needs_a_new_cross():
    assert strategies.simple_cross(_df([101, 102], [100, 100]), 1) is None  # already above: no new cross
    assert strategies.simple_cross(_df([99, 98], [100, 100]), 1) is None
    assert strategies.simple_cross(_df([100, 101], [100, 100]), 1)["side"] == "long"  # equal → above counts


class _Col:
    def __init__(self, docs=()):
        self.docs = list(docs)

    def find(self, q=None, proj=None):
        docs = [d for d in self.docs if all(d.get(k) == v for k, v in (q or {}).items() if not isinstance(v, dict))]

        class C:
            def __aiter__(s):
                s.it = iter(docs)
                return s

            async def __anext__(s):
                try:
                    return next(s.it)
                except StopIteration:
                    raise StopAsyncIteration

            async def to_list(s, n):
                return docs
        return C()


def _lab(equity=1000.0, positions=()):
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.simple_cross, e.running, e.logs, e.closed, e.handled = True, True, [], [], []
    e.broker, e.cfg, e.live = None, SimpleNamespace(mode="PAPER"), False
    e.db = SimpleNamespace(positions=_Col(positions))
    e.ema27 = {}

    async def acc():
        return {"equity": equity + 500, "balance": equity}  # +500 open PnL must not change the risk

    async def log(*a):
        e.logs.append(a)

    async def close(pid, price, reason):
        e.closed.append(reason)

    async def handle(symbol, sig, settings, df):
        e.handled.append(sig)

    async def exit_on_cross(*a, **k):
        e.logs.append(("EXIT_CLOSED_CANDLE",))
    e.account_summary, e.log, e.close_position, e._handle_test_signal, e._exit_on_cross = acc, log, close, handle, exit_on_cross
    return e


@pytest.mark.parametrize("side,r", [("long", 1.0), ("short", 1.0), ("long", 2.5)])
def test_c2_levels_fixed_size_and_n_r(side, r):
    e = _lab(1000.0)
    s = Settings(risk_per_trade=1.0, c2_sl_r=r, c2_size_usdt=200.0)
    sig = {"side": side, "price": 50.0, "reasons": []}
    assert asyncio.run(e._c2_levels(sig, s))
    qty = 200.0 / 50.0
    loss = abs(sig["price"] - sig["sl"]) * qty
    assert loss == pytest.approx(1000 * 0.01 * r)  # SL hit = N × risk
    assert (sig["price"] - sig["sl"]) * (1 if side == "long" else -1) > 0 and sig["risk_r"] == r
    # the sizing then yields exactly the fixed notional: qty = equity × (risk × N) / dist
    assert 1000 * (1.0 * r) / 100 / abs(sig["price"] - sig["sl"]) * 50.0 == pytest.approx(200.0)


def test_c2_levels_impossible_sl_blocked():
    e = _lab(1000.0)
    sig = {"side": "long", "price": 50.0, "reasons": []}
    assert not asyncio.run(e._c2_levels(sig, Settings(risk_per_trade=5, c2_sl_r=10, c2_size_usdt=5)))
    assert "imposible" in e.logs[-1][1]


def test_open_position_scales_risk_by_r(monkeypatch):
    seen = {}

    async def sup(self, symbol, sig, settings, signal_id, **kw):
        seen["risk"] = settings.risk_per_trade
    monkeypatch.setattr(lab.TradingEngine, "open_position", sup)
    e = _lab()
    asyncio.run(e.open_position("SOLUSDT", {"risk_r": 2.0}, Settings(risk_per_trade=1.5), None, exit_mode="cross"))
    assert seen["risk"] == 3.0
    asyncio.run(e.open_position("SOLUSDT", {}, Settings(risk_per_trade=1.5), None))
    assert seen["risk"] == 1.5


def test_candle_only_by_source():
    e = _lab()
    assert e.is_candle_only(Settings(c2_entry_source="live")) is False
    assert e.is_candle_only(Settings(c2_entry_source="closed")) is False  # exits are always live
    e.simple_cross = False
    assert e.is_candle_only(Settings(c2_entry_source="live")) is True


def test_live_scan_reverses_and_opens():
    # open long, live forming candle crosses down → close the long, open the short
    e = _lab(positions=[{"_id": "p1", "symbol": "SOLUSDT", "strategy": strategies.EMA_TEST, "side": "long"}])
    df = _df([101, 101, 99], [100, 100, 100])
    s = Settings(c2_entry_source="live", c2_size_usdt=100)
    sig, _ = asyncio.run(e._c2_scan_symbol("SOLUSDT", df, s, False, {"SOLUSDT"}))
    assert e.closed == [strategies.EXIT_REASON] and sig["side"] == "short" and e.handled and e.handled[0]["sl"] > 100
    assert ("EXIT_CLOSED_CANDLE",) not in e.logs  # closed-candle exits only on candle-close scans


def test_closed_mode_uses_last_closed_candle():
    e = _lab()
    df = _df([99, 101, 101], [100, 100, 100])  # cross on the closed candle (index 1); forming candle irrelevant
    sig, _ = asyncio.run(e._c2_scan_symbol("SOLUSDT", df, Settings(c2_entry_source="closed"), True, {"SOLUSDT"}))
    assert sig["side"] == "long" and ("EXIT_CLOSED_CANDLE",) not in e.logs  # old closed-candle exits are gone
    e = _lab()
    df = _df([99, 99, 101], [100, 100, 100])  # only the live candle crossed: closed mode waits
    assert asyncio.run(e._c2_scan_symbol("SOLUSDT", df, Settings(c2_entry_source="closed"), True, {"SOLUSDT"}))[0] is None


def test_other_labs_unchanged():
    from deps import LABS
    keys = {x.bot_key: x.simple_cross for x in LABS}
    assert keys == {"lab": False, "lab4h": False, "cripto2": True}


@pytest.fixture(scope="module")
def h():
    t = requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def test_settings_roundtrip(h):
    s = requests.get(f"{API}/api/cripto2/settings", headers=h).json()
    assert s["c2_entry_source"] == "live" and s["c2_sl_r"] == 1.0 and s["c2_size_usdt"] == 100.0
    assert requests.get(f"{API}/api/cripto2/meta", headers=h).json()["simple_cross"] is True
    assert requests.get(f"{API}/api/lab/meta", headers=h).json()["simple_cross"] is False
    assert requests.put(f"{API}/api/cripto2/settings", json={"c2_entry_source": "closed", "c2_sl_r": 2, "c2_size_usdt": 250}, headers=h).status_code == 200
    s = requests.get(f"{API}/api/cripto2/settings", headers=h).json()
    assert (s["c2_entry_source"], s["c2_sl_r"], s["c2_size_usdt"]) == ("closed", 2.0, 250.0)
    for bad in ({"c2_entry_source": "x"}, {"c2_sl_r": 0}, {"c2_size_usdt": 1}):
        assert requests.put(f"{API}/api/cripto2/settings", json=bad, headers=h).status_code == 422
    requests.put(f"{API}/api/cripto2/settings", json={"c2_entry_source": "live", "c2_sl_r": 1, "c2_size_usdt": 100}, headers=h)


def _bt_frame():
    import math
    n = 400
    closes = [100 + 8 * math.sin(i / 9) for i in range(n)]
    return build_df([[i * 300_000, c, c + 0.4, c - 0.4, c, 10] for i, c in enumerate(closes)])


def test_backtest_simple_entries_fixed_size_and_sl_r():
    import backtest
    from risk import trade_rules
    df = _bt_frame()
    sigs = backtest.simple_cross_signals(df)
    assert sigs and all(strategies.simple_cross(df, i)["side"] == s["side"] for i, s in sigs.items())
    classic = backtest.scan_signals(df, strategies.EMA_TEST, None)
    assert len(sigs) >= len(classic)  # no colour / ADX filters
    res = backtest.simulate(df, sigs, 1.0, 3, trade_rules(Settings()), 1000.0, None, close_exit_ema=True, ema_exits=True, fixed=(200.0, 1.0))
    assert res["total_trades"] > 0
    for t in res["trades"]:
        assert t["qty"] * t["entry"] == pytest.approx(200.0, rel=1e-6)  # fixed notional
        if t["reason"] == "SL":
            assert t["r"] == pytest.approx(-1.0, abs=0.15)  # stop = 1R (+ fees)


def test_backtest_sl_r_scales_stop():
    import backtest
    sig = {"side": "short", "price": 50.0}
    sl1, _ = backtest._fixed_levels(sig, 1000, 1.0, 3, None, 200.0, 1.0)
    sl2, _ = backtest._fixed_levels(sig, 1000, 1.0, 3, None, 200.0, 2.0)
    assert (sl1 - 50) * 4 == pytest.approx(10.0) and (sl2 - 50) == pytest.approx(2 * (sl1 - 50))
    assert backtest._fixed_levels({"side": "long", "price": 50.0}, 1000, 5, 3, None, 5.0, 10) == (None, None)
    assert backtest._fixed_levels(sig, 10, 1.0, 3, None, 200.0, 1.0) == (None, None)  # not enough margin


def test_backtest_endpoint_uses_cripto2_rules(h):
    r = requests.post(f"{API}/api/cripto2/backtest", json={"symbol": "SOLUSDT", "timeframe": "1h", "risk_per_trade": 1, "leverage": 3}, headers=h)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["params"]["entry"] == "cruce nuevo EMA9/21" and d["params"]["size_usdt"] == 100 and d["params"]["sl_r"] == 1
    for t in d["trades"]:
        assert 90 <= t["qty"] * t["entry"] <= 100.0001  # fixed 100 USDT, rounded down to Bybit's lot
    lab_d = requests.post(f"{API}/api/lab/backtest", json={"symbol": "BTCUSDT", "timeframe": "1h", "risk_per_trade": 1, "leverage": 3}, headers=h).json()
    assert "entry" not in (lab_d.get("params") or {})



def _pos(side):
    return [{"_id": "p1", "symbol": "SOLUSDT", "strategy": strategies.EMA_TEST, "side": side}]


@pytest.mark.parametrize("side,e9,closes", [
    ("long", [101.0, 101.0, 100.9], True),     # EMA9 falls 0.1 ATR > 0.05 → close
    ("long", [101.0, 101.0, 100.97], False),   # falls 0.03 < 0.05
    ("long", [101.0, 101.0, 101.0], False),    # flat
    ("long", [101.0, 101.0, 101.3], False),    # rising
    ("short", [99.0, 99.0, 99.1], True),
    ("short", [99.0, 99.0, 98.8], False),
])
def test_slope_exit(side, e9, closes):
    e = _lab(positions=_pos(side))
    asyncio.run(e._c2_scan_symbol("SOLUSDT", _df(e9, [100, 100, 100]), Settings(c2_slope_min_atr=0.05), False, set()))
    assert e.closed == ([strategies.SLOPE_REASON] if closes else [])


def test_slope_zero_means_any_slope():
    e = _lab(positions=_pos("long"))
    asyncio.run(e._c2_scan_symbol("SOLUSDT", _df([101.0, 101.0, 100.99], [100, 100, 100]), Settings(c2_slope_min_atr=0), False, set()))
    assert e.closed == [strategies.SLOPE_REASON]


def test_cross_exit_live_and_manual_untouched():
    e = _lab(positions=_pos("short") + [{"_id": "m1", "symbol": "SOLUSDT", "strategy": "manual", "side": "long"}])
    asyncio.run(e._c2_scan_symbol("SOLUSDT", _df([99.0, 99.0, 100.5], [100, 100, 100]), Settings(), False, set()))
    assert e.closed == [strategies.EXIT_REASON]  # the manual long (EMA9 falling would not matter) is never touched


def test_paper_monitor_only_stop():
    import ema27_touch
    from models import Position
    e = _lab()
    e.simple_cross = True
    e.db = SimpleNamespace(positions=SimpleNamespace(update_one=lambda *a, **k: _noop()))
    p = Position(id="6b13097c2fd53845941fdef8", symbol="SOLUSDT", side="long", strategy=strategies.EMA_TEST, entry_price=100, qty=1, leverage=3, margin=33,
                 sl=95, tp=110, initial_sl=95, atr=1, exit_mode="cross", fees=0.0, mark_price=100.0)
    called = []

    async def apply(*a, **k):
        called.append(1)
        return False
    orig = ema27_touch.apply
    ema27_touch.apply = apply
    try:
        from risk import trade_rules
        asyncio.run(e._manage_paper_position(p, 103.0, trade_rules(Settings(ema_partial_on=True, ema27_touch_close_on=True))))
        assert not called and not e.closed
        asyncio.run(e._manage_paper_position(p, 94.0, trade_rules(Settings())))
        assert e.closed == ["SL"]
    finally:
        ema27_touch.apply = orig


async def _noop():
    return None


def test_backtest_c2_exits():
    import backtest
    from risk import trade_rules
    df = _bt_frame()
    res = backtest.simulate(df, backtest.simple_cross_signals(df), 1.0, 3, trade_rules(Settings(ema_partial_on=True, ema_trail_on=True)), 1000.0, None,
                            fixed=(200.0, 1.0), c2_slope=0.05)
    reasons = {t["reason"] for t in res["trades"]}
    assert reasons <= {"SL", strategies.EXIT_REASON, strategies.SLOPE_REASON, "FIN"} and strategies.SLOPE_REASON in reasons
    assert not any(t["partial"] for t in res["trades"])



def test_risk_uses_capital_not_equity_everywhere():
    import inspect
    import engine
    import fx.engine_positions as fep
    import fx.shadow as fsh
    src = inspect.getsource(engine.TradingEngine.open_position) + inspect.getsource(engine.TradingEngine.live_size)
    assert 'position_size(s["balance"]' in src and 'capital = w["wallet_balance"] or w["equity"]' in src and 'position_size(s["equity"]' not in src
    fsrc = inspect.getsource(fep)
    assert 'risk.position_size(s["balance"]' in fsrc and 'capital = float(info.get("balance") or info["equity"])' in fsrc
    assert 'risk.position_size(info["equity"]' not in fsrc and 'risk.position_size(s["equity"]' not in fsrc
    assert 'acc["balance"] * fxr' in inspect.getsource(fsh)


class _PosCol:
    def __init__(self):
        self.sets = []

    async def update_one(self, q, u):
        self.sets.append(u["$set"])


def _c2_paper(monkeypatch):
    import maintenance
    e = _lab()
    e.db = SimpleNamespace(positions=_PosCol(), account=SimpleNamespace(update_one=lambda *a, **k: _noop()))
    e.tg = lambda *a, **k: _noop()

    async def claim(db, oid):
        return True
    monkeypatch.setattr(maintenance, "claim_partial", claim)
    return e


def _c2_pos(**kw):
    from models import Position
    base = dict(id="6b13097c2fd53845941fdef8", symbol="SOLUSDT", side="long", strategy=strategies.EMA_TEST, entry_price=100, qty=10, leverage=3, margin=333,
                sl=96, tp=108, initial_sl=96, atr=0.5, exit_mode="cross", fees=0.0, mark_price=100.0, r_dist=2.0)  # SL at 2R → 1R = 2.0
    return Position(**{**base, **kw})


def test_c2_partial_at_n_r(monkeypatch):
    from risk import trade_rules
    e = _c2_paper(monkeypatch)
    rules = trade_rules(Settings(c2_partial_on=True, c2_partial_r=1.5, c2_partial_pct=50))
    asyncio.run(e._manage_paper_position(_c2_pos(), 102.9, rules))   # +1.45R: not yet
    assert not any("partial_done" in s for s in e.db.positions.sets)
    asyncio.run(e._manage_paper_position(_c2_pos(), 103.0, rules))   # +1.5R
    s = e.db.positions.sets[-1]
    assert s["partial_done"] and s["qty"] == pytest.approx(5) and any("1.5R" in a[1] for a in e.logs)


def test_c2_breakeven_and_trailing_in_r(monkeypatch):
    from risk import trade_rules
    e = _c2_paper(monkeypatch)
    asyncio.run(e._manage_paper_position(_c2_pos(), 102.0, trade_rules(Settings(c2_be_on=True, c2_be_r=1.0))))  # +1R → stop to entry (+fees)
    assert e.db.positions.sets[-1]["sl"] == pytest.approx(e._ema_be(_c2_pos())) and e.db.positions.sets[-1]["breakeven"]
    e = _c2_paper(monkeypatch)
    asyncio.run(e._manage_paper_position(_c2_pos(), 105.0, trade_rules(Settings(c2_trail_on=True, c2_trail_r=1.5))))  # stop = 105 − 1.5×2
    assert e.db.positions.sets[-1]["sl"] == pytest.approx(102.0)
    e = _c2_paper(monkeypatch)
    asyncio.run(e._manage_paper_position(_c2_pos(), 105.0, trade_rules(Settings(ema_trail_on=True, ema_partial_on=True, ema_be_on=True))))  # Lab ATR exits ignored
    assert "sl" not in e.db.positions.sets[-1] and "partial_done" not in e.db.positions.sets[-1]


def test_c2_r_dist_fallback():
    e = _lab()
    from risk import trade_rules
    rules, unit, u = e._exit_unit(_c2_pos(r_dist=None), trade_rules(Settings(c2_sl_r=2.0)))
    assert unit == pytest.approx(2.0) and u == "R"
    e.simple_cross = False
    assert e._exit_unit(_c2_pos(), {})[1:] == (0.5, "×ATR")


def test_open_position_stores_r_dist(monkeypatch):
    from models import Position
    sets = []

    async def sup(self, symbol, sig, settings, signal_id, **kw):
        return _c2_pos(r_dist=None)
    monkeypatch.setattr(lab.TradingEngine, "open_position", sup)
    e = _lab()

    async def upd(q, u):
        sets.append(u["$set"])
    e.db = SimpleNamespace(positions=SimpleNamespace(update_one=upd))
    pos = asyncio.run(e.open_position("SOLUSDT", {"risk_r": 2.0, "price": 100.0, "sl": 96.0}, Settings(), None, exit_mode="cross"))
    assert isinstance(pos, Position) and pos.r_dist == pytest.approx(2.0) and sets == [{"r_dist": 2.0}]


def test_backtest_c2_partial_in_r():
    import backtest
    from risk import trade_rules
    df = _bt_frame()
    res = backtest.simulate(df, backtest.simple_cross_signals(df), 1.0, 3, trade_rules(Settings(c2_partial_on=True, c2_partial_r=0.5, c2_trail_on=True, c2_trail_r=1.0)),
                            1000.0, None, fixed=(200.0, 1.0), c2_slope=2.0)
    assert any(t["partial"] for t in res["trades"])


def _aged_pos(side, minutes):
    from datetime import datetime, timedelta, timezone
    return [{"_id": "p1", "symbol": "SOLUSDT", "strategy": strategies.EMA_TEST, "side": side,
             "opened_at": (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()}]


@pytest.mark.parametrize("age,delay,closes", [(2, 5, False), (6, 5, True), (0.5, 0, True)])
def test_cross_exit_waits_delay(age, delay, closes):
    e = _lab(positions=_aged_pos("short", age))
    e._c2_waits = set()
    asyncio.run(e._c2_scan_symbol("SOLUSDT", _df([99.0, 99.0, 100.5], [100, 100, 100]), Settings(c2_cross_delay_min=delay, c2_slope_min_atr=2), False, set()))
    assert e.closed == ([strategies.EXIT_REASON] if closes else [])
    if not closes:
        assert any("ignorado" in a[1] for a in e.logs)


def test_delay_does_not_hold_slope_exit():
    e = _lab(positions=_aged_pos("long", 1))
    e._c2_waits = set()
    asyncio.run(e._c2_scan_symbol("SOLUSDT", _df([101.0, 101.0, 100.9], [100, 100, 100]), Settings(c2_cross_delay_min=30), False, set()))
    assert e.closed == [strategies.SLOPE_REASON]


def test_backtest_cross_delay():
    import backtest
    from risk import trade_rules
    df = _bt_frame()
    sigs = backtest.simple_cross_signals(df)
    base = backtest.simulate(df, sigs, 1.0, 3, trade_rules(Settings()), 1000.0, None, fixed=(200.0, 1.0), c2_slope=2.0)
    slow = backtest.simulate(df, sigs, 1.0, 3, trade_rules(Settings()), 1000.0, None, fixed=(200.0, 1.0), c2_slope=2.0, c2_delay_ms=10 ** 12)
    assert any(t["reason"] == strategies.EXIT_REASON for t in base["trades"])
    assert not any(t["reason"] == strategies.EXIT_REASON for t in slow["trades"])


def test_cross_delay_setting_roundtrip(h):
    assert requests.get(f"{API}/api/cripto2/settings", headers=h).json()["c2_cross_delay_min"] == 0
    assert requests.put(f"{API}/api/cripto2/settings", json={"c2_cross_delay_min": 15}, headers=h).status_code == 200
    assert requests.get(f"{API}/api/cripto2/settings", headers=h).json()["c2_cross_delay_min"] == 15
    assert requests.put(f"{API}/api/cripto2/settings", json={"c2_cross_delay_min": -1}, headers=h).status_code == 422
    requests.put(f"{API}/api/cripto2/settings", json={"c2_cross_delay_min": 0}, headers=h)
