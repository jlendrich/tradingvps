"""Iter138 — five profitability-leak fixes of the AI funnel:
(1) range edge vetoed against the higher timeframes, (2) anti-chase RSI + MTF alignment for trend candidates,
(3) 3-candle cooldown after a Stop Loss on the same pair+side, (4) FX exposure ignores breakeven positions,
(5) late-entry check of follow-up scans measured from the live price (0.35 ATR).
"""
import sys
import inspect
from datetime import datetime, timezone, timedelta

import pytest

sys.path.insert(0, "/app/backend")

import funnel  # noqa: E402
import funnel as funnel_mod  # noqa: E402
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours  # noqa: E402
from tests.test_iter107_range_edge import (  # noqa: E402
    _patch_metrics, _mtf_factory, _stage1_factory, _stage2_recorder, _EDGE_DEMAND, _EDGE_SUPPLY,
)
from tests.test_iter104_fx_late_entry import _OidColl  # noqa: E402


def _mtf(top="MIXTA", mid="MIXTA", mid_adx=20):
    return {"4h": {"trend": top, "adx": 20}, "1h": {"trend": mid, "adx": mid_adx}}


# ---------- constants ----------
def test_constants():
    assert funnel.RANGE_MTF_ADX == 20
    assert (funnel.TREND_RSI_MAX, funnel.TREND_RSI_MIN) == (65.0, 36.0)
    assert funnel.SL_COOLDOWN_BARS == 3
    assert funnel.LIVE_LATE_ATR == 0.35


# ---------- (1) range_mtf_veto unit ----------
class TestRangeMtfVeto:
    @pytest.mark.parametrize("top,mid,adx,vetoed", [
        ("BAJISTA", "MIXTA", 10, True), ("BAJISTA", "ALCISTA", 30, True),
        ("MIXTA", "BAJISTA", 20, True), ("MIXTA", "BAJISTA", 19, False),
        ("MIXTA", "MIXTA", 30, False), ("ALCISTA", "ALCISTA", 40, False), ("ALCISTA", "BAJISTA", 25, True),
    ])
    def test_demand(self, top, mid, adx, vetoed):
        why = funnel.range_mtf_veto({"range_edge": "EXTREMO_DEMANDA", "mtf": _mtf(top, mid, adx)})
        assert bool(why) is vetoed
        if vetoed:
            assert "EXTREMO_DEMANDA anulado" in why

    @pytest.mark.parametrize("top,mid,adx,vetoed", [
        ("ALCISTA", "MIXTA", 10, True), ("MIXTA", "ALCISTA", 20, True), ("MIXTA", "ALCISTA", 19, False),
        ("MIXTA", "MIXTA", 30, False), ("BAJISTA", "BAJISTA", 40, False),
    ])
    def test_supply_mirror(self, top, mid, adx, vetoed):
        why = funnel.range_mtf_veto({"range_edge": "EXTREMO_OFERTA", "mtf": _mtf(top, mid, adx)})
        assert bool(why) is vetoed
        if vetoed:
            assert "EXTREMO_OFERTA anulado" in why

    def test_no_edge_or_no_mtf(self):
        assert funnel.range_mtf_veto({"range_edge": None, "mtf": _mtf("BAJISTA")}) is None
        assert funnel.range_mtf_veto({"range_edge": "EXTREMO_DEMANDA"}) is None
        assert funnel.range_mtf_veto({"range_edge": "EXTREMO_DEMANDA", "mtf": {"4h": {"trend": "MIXTA"}, "1h": {"trend": "BAJISTA", "adx": None}}}) is None


# ---------- (1) range veto inside run ----------
class TestRangeVetoRun:
    @pytest.mark.asyncio
    async def test_range_only_pair_dropped_at_stage0(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        _patch_metrics(monkeypatch, {"ETHUSDT": _EDGE_DEMAND})   # ADX 12 → trend_gate fails, only the range path
        monkeypatch.setattr(funnel_mod, "_mtf", _mtf_factory("BAJISTA", "MIXTA"))
        n = {"s1": 0}

        async def s1(*a, **k):
            n["s1"] += 1
            return {"candidates": [], "model": "fast", "ms": 1}
        monkeypatch.setattr(funnel_mod, "stage1", s1)
        await funnel_mod.run(eng, _settings(symbols=["ETHUSDT"], range_trading_enabled=True))
        assert n["s1"] == 0
        assert eng.analysis["ETHUSDT"]["funnel"]["state"] == "DESCARTADO" and "anulado" in eng.analysis["ETHUSDT"]["funnel"]["text"]
        assert any(lv == "FILTER" and "anulado" in t for lv, t in eng.logs)

    @pytest.mark.asyncio
    async def test_mid_tf_adx19_keeps_range_path(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        _patch_metrics(monkeypatch, {"ETHUSDT": _EDGE_DEMAND})
        monkeypatch.setattr(funnel_mod, "_mtf", _mtf_factory("MIXTA", "BAJISTA", 19))
        monkeypatch.setattr(funnel_mod, "stage1", _stage1_factory([{"symbol": "ETHUSDT", "side": "long", "reason": "demanda"}]))
        calls = []
        monkeypatch.setattr(funnel_mod, "stage2", _stage2_recorder(calls))
        await funnel_mod.run(eng, _settings(symbols=["ETHUSDT"], range_trading_enabled=True))
        assert len(calls) == 1 and calls[0]["cand"].get("range_edge") == "EXTREMO_DEMANDA"   # range candidates exempt from the MTF lock

    @pytest.mark.asyncio
    async def test_trend_gate_pair_continues_without_edge(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        cfg = {**_EDGE_DEMAND, "adx": 25, "activity": 1.5, "regime": "RANGO / CHOPPY"}   # passes trend_gate and is tagged as range edge
        _patch_metrics(monkeypatch, {"ETHUSDT": cfg})
        monkeypatch.setattr(funnel_mod, "_mtf", _mtf_factory("BAJISTA", "ALCISTA", 25))
        monkeypatch.setattr(funnel_mod, "stage1", _stage1_factory([{"symbol": "ETHUSDT", "side": "long", "reason": "x"}]))
        calls = []
        monkeypatch.setattr(funnel_mod, "stage2", _stage2_recorder(calls))
        await funnel_mod.run(eng, _settings(symbols=["ETHUSDT"]))
        assert len(calls) == 1, eng.logs
        assert calls[0]["cand"].get("range_edge") is None and calls[0]["m_range_edge"] is None


# ---------- (2) trend_entry_block unit ----------
def _tm(rsi=50, mtf=None, turn=None):
    m = {"rsi": rsi, "turn": turn}
    if mtf:
        m["mtf"] = mtf
    return m


class TestTrendEntryBlock:
    def test_rsi_long(self):
        assert "compra tardía con RSI > 65" in funnel.trend_entry_block(_tm(65.1), {"side": "long"}, None)
        assert funnel.trend_entry_block(_tm(65.0), {"side": "long"}, None) is None

    def test_rsi_short(self):
        assert "venta tardía con RSI < 36" in funnel.trend_entry_block(_tm(35.9), {"side": "short"}, None)
        assert funnel.trend_entry_block(_tm(36.0), {"side": "short"}, None) is None

    def test_range_edge_exempt(self):
        assert funnel.trend_entry_block(_tm(80, _mtf("BAJISTA", "BAJISTA")), {"side": "long", "range_edge": "EXTREMO_DEMANDA"}, None) is None

    @pytest.mark.parametrize("side,top,mid", [("long", "MIXTA", "MIXTA"), ("long", "BAJISTA", "MIXTA"), ("long", "BAJISTA", "BAJISTA"),
                                              ("short", "MIXTA", "MIXTA"), ("short", "ALCISTA", "MIXTA")])
    def test_mtf_no_trend_in_favour(self, side, top, mid):
        assert "sin tendencia a favor" in funnel.trend_entry_block(_tm(50, _mtf(top, mid)), {"side": side}, None)

    @pytest.mark.parametrize("side,top,mid", [("long", "ALCISTA", "MIXTA"), ("long", "BAJISTA", "ALCISTA"),
                                              ("short", "BAJISTA", "MIXTA"), ("short", "MIXTA", "BAJISTA")])
    def test_mtf_either_tf_in_favour(self, side, top, mid):
        assert funnel.trend_entry_block(_tm(50, _mtf(top, mid)), {"side": side}, None) is None

    def test_turn_same_side_exempt(self):
        assert funnel.trend_entry_block(_tm(50, _mtf("BAJISTA", "BAJISTA"), "GIRO_ALCISTA_CONFIRMADO"), {"side": "long"}, None) is None
        assert "sin tendencia" in funnel.trend_entry_block(_tm(50, _mtf("BAJISTA", "BAJISTA"), "GIRO_BAJISTA_CONFIRMADO"), {"side": "long"}, None)

    def test_overextension_exempt(self):
        assert funnel.trend_entry_block(_tm(50, _mtf("ALCISTA", "ALCISTA")), {"side": "short"}, "techo") is None

    def test_no_mtf_engine_only_rsi(self):
        assert funnel.trend_entry_block(_tm(50), {"side": "long"}, None) is None
        assert funnel.trend_entry_block(_tm(70), {"side": "long"}, None) is not None


# ---------- (3) sl_cooldown ----------
class _Trades:
    def __init__(self, doc):
        self.doc, self.q = doc, None

    async def find_one(self, q, proj=None, sort=None):
        self.q = (q, sort)
        return self.doc


class _DB:
    def __init__(self, doc):
        self.trades = _Trades(doc)


class _E:
    def __init__(self, doc):
        self.db = _DB(doc)


def _ago(sec):
    return (datetime.now(timezone.utc) - timedelta(seconds=sec)).isoformat()


class TestSlCooldown:
    MSG = "enfriamiento tras Stop Loss reciente (espera 3 velas)"

    @pytest.mark.asyncio
    async def test_recent_same_side(self):
        e = _E({"side": "long", "closed_at": _ago(3 * 900 - 60)})
        assert await funnel.sl_cooldown(e, "BTCUSDT", "long", "15m") == self.MSG
        assert e.db.trades.q[0] == {"symbol": "BTCUSDT", "reason": "SL"} and e.db.trades.q[1] == [("closed_at", -1)]

    @pytest.mark.asyncio
    async def test_1h_uses_tf_seconds(self):
        assert await funnel.sl_cooldown(_E({"side": "short", "closed_at": _ago(2 * 3600)}), "X", "short", "1h") == self.MSG
        assert await funnel.sl_cooldown(_E({"side": "short", "closed_at": _ago(3 * 3600 + 30)}), "X", "short", "1h") is None

    @pytest.mark.asyncio
    async def test_other_side_older_or_missing(self):
        assert await funnel.sl_cooldown(_E({"side": "short", "closed_at": _ago(60)}), "X", "long", "15m") is None
        assert await funnel.sl_cooldown(_E({"side": "long", "closed_at": _ago(3 * 900 + 30)}), "X", "long", "15m") is None
        assert await funnel.sl_cooldown(_E(None), "X", "long", "15m") is None
        assert await funnel.sl_cooldown(_E({"side": "long", "closed_at": "garbage"}), "X", "long", "15m") is None

    @pytest.mark.asyncio
    async def test_engine_without_db(self):
        assert await funnel.sl_cooldown(object(), "X", "long", "15m") is None
        assert await funnel.sl_cooldown(FakeEngine(), "X", "long", "15m") is None   # FakeDB has no trades collection

    @pytest.mark.asyncio
    async def test_run_drops_candidate(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False, funnel_rich=True)
        eng.db.trades = _Trades({"side": "long", "closed_at": _ago(300)})
        monkeypatch.setattr(funnel_mod, "stage1", _stage1_factory([{"symbol": "BTCUSDT", "side": "long", "reason": "x"}]))
        calls = []
        monkeypatch.setattr(funnel_mod, "stage2", _stage2_recorder(calls))
        await funnel_mod.run(eng, _settings(symbols=["BTCUSDT"]))
        assert calls == []
        assert any(lv == "RISK" and "enfriamiento tras Stop Loss" in t for lv, t in eng.logs)
        assert eng.analysis["BTCUSDT"]["funnel"]["state"] == "DESCARTADO"

    @pytest.mark.asyncio
    async def test_run_other_side_passes(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False, funnel_rich=True)
        eng.db.trades = _Trades({"side": "short", "closed_at": _ago(300)})
        _patch_metrics(monkeypatch, {"BTCUSDT": {"fast_cross": None}})
        monkeypatch.setattr(funnel_mod, "stage1", _stage1_factory([{"symbol": "BTCUSDT", "side": "long", "reason": "x"}]))
        calls = []
        monkeypatch.setattr(funnel_mod, "stage2", _stage2_recorder(calls))
        await funnel_mod.run(eng, _settings(symbols=["BTCUSDT"]))
        assert len(calls) == 1


# ---------- (4) FX exposure ignores breakeven ----------
class TestFxExposure:
    def test_counts_ignore_breakeven(self):
        from fx import filters
        docs = [{"symbol": "EURUSD", "side": "long", "breakeven": True}, {"symbol": "GBPUSD", "side": "long", "breakeven": False},
                {"symbol": "AUDUSD", "side": "long"}]
        assert filters.exposure_counts(docs) == {"GBP": 1, "USD": -2, "AUD": 1}

    def test_block_released_by_breakeven(self):
        from fx import filters
        docs = [{"symbol": "EURUSD", "side": "long"}, {"symbol": "GBPUSD", "side": "long"}]
        assert filters.exposure_block(docs, "AUDUSD", "long", 2) is not None
        be = [{**d, "breakeven": True} for d in docs]
        assert filters.exposure_block(be, "AUDUSD", "long", 2) is None
        assert filters.exposure_block([docs[0], be[1]], "AUDUSD", "long", 2) is None

    @pytest.mark.asyncio
    async def test_blocks_projects_breakeven(self, monkeypatch):
        from fx import engine_signals
        from fx.models import FxSettings
        docs = [{"symbol": "EURUSD", "side": "long", "breakeven": True}, {"symbol": "GBPUSD", "side": "long", "breakeven": True}]
        seen = {}

        class _Pos:
            def find(self, q, proj):
                seen["proj"] = proj
                rows = [{k: v for k, v in d.items() if k in proj or k == "_id"} for d in docs]

                class _C:
                    async def to_list(self, n):
                        return rows
                return _C()

        class _Self:
            guard_kind, live = "fx", False
            db = type("D", (), {"positions": _Pos()})()

            def _pair_taken(self, *a):
                return False

            def _slot_block(self, *a):
                return None
        monkeypatch.setattr(engine_signals, "market_open", lambda *a, **k: True)
        monkeypatch.setattr(engine_signals.trade_guard, "entry_block", lambda kind, symbol: (None, None))
        monkeypatch.setattr(engine_signals.filters, "rollover_block", lambda *a, **k: None)
        acc = {"daily_paused": False}
        res = await engine_signals.SignalsMixin._blocks(_Self(), "AUDUSD", FxSettings(), acc, side="long")
        assert seen["proj"].get("breakeven") == 1
        assert res[0] is None, res
        docs[1]["breakeven"] = False
        docs[0]["breakeven"] = False
        res = await engine_signals.SignalsMixin._blocks(_Self(), "AUDUSD", FxSettings(), acc, side="long")
        assert res[1] == "EXPOSICION", res


# ---------- (5) late-entry check: live vs close reference ----------
async def _late_run(monkeypatch, ran_atr, live, ref_key):
    await _force_in_hours(monkeypatch)
    eng = FakeEngine(mtf=False, funnel_rich=True)
    eng.db.signals = _OidColl()
    eng.funnel_late_atr = 0.60
    _patch_metrics(monkeypatch, {"BTCUSDT": {"close": 99.5, "fast_cross": None}})   # close 99.5 ≠ live price 100.0 so the reference is observable
    if live:
        monkeypatch.setattr(funnel_mod, "forming_minute", lambda tf, now=None, follow=None: 10)
        monkeypatch.setattr(funnel_mod, "live_candle", lambda *a, **k: {"label": "vela en curso", "minute": 10, "price": 100.0})
    else:
        monkeypatch.setattr(funnel_mod, "forming_minute", lambda tf, now=None, follow=None: None)
    monkeypatch.setattr(funnel_mod, "stage1", _stage1_factory([{"symbol": "BTCUSDT", "side": "long", "reason": "x"}]))

    async def s2(kind, symbol, tf, cand, m, *a, **kw):
        eng.market.tickers[symbol] = {"price": m[ref_key] + ran_atr * m["atr"], "spread": 0.0}
        return {"decision": "BUY", "confidence": 80, "sl": None, "tp": None, "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}
    monkeypatch.setattr(funnel_mod, "stage2", s2)
    await funnel_mod.run(eng, _settings(symbols=["BTCUSDT"]))
    return eng


class TestLateEntry:
    @pytest.mark.asyncio
    async def test_live_036_is_late(self, monkeypatch):
        eng = await _late_run(monkeypatch, 0.36, True, "price")
        assert eng.opened == [], eng.logs
        doc = eng.db.signals.docs[0]
        assert doc["ai_decision"] == "TARDIA" and "precio analizado en vivo" in doc["note"] and "0.35" in doc["note"]

    @pytest.mark.asyncio
    async def test_live_034_opens_even_far_from_close(self, monkeypatch):
        eng = await _late_run(monkeypatch, 0.34, True, "price")   # 0.84 ATR from the close, but the live reference is the price
        assert len(eng.opened) == 1, eng.logs

    @pytest.mark.asyncio
    async def test_close_scan_uses_close_and_060(self, monkeypatch):
        eng = await _late_run(monkeypatch, 0.59, False, "close")
        assert len(eng.opened) == 1, eng.logs
        eng = await _late_run(monkeypatch, 0.61, False, "close")
        assert eng.opened == [] and eng.db.signals.docs[0]["ai_decision"] == "TARDIA" and "cierre de la vela señal" in eng.db.signals.docs[0]["note"]
        assert "0.6" in eng.db.signals.docs[0]["note"]


def test_conftest_opt_out_fixture_exists():
    import tests.conftest as c
    assert hasattr(c, "no_trend_entry_lock")
    src = inspect.getsource(funnel.run)
    assert src.index("trend_entry_block(") < src.index('get("fast_cross")')   # locks run before the EMA9/21 cross check
