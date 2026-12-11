"""Iter142 — Crypto-only audit fixes (Bybit)."""
import math
import time
import types
import pandas as pd
import pytest

import funnel
import market as market_mod
from engine import TradingEngine
from indicators import build_df
from models import Settings, SettingsUpdate
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours
from tests.test_iter107_range_edge import _EDGE_SUPPLY, _EDGE_DEMAND, _patch_metrics, _mtf_factory, _stage1_factory, _stage2_recorder

_REAL_RR_BLOCK = funnel.rr_block


def _klines(n: int, step_sec: int = 86400, start_price: float = 100.0, delta: float = 0.5) -> list:
    now_ms = int(time.time() // step_sec * step_sec) * 1000
    rows = []
    for k in range(n):
        ts = now_ms - (n - 1 - k) * step_sec * 1000
        c = max(1.0, start_price + k * delta)
        o = max(1.0, c - delta * 0.4)
        hi = max(o, c) + 0.5
        lo = max(0.5, min(o, c) - 0.5)
        rows.append([ts, o, hi, lo, c, 1000.0])
    return rows


# (1) range_trading_enabled = False by default
class TestRangeTradingDisabled:
    def test_settings_default_and_update(self):
        assert Settings().range_trading_enabled is False
        assert Settings(range_trading_enabled=True).range_trading_enabled is True
        assert SettingsUpdate().range_trading_enabled is None
        assert SettingsUpdate(range_trading_enabled=True).range_trading_enabled is True
        assert SettingsUpdate(range_trading_enabled=False).range_trading_enabled is False

    @pytest.mark.asyncio
    async def test_low_adx_range_edge_discarded_in_stage0_by_default(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        s = _settings(symbols=["BTCUSDT"])
        assert s.range_trading_enabled is False
        _patch_metrics(monkeypatch, {"BTCUSDT": _EDGE_SUPPLY})
        monkeypatch.setattr(funnel, "_mtf", _mtf_factory("MIXTA", "MIXTA"))
        s1_calls, s2_calls = [], []

        async def fake_s1(*a, **kw):
            s1_calls.append(1)
            return {"candidates": [{"symbol": "BTCUSDT", "side": "short", "reason": "r"}], "model": "fast", "ms": 1}

        monkeypatch.setattr(funnel, "stage1", fake_s1)
        monkeypatch.setattr(funnel, "stage2", _stage2_recorder(s2_calls))

        await funnel.run(eng, s)
        assert s1_calls == [] and s2_calls == []
        assert eng.analysis["BTCUSDT"]["funnel"]["state"] == "DESCARTADO"
        assert "ADX" in eng.analysis["BTCUSDT"]["funnel"]["text"]

    @pytest.mark.asyncio
    async def test_choppy_regime_never_forces_range_rr_when_disabled(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        real_metrics = funnel.metrics

        def fake_metrics(df, i, has_volume, price, rich=False):
            m = real_metrics(df, i, has_volume, price, rich)
            a, px = m["atr"], m["price"]
            m.update(adx=22.0, activity=1.5, rsi=52.0, dist_ema20_atr=0.2,
                     fast_cross="ALCISTA", turn=None, regime="RANGO / CHOPPY",
                     supply={"low": px + 20 * a, "high": px + 21 * a, "touches": 2, "dist_atr": 20.0},
                     demand={"low": px - 21 * a, "high": px - 20 * a, "touches": 2, "dist_atr": 20.0},
                     swing_high=px + 20 * a, swing_low=px - 20 * a)
            return m

        monkeypatch.setattr(funnel, "metrics", fake_metrics)
        monkeypatch.setattr(funnel, "_mtf", _mtf_factory("ALCISTA", "ALCISTA"))
        monkeypatch.setattr(funnel, "stage1", _stage1_factory([{"symbol": "BTCUSDT", "side": "long", "reason": "impulso"}]))

        async def fake_s2(kind, symbol, tf, cand, m, *a, **kw):
            return {"decision": "BUY", "confidence": 80, "sl": m["price"] - 1.5 * m["atr"], "tp": None,
                    "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}

        monkeypatch.setattr(funnel, "stage2", fake_s2)

        found = await funnel.run(eng, _settings(symbols=["BTCUSDT"], atr_levels_enabled=False, range_trading_enabled=False))
        assert found == 1 and len(eng.db.signals.docs) == 1
        sig = eng.db.signals.docs[0]
        assert sig["context"]["funnel"]["rr_target"] == funnel.TREND_RR
        assert sig["context"]["funnel"]["range_trade"] is False
        assert (sig["tp"] - sig["price"]) == pytest.approx(funnel.TREND_RR * (sig["price"] - sig["sl"]), rel=1e-4)

    @pytest.mark.asyncio
    async def test_choppy_regime_adapts_to_1_5_when_zone_blocks_2_to_1(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        real_metrics = funnel.metrics

        def fake_metrics(df, i, has_volume, price, rich=False):
            m = real_metrics(df, i, has_volume, price, rich)
            a, px = m["atr"], m["price"]
            m.update(adx=22.0, activity=1.5, rsi=52.0, dist_ema20_atr=0.2,
                     fast_cross="ALCISTA", turn=None, regime="RANGO / CHOPPY",
                     supply={"low": px + 0.70 * a, "high": px + 0.90 * a, "touches": 2, "dist_atr": 0.70},
                     demand={"low": px - 10 * a, "high": px - 9 * a, "touches": 2, "dist_atr": 9.0},
                     swing_high=px + 10 * a, swing_low=px - 10 * a)
            return m

        monkeypatch.setattr(funnel, "rr_block", _REAL_RR_BLOCK)
        monkeypatch.setattr(funnel, "metrics", fake_metrics)
        monkeypatch.setattr(funnel, "_mtf", _mtf_factory("ALCISTA", "ALCISTA"))
        monkeypatch.setattr(funnel, "stage1", _stage1_factory([{"symbol": "BTCUSDT", "side": "long", "reason": "impulso"}]))

        async def fake_s2(kind, symbol, tf, cand, m, *a, **kw):
            return {"decision": "BUY", "confidence": 80, "sl": None, "tp": None,
                    "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}

        monkeypatch.setattr(funnel, "stage2", fake_s2)

        found = await funnel.run(eng, _settings(symbols=["BTCUSDT"], atr_levels_enabled=True, atr_sl_mult=2.0, range_trading_enabled=False))
        assert found == 1 and len(eng.db.signals.docs) == 1
        sig = eng.db.signals.docs[0]
        assert sig["context"]["funnel"]["rr_target"] == funnel.ADAPTED_RR
        assert sig["context"]["funnel"]["range_trade"] is False

    @pytest.mark.asyncio
    async def test_range_trading_enabled_true_still_allows_range_edge(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=True, funnel_rich=True)
        s = _settings(symbols=["ETHUSDT"], range_trading_enabled=True)
        _patch_metrics(monkeypatch, {"ETHUSDT": _EDGE_DEMAND})
        monkeypatch.setattr(funnel, "_mtf", _mtf_factory("MIXTA", "MIXTA"))
        monkeypatch.setattr(funnel, "stage1", _stage1_factory([{"symbol": "ETHUSDT", "side": "long", "reason": "borde"}]))
        s2_calls = []
        monkeypatch.setattr(funnel, "stage2", _stage2_recorder(s2_calls))
        await funnel.run(eng, s)
        assert len(s2_calls) == 1 and s2_calls[0]["cand"].get("range_edge") == "EXTREMO_DEMANDA"


# (2) zones(): discard broken pivots on close & never cross price (0.00 ATR)
class TestVirginZones:
    def _base_df(self, n: int = 80, base: float = 100.0) -> pd.DataFrame:
        return pd.DataFrame({"open": [base] * n, "high": [base + 0.2] * n, "low": [base - 0.2] * n, "close": [base] * n})

    def test_broken_swing_low_discarded_virgin_kept(self):
        atr = 1.0
        df = self._base_df(80, 100.0)
        df.loc[20, ["low", "close"]] = [95.0, 95.4]
        df.loc[35, ["low", "close"]] = [94.4, 94.5]   # pierced on close (< 95.0 - 0.25)
        df.loc[55, ["low", "close"]] = [92.0, 92.5]   # virgin demand
        # Subsequent candle dips with wick to 91.85 and closes at 91.85 (>= 92.0 - 0.25 = 91.75) → j=55 stays virgin
        df.loc[66, ["low", "close"]] = [91.85, 91.85]
        z = funnel.zones(df, 78, atr, price=99.0, k=5)
        assert z["demand"] is not None
        assert z["demand"]["low"] == 91.85 and z["demand"]["high"] == 92.0 and z["demand"]["touches"] == 2
        # Broken old pivot at 95.0 MUST NOT be returned (distance would have been 4.0 ATR instead of 7.0 ATR)
        assert z["demand"]["dist_atr"] == pytest.approx(7.0, abs=0.01)

    def test_broken_swing_high_discarded_virgin_kept(self):
        atr = 1.0
        df = self._base_df(80, 100.0)
        df.loc[20, ["high", "close"]] = [105.0, 104.6]
        df.loc[35, ["high", "close"]] = [105.6, 105.5]  # pierced on close (> 105.0 + 0.25)
        df.loc[55, ["high", "close"]] = [108.0, 107.6]  # virgin supply
        z = funnel.zones(df, 78, atr, price=101.0, k=5)
        assert z["supply"] is not None
        assert z["supply"]["low"] == 108.0 and z["supply"]["high"] == 108.0
        assert z["supply"]["dist_atr"] == pytest.approx(7.0, abs=0.01)

    def test_nearest_touches_never_cross_price_no_zero_atr(self):
        atr = 1.0
        df = self._base_df(80, 101.0)
        df.loc[25, ["low", "close"]] = [99.8, 100.5]
        df.loc[50, ["low", "close"]] = [100.15, 100.6]
        df.loc[51:, ["low", "close"]] = [100.2, 100.3]
        z = funnel.zones(df, 78, atr, price=100.0, k=5)
        assert z["demand"] is not None and z["demand"]["high"] < 100.0
        assert z["demand"]["touches"] == 1 and z["demand"]["dist_atr"] == pytest.approx(0.2, abs=0.01)

        df2 = self._base_df(80, 99.0)
        df2.loc[25, ["high", "close"]] = [100.2, 99.5]
        df2.loc[50, ["high", "close"]] = [99.85, 99.4]
        df2.loc[51:, ["high", "close"]] = [99.8, 99.7]
        z2 = funnel.zones(df2, 78, atr, price=100.0, k=5)
        assert z2["supply"] is not None and z2["supply"]["low"] > 100.0
        assert z2["supply"]["touches"] == 1 and z2["supply"]["dist_atr"] == pytest.approx(0.2, abs=0.01)


# (3) Bitget limit<=200 + MTF TTL/stale 4h + 1d pairs with <200 (>=55) candles
class TestMarketAndMtfReliability:
    @pytest.mark.asyncio
    async def test_bitget_fetch_klines_caps_limit_at_200(self):
        md = market_mod.MarketData()
        md.provider = "bitget"
        seen = []

        async def fake_bitget(path, params):
            seen.append((path, dict(params)))
            return [[1700000000000 + i * 3600000, "100", "101", "99", "100.5", "50"] for i in range(params["limit"])]

        md._bitget = fake_bitget
        await md.fetch_klines("BTCUSDT", "1d", limit=250)
        await md.fetch_klines("ETHUSDT", "1h", limit=300)
        await md.fetch_klines("SOLUSDT", "4h", limit=120)
        assert [p["limit"] for _, p in seen] == [200, 200, 120]

    def test_mtf_ttl_and_stale_constants(self):
        assert funnel.MTF_TTL["1d"] == 3600
        assert funnel.MTF_TTL["4h"] == 900
        assert funnel.MTF_STALE_SEC == 14400

    @pytest.mark.asyncio
    async def test_mtf_stale_fallback_up_to_4h(self):
        df = build_df(_klines(220, step_sec=86400))

        class _Eng:
            funnel_tfs = ("1d", "4h")

            def __init__(self, age):
                self.funnel_mtf_cache = {("BTCUSDT", tf): (time.time() - age, df) for tf in self.funnel_tfs}

            async def funnel_frame(self, symbol, tf, limit=250):
                raise RuntimeError("network error")

        out = await funnel._mtf(_Eng(age=10000), "BTCUSDT", 150.0)
        assert set(out) == {"1d", "4h"}
        with pytest.raises(RuntimeError):
            await funnel._mtf(_Eng(age=15000), "BTCUSDT", 150.0)

    def test_htf_1d_under_200_bars_uses_ema20_ema50(self):
        up_df = build_df(_klines(80, step_sec=86400, start_price=50.0, delta=1.0))
        up_df["ema200"] = 9999.0
        assert funnel._htf(up_df, "1d")["trend"] == "ALCISTA"

        down_df = build_df(_klines(80, step_sec=86400, start_price=200.0, delta=-1.0))
        down_df["ema200"] = 1.0
        assert funnel._htf(down_df, "1d")["trend"] == "BAJISTA"

        mix_df = up_df.copy()
        idx = funnel.closed_index(mix_df, "1d")
        mix_df.loc[idx, "close"], mix_df.loc[idx, "ema50"], mix_df.loc[idx, "ema20"] = 120.0, 100.0, 95.0
        assert funnel._htf(mix_df, "1d")["trend"] == "MIXTA"

        full_df = build_df(_klines(220, step_sec=86400, start_price=50.0, delta=0.5))
        full_df["ema200"] = math.nan
        h_nan = funnel._htf(full_df, "1d")
        assert h_nan["trend"] == "ALCISTA" and h_nan["ema200"] is None

    @pytest.mark.asyncio
    async def test_engine_funnel_frame_accepts_55_to_199_daily_bars(self):
        eng = TradingEngine.__new__(TradingEngine)
        rows_80 = _klines(80, step_sec=86400, start_price=20.0, delta=0.4)
        rows_30 = _klines(30, step_sec=86400, start_price=20.0, delta=0.4)

        class _Mkt:
            def __init__(self, rows):
                self.rows = rows

            async def fetch_klines(self, symbol, tf, limit=300, cache_sec=8):
                return self.rows

        eng.market = _Mkt(rows_80)
        df, hv = await eng.funnel_frame("HYPEUSDT", "1d", 250)
        assert hv is True and len(df) == 80
        assert funnel._htf(df, "1d")["trend"] == "ALCISTA"

        eng.market = _Mkt(rows_30)
        with pytest.raises(RuntimeError, match="pocas velas"):
            await eng.funnel_frame("NEWUSDT", "1d", 250)


# (4) Breakeven positions free directional slot in max_same_side_positions
class _FakeCursor:
    def __init__(self, docs, proj):
        self.docs, self.proj = docs, proj

    async def to_list(self, n):
        if not self.proj:
            return list(self.docs)
        keys = {k for k, v in self.proj.items() if v}
        return [{k: d[k] for k in keys if k in d} for d in self.docs]


class _FakeColl:
    def __init__(self, docs):
        self.docs = list(docs)

    def find(self, q=None, proj=None):
        q = q or {}
        out = [d for d in self.docs if all((d.get(k) != v["$ne"]) if isinstance(v, dict) and "$ne" in v else d.get(k) == v for k, v in q.items())]
        return _FakeCursor(out, proj)


def _eng_with_positions(positions, pending=()):
    e = TradingEngine.__new__(TradingEngine)
    e.live, e.bybit = False, {"down_since": None}
    e.db = types.SimpleNamespace(positions=_FakeColl(positions), pending_entries=_FakeColl(pending))
    e.logs = []

    async def log(level, text):
        e.logs.append((level, text))

    async def acc():
        return {"daily_paused": False, "daily_pnl_pct": 0.0, "balance": 500.0}

    e.log, e.account_summary = log, acc
    return e


class TestBreakevenFreesSideSlot:
    @pytest.mark.asyncio
    async def test_breakeven_position_excluded_from_same_side_cap(self):
        s = Settings(max_positions=3, max_same_side_positions=2)
        e_live = _eng_with_positions([
            {"symbol": "BTCUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False},
            {"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False},
        ])
        assert await e_live.side_exposure_block(s, "long") is not None

        e_be = _eng_with_positions([
            {"symbol": "BTCUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": True},
            {"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False},
        ])
        assert await e_be.side_exposure_block(s, "long") is None
        st = await e_be.funnel_state(s)
        assert st["block"] is None and st["free"] == 1

    @pytest.mark.asyncio
    async def test_global_max_positions_still_counts_breakeven_positions(self):
        s = Settings(max_positions=3, max_same_side_positions=2)
        e = _eng_with_positions([
            {"symbol": "BTCUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": True},
            {"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": True},
            {"symbol": "SOLUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False},
        ])
        assert await e.side_exposure_block(s, "long") is None
        st = await e.funnel_state(s)
        assert st["free"] == 0 and st["block"] and "máximo de posiciones" in st["block"]

    @pytest.mark.asyncio
    async def test_pending_maker_entries_still_count_towards_same_side_cap(self):
        s = Settings(max_positions=4, max_same_side_positions=2)
        e = _eng_with_positions(
            [
                {"symbol": "BTCUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": True},
                {"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False},
            ],
            pending=[{"symbol": "SOLUSDT", "side": "long", "strategy": "ai_funnel"}],
        )
        assert await e.side_exposure_block(s, "long") is not None
        e2 = _eng_with_positions(
            [{"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": False}],
            pending=[{"symbol": "SOLUSDT", "side": "long", "strategy": "ai_funnel", "breakeven": True}],
        )
        assert await e2.side_exposure_block(s, "long") is not None

