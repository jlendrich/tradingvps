"""Iter140 — BLOCK A stability (ai_advisor transient retries, orderflow to_thread / stopped-bot revalidation,
scan_guard rehydrate / startup skip, funnel deep_at pop) and BLOCK B FX-only rules (R:R 1.6 / 1.35, spread vs ATR / SL,
range activity, range wear, daily RSI extremes, no re-roll, FxSettings defaults). Crypto funnel rules must stay unchanged.
Run with `-n 0`.
"""
import sys
import types
import asyncio
import time
from datetime import datetime, timezone, timedelta

import pandas as pd
import pytest

sys.path.insert(0, "/app/backend")

import ai_advisor  # noqa: E402
import scan_guard  # noqa: E402
import funnel  # noqa: E402
from fx import funnel as fx_funnel  # noqa: E402
from fx.models import FxSettings  # noqa: E402
from models import Settings  # noqa: E402
from orderflow import registry as of_registry, engine as of_engine  # noqa: E402
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours  # noqa: E402


def _iso_ago(sec):
    return (datetime.now(timezone.utc) - timedelta(seconds=sec)).isoformat()


# ======================= (A2) ai_advisor._serialized transient retries =======================
class ServiceUnavailableError(Exception):
    pass


class MidStreamFallbackError(Exception):
    pass


class TestSerializedRetries:
    @pytest.fixture
    def sleeps(self, monkeypatch):
        got = []

        async def fake_sleep(s):
            got.append(s)

        # patch a module-local proxy, NOT the global asyncio.sleep: the session app_client's portal thread runs background loops
        # (fx/market.py, engine.py, orderflow/engine.py) whose sleeps would otherwise land in `got` (iter141 flaky RCA)
        class _AsyncioProxy:
            sleep = staticmethod(fake_sleep)

            def __getattr__(self, name):
                return getattr(asyncio, name)
        monkeypatch.setattr(ai_advisor, "asyncio", _AsyncioProxy())
        return got

    def test_is_transient_matrix(self):
        assert ai_advisor._is_transient(ServiceUnavailableError("x"))
        assert ai_advisor._is_transient(MidStreamFallbackError("x"))
        for msg in ("HTTP 503", "502 bad gateway", "model overloaded", "RemoteProtocolError: closed", "APIConnectionError"):
            assert ai_advisor._is_transient(RuntimeError(msg)), msg
        assert not ai_advisor._is_transient(ValueError("invalid json"))

    @pytest.mark.asyncio
    async def test_retries_then_succeeds(self, sleeps):
        errs = [ServiceUnavailableError("down"), MidStreamFallbackError("fallback")]

        async def fn():
            if errs:
                raise errs.pop(0)
            return "ok"
        assert await ai_advisor._serialized(fn) == "ok"
        assert sleeps == [2, 5]

    @pytest.mark.asyncio
    async def test_gives_up_after_two_transient(self, sleeps):
        calls = []

        async def fn():
            calls.append(1)
            raise ServiceUnavailableError("503")
        with pytest.raises(ServiceUnavailableError):
            await ai_advisor._serialized(fn)
        assert len(calls) == 3 and sleeps == [2, 5]

    @pytest.mark.asyncio
    async def test_non_transient_raises_at_once(self, sleeps):
        calls = []

        async def fn():
            calls.append(1)
            raise ValueError("bad prompt")
        with pytest.raises(ValueError):
            await ai_advisor._serialized(fn)
        assert len(calls) == 1 and sleeps == []

    @pytest.mark.asyncio
    async def test_concurrency_retries_unchanged(self, sleeps):
        assert tuple(ai_advisor._RETRY_SLEEPS) == (2, 5, 10)

        async def fn():
            raise RuntimeError("concurrent_request_limit")
        with pytest.raises(RuntimeError):
            await ai_advisor._serialized(fn)
        assert sleeps == [2, 5, 10]


# ======================= (A1) orderflow off the event loop =======================
class TestOrderflow:
    @pytest.mark.asyncio
    async def test_walk_forward_uses_to_thread(self, monkeypatch):
        offloaded = []

        async def fake_to_thread(fn, *a, **kw):
            offloaded.append(fn.__name__)
            return fn(*a, **kw)
        monkeypatch.setattr(of_registry.asyncio, "to_thread", fake_to_thread)
        monkeypatch.setattr(of_registry, "VALIDATED", [{"id": "T", "symbol": "ETHUSDT", "setup": "s", "R": 3.0, "min_risk": 0.006, "hold": 64, "maker": True}])

        async def history(sym):
            return pd.DataFrame({"x": [1]}), None, {}
        monkeypatch.setattr(of_registry, "history", history)
        b = pd.DataFrame({"day": ["d1"] * 600}, index=range(600))

        def build(m, fp, prof):
            return b

        def signals(bb):
            return {"s": ([], [])}

        def simulate(bb, sl, ss, R, mr, hold, maker):
            return []
        monkeypatch.setattr(of_registry.core, "build", build)
        monkeypatch.setattr(of_registry.core, "signals", signals)
        monkeypatch.setattr(of_registry.core, "simulate", simulate)
        monkeypatch.setattr(of_registry.core, "stats", lambda tr: {"n": 0, "avg_r": None})
        out = await of_registry.walk_forward()
        assert offloaded == ["build", "signals", "simulate"]
        assert out[0]["enabled"] is False

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running,expected", [(False, 0), (True, 1)])
    async def test_loop_revalidates_only_when_running(self, monkeypatch, running, expected):
        calls = {"rev": 0, "eval": 0}
        t0 = 1_000_000.0
        clock = iter([t0, t0 + 10 * of_engine.core.TF] + [t0 + 10 * of_engine.core.TF] * 50)
        monkeypatch.setattr(of_engine.time, "time", lambda: next(clock))

        async def stop(_s):
            raise asyncio.CancelledError
        monkeypatch.setattr(of_engine.asyncio, "sleep", stop)

        async def manage():
            return None

        async def settings():
            return {"running": running}

        async def evaluate(now):
            calls["eval"] += 1

        async def rev(now):
            calls["rev"] += 1
        bot = types.SimpleNamespace(manage=manage, settings=settings, evaluate=evaluate, _maybe_revalidate=rev, feed=types.SimpleNamespace(state={}))
        with pytest.raises(asyncio.CancelledError):
            await of_engine.OrderFlowBot._loop(bot)
        assert calls["rev"] == expected and calls["eval"] == expected


# ======================= (A1) scan_guard =======================
class _SigColl:
    def __init__(self, docs):
        self.docs = docs
        self.q = None

    def find(self, q, proj=None):
        self.q = q
        since = q["created_at"]["$gte"]
        rows = [d for d in self.docs if d["created_at"] >= since]

        class _C:
            def __aiter__(s2):
                s2.i = 0
                return s2

            async def __anext__(s2):
                if s2.i >= len(rows):
                    raise StopAsyncIteration
                s2.i += 1
                return rows[s2.i - 1]
        return _C()


class _ScanState:
    def __init__(self, doc=None, boom=False):
        self.doc, self.boom, self.updates = doc, boom, []

    async def find_one(self, q):
        if self.boom:
            raise RuntimeError("db down")
        return self.doc

    async def update_one(self, q, u, upsert=False):
        self.updates.append((q, u, upsert))


def _guard_engine(signals=(), scan_state=None):
    db = types.SimpleNamespace(signals=_SigColl(list(signals)))
    if scan_state is not None:
        db.scan_state = scan_state
    return types.SimpleNamespace(db=db, signal_keys=set())


class TestScanGuard:
    @pytest.mark.asyncio
    async def test_rehydrate_simple_keys(self):
        eng = _guard_engine([
            {"key": "EURUSD:FUNNEL:1000", "symbol": "EURUSD", "executed": True, "created_at": _iso_ago(600)},
            {"key": "GBPUSD:FUNNEL:2000", "symbol": "GBPUSD", "executed": False, "created_at": _iso_ago(900)},
            {"key": "USDJPY:FUNNEL:3000", "symbol": "USDJPY", "executed": True, "created_at": _iso_ago(3 * 3600)},   # older than 2 h
        ])
        await scan_guard.rehydrate(eng)
        assert eng.signal_keys == {"EURUSD:FUNNEL:1000", "GBPUSD:FUNNEL:2000"}
        assert eng.funnel_opened == {"EURUSD": 1000}
        since = datetime.fromisoformat(eng.db.signals.q["created_at"]["$gte"])
        assert abs((datetime.now(timezone.utc) - since).total_seconds() - 7200) < 60

    @pytest.mark.asyncio
    async def test_rehydrate_real_funnel_keys(self):
        """Funnel signals are stored with key f'{_key(symbol, candle_ts)}:{int(time.time())}' — rehydrate must restore the candle lock."""
        cts = 1_700_000_000 // 3600 * 3600
        real_key = f"{fx_funnel._key('EURUSD', cts)}:{cts + 3650}"
        low_key = f"{fx_funnel._key('GBPUSD', cts)}:{cts + 3700}"
        eng = _guard_engine([
            {"key": real_key, "symbol": "EURUSD", "executed": True, "created_at": _iso_ago(600)},
            {"key": low_key, "symbol": "GBPUSD", "executed": False, "ai_decision": "BAJA_CONFIANZA", "created_at": _iso_ago(600)},
            {"key": f"{fx_funnel._key('USDJPY', cts)}:{cts + 3700}", "symbol": "USDJPY", "executed": False, "ai_decision": "PASS", "created_at": _iso_ago(600)},
        ])
        await scan_guard.rehydrate(eng)
        assert eng.funnel_opened.get("EURUSD") == cts, f"funnel_opened holds {eng.funnel_opened} (decision time, not candle_ts)"
        assert fx_funnel._key("GBPUSD", cts) in eng.signal_keys, "candle key used by the re-roll block is not restored"
        assert fx_funnel._key("USDJPY", cts) not in eng.signal_keys, "a PASS (no trigger yet) may be re-evaluated on follow-up scans"

    @pytest.mark.asyncio
    async def test_skip_same_candle_far_from_close(self):
        now = 1_700_000_000 // 3600 * 3600 + 600   # 50 min left
        eng = _guard_engine(scan_state=_ScanState({"_id": "main", "tf": "1h", "candle_ts": scan_guard.candle_ts("1h", now)}))
        assert await scan_guard.skip_startup_scan(eng, "1h", now) is True

    @pytest.mark.asyncio
    async def test_no_skip_close_near(self):
        now = 1_700_000_000 // 3600 * 3600 + 3600 - 30   # 30 s left
        eng = _guard_engine(scan_state=_ScanState({"_id": "main", "tf": "1h", "candle_ts": scan_guard.candle_ts("1h", now)}))
        assert await scan_guard.skip_startup_scan(eng, "1h", now) is False

    @pytest.mark.asyncio
    async def test_no_skip_other_candle_or_tf(self):
        now = 1_700_000_000 // 3600 * 3600 + 600
        cts = scan_guard.candle_ts("1h", now)
        assert await scan_guard.skip_startup_scan(_guard_engine(scan_state=_ScanState({"tf": "1h", "candle_ts": cts - 3600})), "1h", now) is False
        assert await scan_guard.skip_startup_scan(_guard_engine(scan_state=_ScanState({"tf": "15m", "candle_ts": cts})), "1h", now) is False
        assert await scan_guard.skip_startup_scan(_guard_engine(scan_state=_ScanState(None)), "1h", now) is False

    @pytest.mark.asyncio
    async def test_no_collection_or_error(self):
        assert await scan_guard.skip_startup_scan(_guard_engine(), "1h") is False
        assert await scan_guard.skip_startup_scan(_guard_engine(scan_state=_ScanState(boom=True)), "1h") is False
        await scan_guard.mark_scanned(_guard_engine(), "1h")   # tolerated

    @pytest.mark.asyncio
    async def test_mark_scanned_upsert(self):
        st = _ScanState()
        await scan_guard.mark_scanned(_guard_engine(scan_state=st), "15m")
        q, u, up = st.updates[0]
        assert q == {"_id": "main"} and up is True
        assert u["$set"]["tf"] == "15m" and u["$set"]["candle_ts"] == scan_guard.candle_ts("15m")


# ======================= (A2) deep_at pop on stage-2 failure =======================
async def _run_one_candidate(monkeypatch, mod, eng, settings, deep_fn):
    await _force_in_hours(monkeypatch)
    monkeypatch.setattr(mod, "stage0", lambda m: None)
    monkeypatch.setattr(mod, "overext_discard", lambda m, t=None: None)
    monkeypatch.setattr(mod, "pullback_block", lambda m, side: None)   # flat test frame: EMA9/21 cross filter treated as orderly pullback
    if hasattr(mod, "btc_context"):
        async def no_btc(engine, rows, tf):
            return None
        monkeypatch.setattr(mod, "btc_context", no_btc)

    async def s1(kind, tf, rows, limit, usage_kind):
        return {"candidates": [{"symbol": "BTCUSDT", "side": "long", "reason": "r"}], "model": "fast", "ms": 1}
    monkeypatch.setattr(mod, "stage1", s1)
    monkeypatch.setattr(mod, "_deep", deep_fn)
    return await mod.run(eng, settings)


class TestDeepAtPop:
    @pytest.mark.asyncio
    @pytest.mark.parametrize("mod,kind", [(funnel, "crypto"), (fx_funnel, "fx")])
    async def test_pop_on_exception(self, monkeypatch, mod, kind):
        async def boom(*a, **kw):
            raise RuntimeError("provider 503")
        eng = FakeEngine(kind=kind, mtf=False)
        await _run_one_candidate(monkeypatch, mod, eng, _settings(symbols=["BTCUSDT"]), boom)
        assert "BTCUSDT" not in eng.funnel_deep_at
        assert any(lv == "ERROR" and "modelo potente fallido" in t for lv, t in eng.logs)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("mod,kind", [(funnel, "crypto"), (fx_funnel, "fx")])
    async def test_kept_on_success(self, monkeypatch, mod, kind):
        async def ok(*a, **kw):
            return 0
        eng = FakeEngine(kind=kind, mtf=False)
        await _run_one_candidate(monkeypatch, mod, eng, _settings(symbols=["BTCUSDT"]), ok)
        assert "BTCUSDT" in eng.funnel_deep_at, eng.logs


# ======================= (B) constants / settings =======================
class TestConstants:
    def test_fx_rr(self):
        assert fx_funnel.TREND_RR == 1.6 and fx_funnel.ADAPTED_RR == 1.35 and fx_funnel.RANGE_RR == 1.0
        assert fx_funnel.SPREAD_ATR_MAX == 0.22 and (fx_funnel.SPREAD_SL_MAX, fx_funnel.SPREAD_SL_MAX_RANGE) == (0.22, 0.15)
        assert fx_funnel.RANGE_MIN_ACTIVITY == 0.30 and (fx_funnel.RANGE_WINDOW_BARS, fx_funnel.RANGE_MAX_TRIES) == (12, 2)
        assert (fx_funnel.FX_D1_RSI_LOW, fx_funnel.FX_D1_RSI_HIGH) == (25.0, 75.0)

    def test_crypto_untouched(self):
        assert funnel.TREND_RR == 2.0 and funnel.ADAPTED_RR == 1.5
        assert not hasattr(funnel, "SPREAD_ATR_MAX") and not hasattr(funnel, "range_wear_block") and not hasattr(funnel, "fx_daily_block")
        m = {"atr": 1.0, "spread": 0.9, "adx": 25.0, "activity_kind": "volumen", "activity": 2.0}
        assert funnel.stage0(m) is None   # no spread filter in crypto
        s = Settings()
        assert s.partial_tp_r == 1.5

    def test_fx_prompt_texts(self):
        assert "1.6:1" in fx_funnel.__dict__.get("STAGE2_SYS", "") or "1.6:1 en tendencia" in open(fx_funnel.__file__).read()
        assert "2:1 en tendencia" not in open(fx_funnel.__file__).read()

    def test_fx_settings_defaults(self):
        s = FxSettings()
        assert s.be_start_r == 0.75 and s.partial_tp_r == 1.15 and s.range_trading_enabled is False


# ======================= (B) FX stage 0 =======================
def _m0(**kw):
    base = {"atr": 1.0, "spread": 0.05, "adx": 25.0, "activity_kind": "volumen", "activity": 2.0, "market_kind": "fx", "range_edge": None,
            "supply": None, "demand": None, "rsi": 50, "regime": None}
    base.update(kw)
    return base


class TestFxStage0:
    def test_spread_atr(self):
        why = fx_funnel.stage0(_m0(spread=0.25))
        assert why and why.startswith("spread alto frente al ATR") and "25% > 22%" in why
        assert fx_funnel.stage0(_m0(spread=0.20)) is None

    def test_range_activity(self):
        why = fx_funnel.stage0(_m0(range_edge="EXTREMO_DEMANDA", activity=0.2, adx=10))
        assert why and "sin actividad" in why
        assert fx_funnel.stage0(_m0(range_edge="EXTREMO_DEMANDA", activity=0.35, adx=10)) is None
        assert fx_funnel.stage0(_m0(range_edge="EXTREMO_DEMANDA", activity=0.1, activity_kind="rango", adx=10)) is None

    def test_spread_checked_before_range(self):
        assert fx_funnel.stage0(_m0(range_edge="EXTREMO_OFERTA", spread=0.3)).startswith("spread alto")


# ======================= (B) FX daily RSI block =======================
def _md(rsi, turn=None):
    return {"mtf": {"1d": {"rsi": rsi, "trend": "BAJISTA"}, "4h": {"trend": "BAJISTA"}}, "turn": turn}


class TestFxDailyBlock:
    def test_short_low_rsi(self):
        assert fx_funnel.fx_daily_block(_md(25), {"side": "short"}) == "tendencia diaria sobreextendida en FX (RSI 1D extremo)"
        assert fx_funnel.fx_daily_block(_md(26), {"side": "short"}) is None
        assert fx_funnel.fx_daily_block(_md(20), {"side": "long"}) is None

    def test_long_high_rsi(self):
        assert fx_funnel.fx_daily_block(_md(75), {"side": "long"})
        assert fx_funnel.fx_daily_block(_md(74.9), {"side": "long"}) is None

    def test_exemptions(self):
        assert fx_funnel.fx_daily_block(_md(20), {"side": "short", "range_edge": "EXTREMO_OFERTA"}) is None
        turn = next(k for k, v in fx_funnel.TURN_SIDE.items() if v == "short")
        assert fx_funnel.fx_daily_block(_md(20, turn), {"side": "short"}) is None
        opp = next(k for k, v in fx_funnel.TURN_SIDE.items() if v == "long")
        assert fx_funnel.fx_daily_block(_md(20, opp), {"side": "short"})
        assert fx_funnel.fx_daily_block({"mtf": None}, {"side": "short"}) is None


# ======================= (B) FX range wear =======================
class _TradeColl:
    def __init__(self, docs):
        self.docs = docs

    def find(self, q, proj=None):
        since = q["closed_at"]["$gte"]
        rows = [d for d in self.docs if d["symbol"] == q["symbol"] and d["side"] == q["side"] and d.get("rr_target") == q["rr_target"] and d["closed_at"] >= since]

        class _C:
            async def to_list(s2, n):
                return rows[:n]
        return _C()


def _wear_eng(docs):
    return types.SimpleNamespace(db=types.SimpleNamespace(trades=_TradeColl(docs)))


class TestRangeWear:
    @pytest.mark.asyncio
    async def test_sl_in_window(self):
        eng = _wear_eng([{"symbol": "EURUSD", "side": "long", "rr_target": 1.0, "reason": "SL", "closed_at": _iso_ago(5 * 3600)}])
        assert (await fx_funnel.range_wear_block(eng, "EURUSD", "long", "1h")).startswith("rango roto recientemente")

    @pytest.mark.asyncio
    async def test_two_tries(self):
        eng = _wear_eng([{"symbol": "EURUSD", "side": "long", "rr_target": 1.0, "reason": "TP", "closed_at": _iso_ago(h * 3600)} for h in (2, 6)])
        assert await fx_funnel.range_wear_block(eng, "EURUSD", "long", "1h") == "zona de rango agotada (máx. 2 entradas en 12 velas)"

    @pytest.mark.asyncio
    async def test_outside_window_other_side_or_trend_ok(self):
        eng = _wear_eng([
            {"symbol": "EURUSD", "side": "long", "rr_target": 1.0, "reason": "SL", "closed_at": _iso_ago(13 * 3600)},
            {"symbol": "EURUSD", "side": "short", "rr_target": 1.0, "reason": "SL", "closed_at": _iso_ago(3600)},
            {"symbol": "EURUSD", "side": "long", "rr_target": 1.6, "reason": "SL", "closed_at": _iso_ago(3600)},
            {"symbol": "EURUSD", "side": "long", "rr_target": 1.0, "reason": "TP", "closed_at": _iso_ago(3600)},
        ])
        assert await fx_funnel.range_wear_block(eng, "EURUSD", "long", "1h") is None
        assert await fx_funnel.range_wear_block(types.SimpleNamespace(db=types.SimpleNamespace()), "EURUSD", "long", "1h") is None


# ======================= (B) FX no re-roll in run =======================
class TestFxNoReroll:
    @pytest.mark.asyncio
    async def test_signal_key_skips_and_stage1_names_removed(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        eng = FakeEngine(kind="fx", mtf=False)
        monkeypatch.setattr(fx_funnel, "stage0", lambda m: None)
        monkeypatch.setattr(fx_funnel, "overext_discard", lambda m, t=None: None)
        monkeypatch.setattr(fx_funnel, "pullback_block", lambda m, side: None)
        seen, deep = {}, []

        async def s1(kind, tf, rows, limit, usage_kind):
            seen["rows"] = set(rows)
            return {"candidates": [{"symbol": "BTCUSDT", "side": "long", "reason": "r"}, {"symbol": "ETHUSDT", "side": "long", "reason": "r"}], "model": "fast", "ms": 1}
        monkeypatch.setattr(fx_funnel, "stage1", s1)

        async def fake_deep(engine, settings, cand, m, frame, s1r):
            deep.append(cand["symbol"])
            return 0
        monkeypatch.setattr(fx_funnel, "_deep", fake_deep)
        df, hv = await eng.funnel_frame("BTCUSDT", "15m")
        ts = fx_funnel.metrics(df, fx_funnel.closed_index(df, "15m"), hv, 100.0)["candle_ts"]
        eng.signal_keys.add(fx_funnel._key("BTCUSDT", ts))
        await fx_funnel.run(eng, _settings())
        assert seen["rows"] == {"ETHUSDT"}
        assert deep == ["ETHUSDT"]
        assert "BAJA_CONFIANZA" in eng.analysis["BTCUSDT"]["funnel"]["text"]


# ======================= (B) FX _deep: spread vs SL, adaptive 1.35 =======================
async def _call_deep(monkeypatch, spread, cand_extra=None, rr_block=None, regime=None, range_trading_enabled=False):
    await _force_in_hours(monkeypatch)
    eng = FakeEngine(kind="fx", mtf=False)
    df, hv = await eng.funnel_frame("BTCUSDT", "15m")
    i = fx_funnel.closed_index(df, "15m")
    m = fx_funnel.metrics(df, i, hv, 100.0)
    m.update({"spread": spread, "tf": "15m", "market_kind": "fx", "range_edge": None, "regime": regime, "bias": None})

    async def s2(*a, **kw):
        return {"decision": "BUY", "confidence": 80, "reasoning": "ok", "sl": None, "model": "strong", "ms": 1, "rule": None}
    monkeypatch.setattr(fx_funnel, "stage2", s2)
    monkeypatch.setattr(fx_funnel, "counter_turn", lambda m, side: False)
    if rr_block is not None:
        monkeypatch.setattr(fx_funnel, "rr_block", rr_block)
        monkeypatch.setattr(fx_funnel, "swing_block", lambda *a, **kw: None)
    cand = {"symbol": "BTCUSDT", "side": "long", "reason": "r", **(cand_extra or {})}
    s1 = {"model": "fast", "ms": 1}
    settings = _settings(atr_levels_enabled=True, atr_sl_mult=2.0, range_trading_enabled=range_trading_enabled)   # dist = 2 ATR = 2.0
    found = await fx_funnel._deep(eng, settings, cand, m, (df, i, hv), s1)
    return eng, found, m


class TestFxDeep:
    @pytest.mark.asyncio
    async def test_trend_spread_pass(self, monkeypatch):
        eng, found, _ = await _call_deep(monkeypatch, spread=0.5, rr_block=lambda *a, **kw: None)   # 25 % of SL > 22 %
        assert found == 0 and not eng.opened
        notes = [d.get("note", "") for d in eng.db.signals.docs]
        assert any(n.startswith("PASS por spread excesivo frente al stop (25% del SL)") for n in notes), notes

    @pytest.mark.asyncio
    async def test_trend_spread_ok(self, monkeypatch):
        eng, found, _ = await _call_deep(monkeypatch, spread=0.4, rr_block=lambda *a, **kw: None)   # 20 %
        assert not any("spread excesivo" in t for _, t in eng.logs)
        assert eng.opened and found == 1

    @pytest.mark.asyncio
    async def test_range_spread_pass(self, monkeypatch):
        eng, found, _ = await _call_deep(monkeypatch, spread=0.4, rr_block=lambda *a, **kw: None, regime="RANGO", range_trading_enabled=True)   # 20 % > 15 %
        assert found == 0 and any("spread excesivo" in t and "20% del SL" in t for _, t in eng.logs)
        eng2, found2, _ = await _call_deep(monkeypatch, spread=0.28, rr_block=lambda *a, **kw: None, regime="RANGO", range_trading_enabled=True)   # 14 %
        assert not any("spread excesivo" in t for _, t in eng2.logs)

    @pytest.mark.asyncio
    async def test_adaptive_135(self, monkeypatch):
        def rrb(m, side, price, dist, rr, ranging, gap_atr=0):
            return "oferta cercana" if rr > 1.4 else None
        eng, found, m = await _call_deep(monkeypatch, spread=0.0, rr_block=rrb)
        assert found == 1 and eng.opened
        assert any("R:R adaptado a 1.35:1 por zona cercana" in t for _, t in eng.logs)
        sig = eng.db.signals.docs[-1]
        assert abs(sig["tp"] - (m["price"] + 1.35 * 2.0)) < 1e-9
        assert sig["context"]["funnel"]["rr_target"] == 1.35

    @pytest.mark.asyncio
    async def test_adaptive_reason_text(self, monkeypatch):
        def rrb(m, side, price, dist, rr, ranging, gap_atr=0):
            return "oferta cercana" if rr > 1.4 else None
        eng, _, _ = await _call_deep(monkeypatch, spread=0.0, rr_block=rrb)
        reasons = " ".join(eng.db.signals.docs[-1]["reasons"])
        assert "R:R adaptado a 1.35:1" in reasons, reasons

    @pytest.mark.asyncio
    async def test_trend_target_16(self, monkeypatch):
        eng, found, m = await _call_deep(monkeypatch, spread=0.0, rr_block=lambda *a, **kw: None)
        sig = eng.db.signals.docs[-1]
        assert abs(sig["tp"] - (m["price"] + 1.6 * 2.0)) < 1e-9
