"""Iter139 — BLOCK A: crypto (Bybit) / FX (HotForex, Pepperstone) logic fully separated (fx.funnel, fx.ai_funnel,
fx.position_review, fx.trade_learning are isolated clones). BLOCK B: five crypto-only mechanisms:
(1) directional exposure cap, (2) BTC leader macro / 1h impulse gates, (3) no same-candle re-roll,
(4) global 1-candle SL pause per side, (5) time breakeven after 10 candles at >= +0.40 R.
"""
import sys
import types
import asyncio
from datetime import datetime, timezone, timedelta

import pytest
from bson import ObjectId
from fastapi import APIRouter
from pydantic import ValidationError

sys.path.insert(0, "/app/backend")

import funnel  # noqa: E402
import ai_funnel  # noqa: E402
import position_review  # noqa: E402
import trade_learning  # noqa: E402
import engine as engine_mod  # noqa: E402
from engine import TradingEngine  # noqa: E402
from risk import FEE_RATE  # noqa: E402
from models import Settings, SettingsUpdate, Position  # noqa: E402
from fx import funnel as fx_funnel, ai_funnel as fx_ai_funnel, position_review as fx_position_review, trade_learning as fx_trade_learning  # noqa: E402
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours  # noqa: E402


# ======================= BLOCK A: module independence =======================
class TestModuleSplit:
    def test_distinct_module_objects(self):
        assert fx_funnel is not funnel and fx_funnel.__name__ == "fx.funnel"
        assert fx_ai_funnel is not ai_funnel
        assert fx_position_review is not position_review
        assert fx_trade_learning is not trade_learning

    def test_fx_engines_import_fx_funnel(self):
        import fx.engine_signals, fx.engine_feed, fx.engine_core, fx.routes, fx.v2.engine  # noqa: E401
        for mod in (fx.engine_signals, fx.engine_feed, fx.engine_core, fx.routes, fx.v2.engine):
            assert mod.funnel is fx_funnel, mod.__name__

    def test_fx_positions_learning_review_chain(self):
        import fx.engine_positions, fx.engine  # noqa: E401
        assert fx.engine_positions.trade_learning is fx_trade_learning
        assert fx.engine.position_review is fx_position_review
        assert fx_trade_learning.ai_funnel is fx_ai_funnel
        assert fx_funnel.fast_cfg is fx_ai_funnel.fast_cfg

    def test_crypto_chain(self):
        assert engine_mod.funnel is funnel
        assert engine_mod.trade_learning is trade_learning
        assert engine_mod.position_review is position_review
        assert trade_learning.ai_funnel is ai_funnel

    def test_monkeypatch_isolation(self, monkeypatch):
        fx_before, cr_before = fx_funnel.MIN_ADX, funnel.MIN_ADX
        monkeypatch.setattr(funnel, "MIN_ADX", 99)
        assert fx_funnel.MIN_ADX == fx_before
        monkeypatch.setattr(fx_funnel, "MIN_ADX", 77)
        assert funnel.MIN_ADX == 99
        monkeypatch.undo()
        assert (funnel.MIN_ADX, fx_funnel.MIN_ADX) == (cr_before, fx_before)

    def test_crypto_has_no_fx_leftovers(self):
        assert not hasattr(funnel, "FX_MIN_VOLUME")
        assert set(funnel.MARKET) == {"crypto"}
        assert hasattr(fx_funnel, "FX_MIN_VOLUME") and "fx" in fx_funnel.MARKET

    def test_fx_funnel_has_no_crypto_gates(self):
        # FX behaviour unchanged: the crypto-only BTC/macro/global SL gates do not exist in the FX clone
        for name in ("macro_block", "btc_impulse_block", "btc_context", "global_sl_pause"):
            assert not hasattr(fx_funnel, name), name

    @pytest.mark.asyncio
    async def test_config_configures_both_ai_funnels(self, monkeypatch):
        import config
        monkeypatch.setattr(config.ai_advisor, "configure", lambda **kw: None)
        monkeypatch.setattr(config.notify, "configure", lambda *a, **kw: None)
        store = config.ConfigStore.__new__(config.ConfigStore)
        store.cfg = config.AppConfig(ai_fast_model="TEST_model-x")
        store.listeners = []
        monkeypatch.setattr(store, "ai_runtime", lambda override=None: {}, raising=False)
        old_c, old_f = dict(ai_funnel._override), dict(fx_ai_funnel._override)
        try:
            await store._apply()
            assert ai_funnel._override["model"] == "TEST_model-x"
            assert fx_ai_funnel._override["model"] == "TEST_model-x"
        finally:
            ai_funnel._override.clear(); ai_funnel._override.update(old_c)
            fx_ai_funnel._override.clear(); fx_ai_funnel._override.update(old_f)

    @pytest.mark.parametrize("kind,review,learn", [("crypto", position_review, trade_learning), ("fx", fx_position_review, fx_trade_learning),
                                                   ("hfm", fx_position_review, fx_trade_learning)])
    def test_shared_routes_pick_modules(self, kind, review, learn):
        from routers.shared_routes import add_shared_routes
        eng = types.SimpleNamespace(guard_kind=kind, db=None)
        router = APIRouter()
        add_shared_routes(router, eng, "TEST")
        ep = next(r.endpoint for r in router.routes if r.path.endswith("/positions/ai-review"))
        cells = dict(zip(ep.__code__.co_freevars, (c.cell_contents for c in ep.__closure__)))
        assert cells["_review_mod"]() is review
        win = next(r.endpoint for r in router.routes if "_learn_mod" in r.endpoint.__code__.co_freevars or "_trade_window" in r.endpoint.__code__.co_freevars)
        cells2 = dict(zip(win.__code__.co_freevars, (c.cell_contents for c in win.__closure__)))
        lm = cells2.get("_learn_mod")
        if lm is None:
            tw = cells2["_trade_window"]
            lm = dict(zip(tw.__code__.co_freevars, (c.cell_contents for c in tw.__closure__)))["_learn_mod"]
        assert lm() is learn


# ======================= (2) macro_block =======================
def _m(rsi_1d=None, rsi_4h=None):
    mtf = {}
    if rsi_1d is not None:
        mtf["1d"] = {"rsi": rsi_1d}
    if rsi_4h is not None:
        mtf["4h"] = {"rsi": rsi_4h}
    return {"mtf": mtf}


class TestMacroBlock:
    def test_constants(self):
        assert (funnel.MACRO_RSI_LOW, funnel.MACRO_RSI_HIGH) == (24.0, 76.0)
        assert funnel.LEADER == "BTCUSDT" and funnel.GLOBAL_SL_BARS == 1

    @pytest.mark.parametrize("r,blocked", [(24.0, True), (24.1, False), (10, True), (50, False)])
    def test_short_pair_1d_and_4h(self, r, blocked):
        assert bool(funnel.macro_block(_m(rsi_1d=r, rsi_4h=50), "short", None)) is blocked
        assert bool(funnel.macro_block(_m(rsi_1d=50, rsi_4h=r), "short", None)) is blocked

    @pytest.mark.parametrize("r,blocked", [(76.0, True), (75.9, False), (90, True)])
    def test_long_pair(self, r, blocked):
        assert bool(funnel.macro_block(_m(rsi_1d=r), "long", None)) is blocked
        assert bool(funnel.macro_block(_m(rsi_4h=r), "long", None)) is blocked

    def test_btc_exhaustion_blocks_altcoin(self):
        btc = {"mtf": {"1d": {"rsi": 50}, "4h": {"rsi": 23}}}
        why = funnel.macro_block(_m(50, 50), "short", btc)
        assert why and "short squeeze" in why
        assert funnel.macro_block(_m(50, 50), "long", btc) is None
        btc = {"mtf": {"1d": {"rsi": 80}}}
        assert "corrección" in funnel.macro_block(_m(50, 50), "long", btc)

    def test_opposite_side_and_missing(self):
        assert funnel.macro_block(_m(10, 10), "long", None) is None
        assert funnel.macro_block(_m(90, 90), "short", None) is None
        assert funnel.macro_block({}, "short", None) is None
        assert funnel.macro_block({"mtf": None}, "long", {"mtf": None}) is None


# ======================= (2) btc_impulse_block =======================
def _btc(cross="ALCISTA", price=101, ema20=100, rising=True):
    return {"h1": {"fast_cross": cross, "price": price, "ema20": ema20, "macd_rising": rising}}


class TestBtcImpulse:
    def test_bull_impulse_blocks_short(self):
        why = funnel.btc_impulse_block("ETHUSDT", "short", _btc())
        assert why and "impulso alcista" in why
        assert funnel.btc_impulse_block("ETHUSDT", "long", _btc()) is None

    @pytest.mark.parametrize("kw", [dict(cross="BAJISTA"), dict(price=99), dict(price=100), dict(rising=False)])
    def test_bull_needs_all_three(self, kw):
        assert funnel.btc_impulse_block("ETHUSDT", "short", _btc(**kw)) is None

    def test_bear_impulse_blocks_long(self):
        b = _btc("BAJISTA", 99, 100, False)
        assert "impulso bajista" in funnel.btc_impulse_block("SOLUSDT", "long", b)
        assert funnel.btc_impulse_block("SOLUSDT", "short", b) is None

    @pytest.mark.parametrize("kw", [dict(cross="ALCISTA"), dict(price=101), dict(rising=True)])
    def test_bear_needs_all_three(self, kw):
        base = dict(cross="BAJISTA", price=99, ema20=100, rising=False)
        base.update(kw)
        assert funnel.btc_impulse_block("SOLUSDT", "long", _btc(**base)) is None

    def test_exemptions(self):
        assert funnel.btc_impulse_block("BTCUSDT", "short", _btc()) is None
        assert funnel.btc_impulse_block("ETHUSDT", "short", None) is None
        assert funnel.btc_impulse_block("ETHUSDT", "short", {"h1": {"price": 1, "ema20": 0, "macd_rising": True}}) is None
        assert funnel.btc_impulse_block("ETHUSDT", "short", {"h1": None, "mtf": {}}) is None


# ======================= (2) btc_context =======================
class TestBtcContext:
    @pytest.mark.asyncio
    async def test_15m_fetches_btc_1h_even_if_not_listed(self):
        eng = FakeEngine(mtf=True)
        eng.funnel_tfs = funnel.mtf_of("15m")
        frames = []
        real = eng.funnel_frame

        async def rec(symbol, tf, limit=300):
            frames.append((symbol, tf))
            return await real(symbol, tf, limit)
        eng.funnel_frame = rec
        ctx = await funnel.btc_context(eng, {}, "15m")
        assert ctx is not None and ("BTCUSDT", "1h") in frames
        assert ctx["h1"]["fast_cross"] in ("ALCISTA", "BAJISTA") and "macd_rising" in ctx["h1"]
        assert isinstance(ctx["mtf"], dict) and ctx["mtf"]
        # report: on 15m/5m the BTC context frames are the entry-timeframe MTF (4h/1h), not 1D/4H
        print("BTC ctx mtf keys on 15m:", sorted(ctx["mtf"]))

    @pytest.mark.asyncio
    async def test_failure_returns_none(self):
        eng = FakeEngine()

        async def boom(*a, **kw):
            raise RuntimeError("no data")
        eng.funnel_frame = boom
        assert await funnel.btc_context(eng, {}, "15m") is None


# ======================= (4) global_sl_pause =======================
class _Trades:
    def __init__(self, docs):
        self.docs = docs
        self.queries = []

    async def find_one(self, q, proj=None, sort=None):
        self.queries.append(q)
        hits = [d for d in self.docs if all(d.get(k) == v for k, v in q.items())]
        hits.sort(key=lambda d: d["closed_at"], reverse=True)
        return hits[0] if hits else None


def _ago(sec):
    return (datetime.now(timezone.utc) - timedelta(seconds=sec)).isoformat()


class TestGlobalSlPause:
    @pytest.mark.asyncio
    async def test_within_one_candle_blocks_side(self):
        eng = types.SimpleNamespace(db=types.SimpleNamespace(trades=_Trades([{"symbol": "SOLUSDT", "side": "short", "reason": "SL", "closed_at": _ago(600)}])))
        why = await funnel.global_sl_pause(eng, "short", "15m")
        assert why == "pausa direccional cripto de 1 vela tras Stop Loss en SOLUSDT"
        assert await funnel.global_sl_pause(eng, "long", "15m") is None

    @pytest.mark.asyncio
    async def test_window_is_one_candle(self):
        eng = types.SimpleNamespace(db=types.SimpleNamespace(trades=_Trades([{"symbol": "XRPUSDT", "side": "long", "reason": "SL", "closed_at": _ago(1000)}])))
        assert await funnel.global_sl_pause(eng, "long", "15m") is None   # 15m = 900 s
        assert await funnel.global_sl_pause(eng, "long", "1h") is not None

    @pytest.mark.asyncio
    async def test_no_db_or_no_trade(self):
        assert await funnel.global_sl_pause(types.SimpleNamespace(), "long", "1h") is None
        assert await funnel.global_sl_pause(types.SimpleNamespace(db=types.SimpleNamespace()), "long", "1h") is None
        eng = types.SimpleNamespace(db=types.SimpleNamespace(trades=_Trades([{"symbol": "X", "side": "long", "reason": "TP", "closed_at": _ago(10)}])))
        assert await funnel.global_sl_pause(eng, "long", "1h") is None


# ======================= (3) no re-roll in funnel.run =======================
class TestNoReroll:
    @pytest.mark.asyncio
    async def test_signal_key_skips_pair_rest_of_candle(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False)
        s = _settings(symbols=["BTCUSDT", "ETHUSDT"])
        monkeypatch.setattr(funnel, "stage0", lambda m: None)
        monkeypatch.setattr(funnel, "overext_discard", lambda m, t=None: None)

        async def no_btc(engine, rows, tf):
            return None
        monkeypatch.setattr(funnel, "btc_context", no_btc)
        seen, deep = {}, []

        async def s1(kind, tf, rows, limit, usage_kind):
            seen["rows"] = set(rows)
            # the cheap model names a pair that never reached it: must be removed
            return {"candidates": [{"symbol": "BTCUSDT", "side": "long"}, {"symbol": "ETHUSDT", "side": "long"}], "model": "fast", "ms": 1}
        monkeypatch.setattr(funnel, "stage1", s1)

        async def fake_deep(engine, settings, cand, m, frame, s1r):
            deep.append(cand["symbol"])
            return 0
        monkeypatch.setattr(funnel, "_deep", fake_deep)
        df, hv = await eng.funnel_frame("BTCUSDT", "15m")
        ts = funnel.metrics(df, funnel.closed_index(df, "15m"), hv, 100.0)["candle_ts"]
        eng.signal_keys.add(funnel._key("BTCUSDT", ts))
        await funnel.run(eng, s)
        assert seen["rows"] == {"ETHUSDT"}
        assert "BTCUSDT" not in deep
        assert "BAJA_CONFIANZA" in eng.analysis["BTCUSDT"]["funnel"]["text"]

    @pytest.mark.asyncio
    async def test_other_candle_key_does_not_skip(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False)
        s = _settings(symbols=["BTCUSDT", "ETHUSDT"])
        monkeypatch.setattr(funnel, "stage0", lambda m: None)
        monkeypatch.setattr(funnel, "overext_discard", lambda m, t=None: None)

        async def no_btc(engine, rows, tf):
            return None
        monkeypatch.setattr(funnel, "btc_context", no_btc)
        seen = {}

        async def s1(kind, tf, rows, limit, usage_kind):
            seen["rows"] = set(rows)
            return {"candidates": [], "model": "fast", "ms": 1}
        monkeypatch.setattr(funnel, "stage1", s1)
        eng.signal_keys.add(funnel._key("BTCUSDT", 123))
        await funnel.run(eng, s)
        assert seen["rows"] == {"BTCUSDT", "ETHUSDT"}


# ======================= (1) side_exposure_block / funnel_open =======================
class _Cur:
    def __init__(self, docs):
        self.docs = docs

    async def to_list(self, n):
        return list(self.docs)


class _Coll:
    def __init__(self, docs):
        self.docs = docs

    def find(self, q=None, proj=None):
        q = q or {}
        out = [d for d in self.docs if all((d.get(k) != v["$ne"]) if isinstance(v, dict) and "$ne" in v else d.get(k) == v for k, v in q.items())]
        return _Cur(out)


def _engine(positions, pending=()):
    e = TradingEngine.__new__(TradingEngine)
    e.db = types.SimpleNamespace(positions=_Coll(list(positions)), pending_entries=_Coll(list(pending)))
    e.logs = []

    async def log(level, text):
        e.logs.append((level, text))
    e.log = log
    return e


class TestSideExposure:
    def test_settings_defaults_and_bounds(self):
        s = Settings()
        assert s.max_same_side_positions == 2 and s.be_start_r == 0.85
        assert SettingsUpdate(max_same_side_positions=1).max_same_side_positions == 1
        assert SettingsUpdate(max_same_side_positions=5).max_same_side_positions == 5
        for bad in (0, 6):
            with pytest.raises(ValidationError):
                SettingsUpdate(max_same_side_positions=bad)

    @pytest.mark.asyncio
    async def test_counts_auto_and_pending_ignores_manual_cross(self):
        s = Settings()
        e = _engine([{"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel"},
                     {"symbol": "SOLUSDT", "side": "long", "strategy": "manual"},
                     {"symbol": "XRPUSDT", "side": "long", "strategy": "ema_test", "exit_mode": "cross"},
                     {"symbol": "ADAUSDT", "side": "short", "strategy": "ai_funnel"}])
        assert await e.side_exposure_block(s, "long") is None
        e2 = _engine([{"symbol": "ETHUSDT", "side": "long", "strategy": "ai_funnel"}],
                     [{"symbol": "BNBUSDT", "side": "long", "strategy": "ai_funnel"}])
        assert await e2.side_exposure_block(s, "long") == "tope de exposición direccional cripto alcanzado (máx. 2 posiciones long)"
        assert await e2.side_exposure_block(s, "short") is None
        assert await e2.side_exposure_block(Settings(max_same_side_positions=3), "long") is None

    @pytest.mark.asyncio
    async def test_funnel_open_refuses_when_capped(self, monkeypatch):
        e = _engine([{"symbol": "A", "side": "short", "strategy": "ai_funnel"}, {"symbol": "B", "side": "short", "strategy": "ai_funnel"}])
        called = []

        async def op(*a, **kw):
            called.append(a)
            return object()
        e.open_position = op
        ok, msg = await e.funnel_open("ETHUSDT", {"side": "short"}, Settings(entry_order_type="market"), "sid", {})
        assert ok is False and "tope de exposición direccional cripto" in msg and "short" in msg
        assert not called and any("tope de exposición" in t for _, t in e.logs)
        ok, _ = await e.funnel_open("ETHUSDT", {"side": "long"}, Settings(entry_order_type="market"), "sid", {})
        assert ok is True and len(called) == 1

    @pytest.mark.asyncio
    async def test_funnel_drops_candidate_when_capped(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False)
        s = _settings(symbols=["ETHUSDT"])
        monkeypatch.setattr(funnel, "stage0", lambda m: None)
        monkeypatch.setattr(funnel, "overext_discard", lambda m, t=None: None)
        monkeypatch.setattr(funnel, "trend_entry_block", lambda *a: None)

        async def no_btc(engine, rows, tf):
            return None
        monkeypatch.setattr(funnel, "btc_context", no_btc)

        async def s1(kind, tf, rows, limit, usage_kind):
            return {"candidates": [{"symbol": "ETHUSDT", "side": "long"}], "model": "fast", "ms": 1}
        monkeypatch.setattr(funnel, "stage1", s1)
        deep = []

        async def fake_deep(engine, settings, cand, m, frame, s1r):
            deep.append(cand["symbol"])
            return 0
        monkeypatch.setattr(funnel, "_deep", fake_deep)

        async def cap(settings, side):
            return f"tope de exposición direccional cripto alcanzado (máx. 2 posiciones {side})"
        eng.side_exposure_block = cap
        await funnel.run(eng, s)
        assert deep == []
        assert any("tope de exposición direccional cripto" in t for _, t in eng.logs)


# ======================= (5) _time_be =======================
def _pos(side="long", age_bars=11, tf_sec=900, strategy="ai_funnel", breakeven=False, exit_mode=None, sl=None):
    entry = 100.0
    isl = 98.0 if side == "long" else 102.0
    return Position(_id=str(ObjectId()), symbol="ETHUSDT", side=side, strategy=strategy, entry_price=entry, qty=1, leverage=10, margin=10,
                    sl=sl if sl is not None else isl, tp=110 if side == "long" else 90, initial_sl=isl, atr=1, fees=0, mark_price=entry,
                    breakeven=breakeven, exit_mode=exit_mode, opened_at=(datetime.now(timezone.utc) - timedelta(seconds=age_bars * tf_sec)).isoformat())


class TestTimeBe:
    def _e(self, tf="15m"):
        e = TradingEngine.__new__(TradingEngine)
        e._monitor_tf = tf
        return e

    def test_constants(self):
        assert (engine_mod.TIME_BE_BARS, engine_mod.TIME_BE_R) == (10, 0.40)

    def test_long_and_short_be_price(self):
        e = self._e()
        assert e._time_be(_pos("long"), 100.81) == pytest.approx(100 * (1 + 2 * FEE_RATE))   # >= +0.40 R (exact 100.8 is 0.3999.. R in float)
        assert e._time_be(_pos("short"), 99.19) == pytest.approx(100 * (1 - 2 * FEE_RATE))

    def test_thresholds(self):
        e = self._e()
        assert e._time_be(_pos("long"), 100.79) is None              # < 0.40 R
        assert e._time_be(_pos("long", age_bars=9.9), 101.5) is None  # < 10 candles
        assert e._time_be(_pos("long", age_bars=10.01), 100.81) is not None
        assert self._e("1h")._time_be(_pos("long", age_bars=11, tf_sec=900), 101) is None   # 11×15m < 10 h

    def test_exemptions(self):
        e = self._e()
        assert e._time_be(_pos(strategy="manual"), 101.5) is None
        assert e._time_be(_pos(breakeven=True), 101.5) is None
        assert e._time_be(_pos(exit_mode="cross"), 101.5) is None
        assert e._time_be(_pos(sl=100.5), 101.5) is None   # stop already beyond breakeven: never loosened


# ======================= run(): BTC gates wired into the post-stage1 chain =======================
class TestRunBtcGates:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("btc,side,needle", [
        ({"h1": None, "mtf": {"4h": {"rsi": 20}}}, "short", "short squeeze"),
        ({"h1": {"fast_cross": "ALCISTA", "price": 2, "ema20": 1, "macd_rising": True}, "mtf": {}}, "short", "impulso alcista"),
    ])
    async def test_candidate_dropped(self, monkeypatch, btc, side, needle):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(mtf=False)
        s = _settings(symbols=["ETHUSDT"])
        monkeypatch.setattr(funnel, "stage0", lambda m: None)
        monkeypatch.setattr(funnel, "overext_discard", lambda m, t=None: None)
        monkeypatch.setattr(funnel, "overextended", lambda m: None)
        monkeypatch.setattr(funnel, "trend_entry_block", lambda *a: None)

        async def ctx(engine, rows, tf):
            return btc
        monkeypatch.setattr(funnel, "btc_context", ctx)

        async def s1(kind, tf, rows, limit, usage_kind):
            return {"candidates": [{"symbol": "ETHUSDT", "side": side}], "model": "fast", "ms": 1}
        monkeypatch.setattr(funnel, "stage1", s1)
        deep = []

        async def fake_deep(engine, settings, cand, m, frame, s1r):
            deep.append(cand["symbol"])
            return 0
        monkeypatch.setattr(funnel, "_deep", fake_deep)
        await funnel.run(eng, s)
        assert deep == []
        assert any(needle in t for _, t in eng.logs)

    @pytest.mark.asyncio
    async def test_btc_context_1h_has_1d_4h(self):
        eng = FakeEngine(mtf=True)
        eng.funnel_tfs = funnel.mtf_of("1h")
        ctx = await funnel.btc_context(eng, {}, "1h")
        assert set(ctx["mtf"]) == {"1d", "4h"}
