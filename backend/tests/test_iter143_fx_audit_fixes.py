"""Iter143 — FX Patch #5 (HotForex + Pepperstone only; crypto untouched)."""
from datetime import datetime, timezone, timedelta
from pathlib import Path
import types
import pandas as pd
import pytest
from bson import ObjectId

import trade_guard as tg
from models import Position
from fx import funnel as fx_funnel, filters as fx_filters, risk as fx_risk
from fx.broker import HFM, PEPPERSTONE
from fx.engine import FxEngine
from fx.engine_positions import TIME_BE_MINUTES, TIME_BE_R
from fx.models import FxSettings, FxSettingsUpdate
from tests.test_iter103_bybit_hardening import FakeEngine, _force_in_hours
from tests.test_iter107_range_edge import _EDGE_SUPPLY, _stage1_factory, _stage2_recorder

_REAL_FX_RR_BLOCK = fx_funnel.rr_block


def _mtf_1d_4h(t1d="ALCISTA", t4h="ALCISTA", adx4h=22.0):
    async def _mtf(engine, symbol, price):
        return {
            "1d": {"tf": "1d", "trend": t1d, "rsi": 52.0, "adx": 24.0, "dist_ema50_atr": 0.4, "ema50": price, "ema200": price, "demand": None, "supply": None},
            "4h": {"tf": "4h", "trend": t4h, "rsi": 52.0, "adx": adx4h, "dist_ema50_atr": 0.3, "ema50": price, "ema200": price},
        }
    return _mtf


def _fx_settings(**over):
    base = dict(
        symbols=["EURUSD", "GBPUSD"],
        timeframe="1h",
        ai_min_confidence=60,
        atr_levels_enabled=True,
        atr_sl_mult=2.0,
        min_lot_max_risk=1.0,
        seasonality_bias=False,
    )
    base.update(over)
    return FxSettings(**base)


# (1) range_trading_enabled=False by default + ADX >= 18 + be_start_r=0.75 + no RANGE_RR=1.0
class TestFxRangeDisabledAndAdx:
    def test_fx_settings_defaults_and_update(self):
        s = FxSettings()
        assert s.range_trading_enabled is False
        assert s.be_start_r == 0.75
        assert FxSettingsUpdate().range_trading_enabled is None
        assert FxSettingsUpdate(range_trading_enabled=True).range_trading_enabled is True
        assert FxSettingsUpdate(range_trading_enabled=False).range_trading_enabled is False

    def test_stage0_requires_adx_18_when_range_disabled(self):
        base = {"atr": 1.0, "spread": 0.05, "activity": 1.5, "activity_kind": "volumen",
                "market_kind": "fx", "range_edge": None, "supply": None, "demand": None, "rsi": 50, "regime": None}
        why = fx_funnel.stage0({**base, "adx": 17.9}, range_enabled=False)
        assert why is not None and "ADX 17.9 < 18" in why
        assert fx_funnel.stage0({**base, "adx": 18.0}, range_enabled=False) is None
        # With range_enabled=True, legacy ADX >= 15 floor stays active
        assert fx_funnel.stage0({**base, "adx": 15.5}, range_enabled=True) is None
        assert fx_funnel.stage0({**base, "adx": 14.9}, range_enabled=True) is not None

    @pytest.mark.asyncio
    async def test_choppy_regime_uses_trend_1_6_not_range_1_0(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=True, funnel_rich=True)
        real_metrics = fx_funnel.metrics

        def fake_metrics(df, i, has_volume, price, rich=False):
            m = real_metrics(df, i, has_volume, price, rich)
            a, px = m["atr"], m["price"]
            m.update(adx=21.0, activity=1.2, rsi=52.0, dist_ema20_atr=0.2, fast_cross="ALCISTA", turn=None,
                     regime="RANGO / CHOPPY", spread=0.01 * a,
                     supply={"low": px + 20 * a, "high": px + 21 * a, "touches": 2, "dist_atr": 20.0},
                     demand={"low": px - 21 * a, "high": px - 20 * a, "touches": 2, "dist_atr": 20.0},
                     swing_high=px + 20 * a, swing_low=px - 20 * a)
            return m

        monkeypatch.setattr(fx_funnel, "metrics", fake_metrics)
        monkeypatch.setattr(fx_funnel, "_mtf", _mtf_1d_4h("ALCISTA", "ALCISTA"))
        monkeypatch.setattr(fx_funnel, "stage1", _stage1_factory([{"symbol": "GBPUSD", "side": "long", "reason": "tendencia"}]))

        async def fake_s2(kind, symbol, tf, cand, m, *a, **kw):
            return {"decision": "BUY", "confidence": 80, "sl": m["price"] - 1.5 * m["atr"], "tp": None,
                    "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}

        monkeypatch.setattr(fx_funnel, "stage2", fake_s2)
        s = _fx_settings(symbols=["GBPUSD"], atr_levels_enabled=False, range_trading_enabled=False, min_lot_max_risk=0)
        found = await fx_funnel.run(eng, s)
        assert found == 1 and len(eng.db.signals.docs) == 1
        sig = eng.db.signals.docs[0]
        assert sig["context"]["funnel"]["rr_target"] == fx_funnel.TREND_RR == 1.6
        assert sig["context"]["funnel"]["range_trade"] is False

    @pytest.mark.asyncio
    async def test_range_enabled_true_backwards_compatible(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=True, funnel_rich=True)
        real_metrics = fx_funnel.metrics

        def fake_metrics(df, i, has_volume, price, rich=False):
            m = real_metrics(df, i, has_volume, price, rich)
            m.update(**_EDGE_SUPPLY, spread=0.05)
            return m

        monkeypatch.setattr(fx_funnel, "metrics", fake_metrics)
        monkeypatch.setattr(fx_funnel, "_mtf", _mtf_1d_4h("MIXTA", "MIXTA"))
        monkeypatch.setattr(fx_funnel, "stage1", _stage1_factory([{"symbol": "GBPUSD", "side": "short", "reason": "borde"}]))
        s2_calls = []
        monkeypatch.setattr(fx_funnel, "stage2", _stage2_recorder(s2_calls))
        s = _fx_settings(symbols=["GBPUSD"], range_trading_enabled=True, min_lot_max_risk=0)
        await fx_funnel.run(eng, s)
        assert len(s2_calls) == 1 and s2_calls[0]["cand"].get("range_edge") == "EXTREMO_OFERTA"


# (2) Virgin zones() in fx/funnel.py
class TestFxVirginZones:
    def _df(self, n: int = 80, base: float = 100.0) -> pd.DataFrame:
        return pd.DataFrame({"open": [base] * n, "high": [base + 0.2] * n, "low": [base - 0.2] * n, "close": [base] * n})

    def test_broken_pivots_discarded_and_virgin_kept(self):
        atr = 1.0
        df = pd.DataFrame({"open": [100.0] * 80, "high": [100.0] * 80, "low": [100.0] * 80, "close": [100.0] * 80})
        df.loc[20, ["low", "close"]] = [95.0, 95.3]
        df.loc[35, ["low", "close"]] = [94.4, 94.6]    # closes below 95.0 - 0.25 → breaks 95.0
        df.loc[55, ["low", "close"]] = [92.0, 92.4]    # virgin demand
        df.loc[22, ["high", "close"]] = [105.0, 104.7]
        df.loc[38, ["high", "close"]] = [105.6, 105.4]  # closes above 105.0 + 0.25 → breaks 105.0
        df.loc[58, ["high", "close"]] = [108.0, 107.6]  # virgin supply
        z = fx_funnel.zones(df, 78, atr, price=100.0, k=5)
        assert z["demand"]["low"] == 92.0 and z["demand"]["dist_atr"] == pytest.approx(8.0, abs=0.01)
        assert z["supply"]["high"] == 108.0 and z["supply"]["dist_atr"] == pytest.approx(8.0, abs=0.01)

    def test_nearest_never_crosses_price_no_zero_atr(self):
        atr = 1.0
        df = self._df(80, 101.0)
        df.loc[25, ["low", "close"]] = [99.8, 100.5]
        df.loc[50, ["low", "close"]] = [100.15, 100.6]
        df.loc[51:, ["low", "close"]] = [100.2, 100.3]
        z = fx_funnel.zones(df, 78, atr, price=100.0, k=5)
        assert z["demand"] is not None and z["demand"]["high"] < 100.0 and z["demand"]["dist_atr"] > 0

        df2 = self._df(80, 99.0)
        df2.loc[25, ["high", "close"]] = [100.2, 99.5]
        df2.loc[50, ["high", "close"]] = [99.85, 99.4]
        df2.loc[51:, ["high", "close"]] = [99.8, 99.7]
        z2 = fx_funnel.zones(df2, 78, atr, price=100.0, k=5)
        assert z2["supply"] is not None and z2["supply"]["low"] > 100.0 and z2["supply"]["dist_atr"] > 0


# (3a) No Stage-2 re-evaluation on same 1h candle after PASS (HotForex + Pepperstone + DB rehydration)
class TestFxPassNoReroll:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("profile", [HFM, PEPPERSTONE])
    async def test_pass_blocks_followup_same_candle_for_both_fx_bots(self, monkeypatch, profile):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=True, funnel_rich=True)
        eng.profile = profile
        eng.pass_keys = set()
        monkeypatch.setattr(fx_funnel, "stage0", lambda m: None)
        monkeypatch.setattr(fx_funnel, "overext_discard", lambda m, t=None: None)
        monkeypatch.setattr(fx_funnel, "pullback_block", lambda m, side: None)
        monkeypatch.setattr(fx_funnel, "_mtf", _mtf_1d_4h("ALCISTA", "ALCISTA"))
        s1_calls, s2_calls = [], []

        async def fake_s1(kind, tf, rows, limit, usage_kind):
            s1_calls.append(set(rows))
            return {"candidates": [{"symbol": "GBPUSD", "side": "long", "reason": "r"}], "model": "fast", "ms": 1}

        async def fake_s2(kind, symbol, tf, cand, m, *a, **kw):
            s2_calls.append(symbol)
            return {"decision": "PASS", "confidence": 40, "sl": None, "tp": None,
                    "rule": None, "reasoning": "sin entrada", "model": "deep", "ms": 1}

        monkeypatch.setattr(fx_funnel, "stage1", fake_s1)
        monkeypatch.setattr(fx_funnel, "stage2", fake_s2)
        s = _fx_settings(symbols=["GBPUSD"], timeframe="1h", min_lot_max_risk=0)

        await fx_funnel.run(eng, s)
        assert len(s2_calls) == 1 and len(eng.pass_keys) == 1
        eng.funnel_deep_at, eng.funnel_last = {}, {}
        await fx_funnel.run(eng, s)
        assert len(s1_calls) == 1 and len(s2_calls) == 1
        assert "PASS de Etapa 2" in eng.analysis["GBPUSD"]["funnel"]["text"]

    @pytest.mark.asyncio
    async def test_post_stage2_rr_pass_also_blocks_same_candle(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=True, funnel_rich=True)
        eng.pass_keys = set()
        monkeypatch.setattr(fx_funnel, "stage0", lambda m: None)
        monkeypatch.setattr(fx_funnel, "overext_discard", lambda m, t=None: None)
        monkeypatch.setattr(fx_funnel, "pullback_block", lambda m, side: None)
        monkeypatch.setattr(fx_funnel, "_mtf", _mtf_1d_4h("ALCISTA", "ALCISTA"))
        monkeypatch.setattr(fx_funnel, "rr_block", lambda *a, **k: "oferta demasiado cerca")
        s2_calls = []

        async def fake_s2(kind, symbol, tf, cand, m, *a, **kw):
            s2_calls.append(symbol)
            return {"decision": "BUY", "confidence": 85, "sl": None, "tp": None,
                    "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}

        monkeypatch.setattr(fx_funnel, "stage1", _stage1_factory([{"symbol": "GBPUSD", "side": "long", "reason": "r"}]))
        monkeypatch.setattr(fx_funnel, "stage2", fake_s2)
        s = _fx_settings(symbols=["GBPUSD"], timeframe="1h", min_lot_max_risk=0)
        await fx_funnel.run(eng, s)
        assert len(s2_calls) == 1 and len(eng.pass_keys) == 1
        eng.funnel_deep_at, eng.funnel_last = {}, {}
        await fx_funnel.run(eng, s)
        assert len(s2_calls) == 1

    def test_engine_init_rehydrates_pass_keys(self):
        src = (Path(__file__).resolve().parent.parent / "fx" / "engine.py").read_text(encoding="utf-8")
        assert "self.pass_keys = set()" in src and "self.pass_keys.add(ck)" in src


# (3b) Stage-0 pre-filters: seasonality_block_pairs & min_lot_max_risk
class TestFxStage0PreFilters:
    def test_min_lot_max_risk_xauusd_vs_eurusd_and_capital(self):
        s = _fx_settings(min_lot_max_risk=1.0)
        # XAUUSD: contract=100 oz, 0.01 lot = $1/pt; 0.85 * $18 = $15.30 → 1.93% of $791 > 1.0% → BLOCKED
        why = fx_funnel.min_lot_stage0_block("XAUUSD", 18.0, s, {"balance": 791.0}, {})
        assert why is not None and "lote mínimo 0.01 excede riesgo máximo para ATR actual" in why
        # Same XAUUSD on $5,000 account → 0.31% <= 1.0% → ALLOWED
        assert fx_funnel.min_lot_stage0_block("XAUUSD", 18.0, s, {"balance": 5000.0}, {}) is None
        # EURUSD on $791 account with ATR 0.0015 (15 pips) → 0.16% <= 1.0% → ALLOWED
        assert fx_funnel.min_lot_stage0_block("EURUSD", 0.0015, s, {"balance": 791.0}, {}) is None
        # No balance / equity <= 0 or min_lot_max_risk == 0 → never blocks
        assert fx_funnel.min_lot_stage0_block("XAUUSD", 18.0, s, {"balance": 0.0}, {}) is None
        assert fx_funnel.min_lot_stage0_block("XAUUSD", 18.0, _fx_settings(min_lot_max_risk=0), {"balance": 791.0}, {}) is None

    def test_seasonality_block_pairs_stage0_and_side_filter(self):
        eur_morning = datetime(2026, 11, 18, 10, 0, tzinfo=timezone.utc)  # EUR local hours → bias='short'
        overlap = datetime(2026, 11, 18, 14, 0, tzinfo=timezone.utc)      # overlap → bias='both'
        s = _fx_settings(seasonality_bias=True, seasonality_block_pairs=["EURUSD"])
        m_bull = {"trend": "ALCISTA", "mtf": {"1d": {"trend": "ALCISTA"}, "4h": {"trend": "ALCISTA"}}, "turn": None}
        m_bear = {"trend": "BAJISTA", "mtf": {"1d": {"trend": "BAJISTA"}, "4h": {"trend": "MIXTA"}}, "turn": None}
        assert fx_funnel.seasonality_stage0_block("EURUSD", m_bull, s, eur_morning) is not None
        assert fx_funnel.seasonality_stage0_block("EURUSD", m_bear, s, eur_morning) is None
        assert fx_funnel.seasonality_stage0_block("EURUSD", m_bull, s, overlap) is None
        assert fx_funnel.seasonality_stage0_block("EURUSD", m_bull, _fx_settings(seasonality_bias=False), eur_morning) is None
        assert fx_funnel.seasonality_stage0_block("GBPUSD", m_bull, s, eur_morning) is None
        assert fx_filters.seasonality_block("EURUSD", "long", s, eur_morning) is not None
        assert fx_filters.seasonality_block("EURUSD", "short", s, eur_morning) is None

    @pytest.mark.asyncio
    async def test_run_drops_xauusd_in_stage0_before_stage1(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=False, funnel_rich=True)

        async def state(settings):
            return {"acc": {"balance": 791.0, "equity": 791.0, "daily_pnl_pct": 0.0, "daily_paused": False},
                    "open": set(), "free": 5, "block": None}

        eng.funnel_state = state
        real_metrics = fx_funnel.metrics

        def fake_metrics(df, i, has_volume, price, rich=False):
            m = real_metrics(df, i, has_volume, price, rich)
            m.update(adx=25.0, activity=1.5, atr=18.0, spread=0.3)
            return m

        monkeypatch.setattr(fx_funnel, "metrics", fake_metrics)
        s1_calls = []

        async def fake_s1(*a, **kw):
            s1_calls.append(1)
            return {"candidates": [], "model": "fast", "ms": 1}

        monkeypatch.setattr(fx_funnel, "stage1", fake_s1)
        await fx_funnel.run(eng, _fx_settings(symbols=["XAUUSD"], min_lot_max_risk=1.0))
        assert s1_calls == []
        assert "lote mínimo 0.01 excede riesgo máximo" in eng.analysis["XAUUSD"]["funnel"]["text"]


# (3c) FX red-news window: 60 min before, 15 min after; trade_guard default stays ±15 min
class TestFxRedNewsWindow:
    def test_trade_guard_default_15_and_asymmetric_60_15(self, monkeypatch):
        ev_time = datetime(2026, 11, 18, 13, 30, tzinfo=timezone.utc)   # 08:30 NY
        event = {"key": "cpi1", "title": "CPI m/m", "country": "USD", "country_name": "Estados Unidos",
                 "time": ev_time.isoformat(), "forecast": "", "previous": ""}
        monkeypatch.setattr(tg.calendar, "events", [event])
        t_45_before = ev_time - timedelta(minutes=45)
        t_65_before = ev_time - timedelta(minutes=65)
        t_10_after = ev_time + timedelta(minutes=10)
        t_20_after = ev_time + timedelta(minutes=20)

        assert tg.BEFORE_MIN == 15 and tg.AFTER_MIN == 15
        assert tg.calendar.blocking("fx", "EURUSD", t_45_before) is None
        assert tg.entry_block("fx", "EURUSD", t_45_before) == (None, None)

        assert (fx_funnel.NEWS_BEFORE_MIN, fx_funnel.NEWS_AFTER_MIN) == (60, 15)
        assert tg.calendar.blocking("fx", "EURUSD", t_45_before, before_minutes=60, after_minutes=15) is event
        assert tg.calendar.blocking("fx", "EURUSD", t_65_before, before_minutes=60, after_minutes=15) is None
        assert tg.calendar.blocking("fx", "EURUSD", t_10_after, before_minutes=60, after_minutes=15) is event
        assert tg.calendar.blocking("fx", "EURUSD", t_20_after, before_minutes=60, after_minutes=15) is None
        reason, code = tg.entry_block("fx", "EURUSD", t_45_before, before_minutes=60, after_minutes=15)
        assert code == "NOTICIAS" and "60 min antes a 15 min después" in reason

    @pytest.mark.asyncio
    async def test_fx_funnel_blocks_45_min_before_red_event(self, monkeypatch):
        monkeypatch.setattr(tg, "hours_status", lambda kind: {"in_hours": True, "window": "Londres + Nueva York", "next_window": None, "next_change": None})
        now = datetime.now(timezone.utc)
        ev_time = now + timedelta(minutes=45)
        event = {"key": "nfp1", "title": "NFP", "country": "USD", "country_name": "Estados Unidos",
                 "time": ev_time.isoformat(), "forecast": "", "previous": ""}
        monkeypatch.setattr(tg.calendar, "events", [event])
        eng = FakeEngine(kind="fx", mtf=False, funnel_rich=True)
        s1_calls = []

        async def fake_s1(*a, **kw):
            s1_calls.append(1)
            return {"candidates": [], "model": "fast", "ms": 1}

        monkeypatch.setattr(fx_funnel, "stage1", fake_s1)
        await fx_funnel.run(eng, _fx_settings(symbols=["EURUSD"], min_lot_max_risk=0))
        assert s1_calls == []
        assert eng.analysis["EURUSD"]["funnel"]["state"] == "NOTICIAS"


# (4) Time-based breakeven (>= 480 min and >= +0.40 R) for HotForex & Pepperstone (paper & REAL)
class _FakePosColl:
    def __init__(self, doc):
        self.docs = {doc["_id"]: dict(doc)}

    async def update_one(self, q, upd):
        self.docs[q["_id"]].update(upd["$set"])


def _fx_pos(symbol="EURUSD", side="long", age_min=490, breakeven=False, live=False, entry=1.1000, sl=1.0900, tp=1.1200):
    now = datetime(2026, 11, 18, 16, 0, tzinfo=timezone.utc)
    oid = ObjectId()
    p = Position(
        _id=str(oid), symbol=symbol, side=side, strategy="ai_funnel",
        entry_price=entry, qty=0.1, leverage=100, margin=110.0,
        sl=sl, tp=tp, initial_sl=sl, atr=0.0050, fees=0.0, mark_price=entry,
        breakeven=breakeven, live=live, order_id="ORD-1" if live else None,
        opened_at=(now - timedelta(minutes=age_min)).isoformat(),
    )
    return p, oid, now


def _stub_fx_engine(profile, pos, oid, live=False):
    eng = FxEngine.__new__(FxEngine)
    eng.profile = profile
    eng.live = live
    eng.market = types.SimpleNamespace(tickers={pos.symbol: {"price": pos.entry_price}})
    eng.db = types.SimpleNamespace(positions=_FakePosColl({**pos.to_mongo(), "_id": oid}))
    eng.logs = []
    eng.stops = []

    async def log(level, msg):
        eng.logs.append((level, msg))

    class _Broker:
        async def set_stop(self, symbol, order_id, sl, tp):
            eng.stops.append((symbol, order_id, sl, tp))

    eng.log = log
    eng.broker = _Broker() if live else None
    return eng


class TestFxTimeBreakeven:
    def test_constants_and_thresholds(self):
        assert TIME_BE_MINUTES == 480 and TIME_BE_R == 0.40
        p, oid, now = _fx_pos(age_min=480)
        eng = _stub_fx_engine(HFM, p, oid)
        rules = fx_risk.trade_rules(FxSettings(breakeven_enabled=True))
        assert eng._time_be(p, 1.1039, rules, now) is None
        be = eng._time_be(p, 1.1041, rules, now)
        assert be == pytest.approx(1.10012, abs=1e-6)
        p_young, _, _ = _fx_pos(age_min=479)
        assert eng._time_be(p_young, 1.1060, rules, now) is None
        assert eng._time_be(p, 1.1050, fx_risk.trade_rules(FxSettings(breakeven_enabled=False)), now) is None
        p_be, _, _ = _fx_pos(age_min=500, breakeven=True)
        assert eng._time_be(p_be, 1.1050, rules, now) is None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("profile", [HFM, PEPPERSTONE])
    async def test_paper_time_be_moves_sl_for_both_hotforex_and_pepperstone(self, profile):
        p, oid, now = _fx_pos(age_min=485, entry=1.1000, sl=1.0900, tp=1.1200)
        eng = _stub_fx_engine(profile, p, oid, live=False)
        rules = fx_risk.trade_rules(FxSettings(breakeven_enabled=True, be_start_r=0.75))
        await eng._manage_paper_position(p, 1.1045, rules, now, rollover=False)
        doc = eng.db.positions.docs[oid]
        assert doc["breakeven"] is True and doc["sl"] == pytest.approx(1.10012, abs=1e-6)
        assert any("breakeven por tiempo" in m for _, m in eng.logs)

    @pytest.mark.asyncio
    async def test_live_hotforex_time_be_updates_broker_stop(self):
        p, oid, now = _fx_pos(age_min=500, live=True, entry=1.1000, sl=1.0900, tp=1.1200)
        eng = _stub_fx_engine(HFM, p, oid, live=True)
        s = FxSettings(breakeven_enabled=True, be_start_r=0.75)
        rules = fx_risk.trade_rules(s)
        ex = {"mark": 1.1045, "profit": 45.0, "swap": 0.0, "commission": 0.0, "volume": 0.1}
        await eng._sync_live_position(p, ex, {"price": 1.1045}, s, now, rules)
        assert len(eng.stops) == 1 and eng.stops[0][2] == pytest.approx(1.10012, abs=1e-6)
        assert eng.db.positions.docs[oid]["breakeven"] is True




