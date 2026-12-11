"""Iter136 — funnel unblock (7 changes from the 24h production-log review):
(1) ai_advisor._ask timeout measures only the provider call (not the _gate queue) and never has an empty message;
(2) funnel._mtf falls back to a cached frame (< MTF_STALE_SEC) when the refetch fails;
(3) MIN_ADX 15, crypto/fx volume thresholds, range_ema_lock adx/spread rule, range constants;
(4) pullback MIXTA structure + EMA200 rule, MAX_CANDIDATES 4, CONTINUACIÓN INTRADÍA prompt;
(5) confidence == threshold opens, calibration uses >=, DEEP_SYSTEM timing rule, fx late 0.60;
(6) zones k=5 / SL buffer / free-path constants + adaptive 1.5:1 in _deep;
(7) learned-rule PASS → one REGLA shadow per candle with rule_id; shadow_miss auto-disables; ACTIVE_LIMIT 6; trade_learning MALA + confidence >= 80.
No real LLM: fakes + monkeypatch only."""
import asyncio
import inspect
import os
import time
from types import SimpleNamespace

import pytest
import pytest_asyncio

import ai_advisor
import ai_funnel
import ai_rules
import funnel
import performance
import shadow as shadow_mod
import trade_learning
from fx import shadow as fx_shadow
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours, _trend_df

_REAL_RR_BLOCK = funnel.rr_block   # conftest replaces rr_block with a no-op for most modules: the adaptive R:R tests need the real one


# ---------- (1) ai_advisor._ask timeout ----------
class _TD:
    def __init__(self, content):
        self.content = content


class _SD:
    finish_reason = "stop"
    usage = None


class _Chat:
    _probe = True
    _kind = "test"

    def __init__(self, delay):
        self.delay = delay

    async def stream_message(self, msg):
        await asyncio.sleep(self.delay)
        yield _TD('{"ok": 1}')
        yield _SD()


@pytest.fixture
def fake_llm(monkeypatch):
    monkeypatch.setattr(ai_advisor, "TextDelta", _TD)
    monkeypatch.setattr(ai_advisor, "StreamDone", _SD)
    monkeypatch.setattr(ai_advisor, "_gate", asyncio.Semaphore(1))   # fresh semaphore bound to this test's loop

    async def noop(*a, **k):
        return None
    monkeypatch.setattr(ai_advisor, "record_usage", noop)
    monkeypatch.setattr(ai_advisor, "_mark_failure", noop)
    monkeypatch.setattr(ai_advisor, "_mark_ok", noop)


class TestAskTimeout:
    @pytest.mark.asyncio
    async def test_queue_time_does_not_count(self, fake_llm):
        async def hold():
            async with ai_advisor._gate:
                await asyncio.sleep(0.6)
        t = asyncio.create_task(hold())
        await asyncio.sleep(0.02)
        t0 = time.monotonic()
        text = await ai_advisor._ask(_Chat(0.05), "x", timeout=0.3)   # waits ~0.6 s behind the gate, provider answers in 0.05 s
        assert text == '{"ok": 1}'
        assert time.monotonic() - t0 >= 0.5
        await t

    @pytest.mark.asyncio
    async def test_slow_provider_raises_non_empty_timeout(self, fake_llm):
        with pytest.raises(asyncio.TimeoutError) as e:
            await ai_advisor._ask(_Chat(1.0), "x", timeout=0.2)
        assert str(e.value) == "timeout del proveedor IA (0.2 s sin respuesta)"

    @pytest.mark.asyncio
    async def test_no_timeout_still_works(self, fake_llm):
        assert await ai_advisor._ask(_Chat(0.01), "x") == '{"ok": 1}'

    def test_callers_pass_their_timeouts(self):
        assert "timeout=FAST_TIMEOUT_SEC" in inspect.getsource(funnel.stage1)
        assert "timeout=DEEP_TIMEOUT_SEC" in inspect.getsource(funnel.stage2)
        assert "timeout=FAST_TIMEOUT_SEC" in inspect.getsource(ai_funnel.rules_check)
        assert funnel.FAST_TIMEOUT_SEC > 0 and funnel.DEEP_TIMEOUT_SEC > 0 and ai_funnel.FAST_TIMEOUT_SEC > 0


# ---------- (2) _mtf stale-cache fallback ----------
class _MtfEng:
    funnel_tfs = ("4h", "1h")

    def __init__(self, age):
        df = _trend_df()
        self.funnel_mtf_cache = {("BTCUSDT", tf): (time.time() - age, df) for tf in self.funnel_tfs}
        self.calls = 0

    async def funnel_frame(self, symbol, tf, limit=250):
        self.calls += 1
        raise RuntimeError("MT bridge hiccup")


class TestMtfFallback:
    def test_constant(self):
        assert funnel.MTF_STALE_SEC == 14400

    @pytest.mark.asyncio
    async def test_reuses_recent_cache(self, caplog):
        eng = _MtfEng(age=1000)   # older than every TTL (refetch) but younger than 4 h
        out = await funnel._mtf(eng, "BTCUSDT", 100.0)
        assert eng.calls == 2 and set(out) == {"4h", "1h"} and out["4h"]["trend"] in ("ALCISTA", "BAJISTA", "MIXTA")
        assert any("se reutiliza la vela en caché" in r.getMessage() for r in caplog.records)

    @pytest.mark.asyncio
    async def test_too_old_cache_reraises(self):
        with pytest.raises(RuntimeError):
            await funnel._mtf(_MtfEng(age=15000), "BTCUSDT", 100.0)

    @pytest.mark.asyncio
    async def test_no_cache_reraises(self):
        eng = _MtfEng(age=0)
        eng.funnel_mtf_cache = {}
        with pytest.raises(RuntimeError):
            await funnel._mtf(eng, "BTCUSDT", 100.0)


# ---------- (3) stage-0 thresholds ----------
def _g(**over):
    return {"adx": 25, "activity": 1.0, "activity_kind": "volumen", **over}


class TestGates:
    def test_constants(self):
        from fx import funnel as fx_funnel
        assert (funnel.MIN_ADX, funnel.MIN_VOLUME, fx_funnel.FX_MIN_VOLUME) == (15, 0.45, 0.25)
        assert (funnel.RANGE_ZONE_ATR, funnel.RANGE_TOUCHES, funnel.RANGE_RSI, funnel.RANGE_CROSSES) == (0.55, 1, (45, 55), 5)

    def test_volume_fx_vs_crypto(self):
        from fx import funnel as fx_funnel   # FX volume floor lives in the isolated FX funnel
        assert fx_funnel.trend_gate(_g(activity=0.3, market_kind="fx")) is None
        assert "volumen débil" in fx_funnel.trend_gate(_g(activity=0.24, market_kind="fx"))
        assert "volumen débil" in funnel.trend_gate(_g(activity=0.3, market_kind="fx"))   # crypto funnel: 0.45 always
        assert "volumen débil" in funnel.trend_gate(_g(activity=0.44, market_kind="crypto"))
        assert "volumen débil" in funnel.trend_gate(_g(activity=0.3))            # no kind → crypto threshold
        assert funnel.trend_gate(_g(activity=0.45, market_kind="crypto")) is None

    def test_adx_15(self):
        assert funnel.trend_gate(_g(adx=15)) is None
        assert "ADX 14.9 < 15" in funnel.trend_gate(_g(adx=14.9))

    @pytest.mark.parametrize("adx,e20,e200,locked", [(16, 101.0, 102.3, True), (15.9, 101.0, 102.3, False),
                                                      (16, 101.0, 102.1, False), (30, 101.0, 101.5, False)])
    def test_range_ema_lock(self, adx, e20, e200, locked):
        m = {"close": 100.0, "ema20": e20, "ema200": e200, "adx": adx, "atr": 1.0}   # demand edge with close under both EMAs
        assert bool(funnel.range_ema_lock(m, "EXTREMO_DEMANDA")) is locked

    def test_run_sets_market_kind(self):
        assert 'm["market_kind"] = tf, kind' in inspect.getsource(funnel.run)


# ---------- (4) pullback ----------
def _pb(top="ALCISTA", close=99.0, ema200=98.5, price=99.0, ema20=101.0, ema50=100.5, mid_ema50=None):
    return {"atr": 1.0, "price": price, "close": close, "ema20": ema20, "ema50": ema50, "ema200": ema200, "swing_low": 90.0, "swing_high": 110.0,
            "mtf": {"4h": {"trend": top}, "1h": {"trend": "MIXTA", "adx": 20, "ema50": mid_ema50}}}


class TestPullback:
    def test_constants_and_prompt(self):
        assert funnel.PULLBACK_ZONE_ATR == 0.9 and funnel.MAX_CANDIDATES == 4
        assert "CONTINUACIÓN INTRADÍA" in funnel.MTF_SYSTEM

    def test_mixta_structure_allowed(self):
        assert funnel.pullback_block(_pb(top="MIXTA"), "long") is None
        assert funnel.pullback_block(_pb(top="ALCISTA"), "long") is None
        assert funnel.pullback_block(_pb(top="BAJISTA"), "long") == "4H no apoya el lado"

    def test_ema200_rule(self):
        assert funnel.pullback_block(_pb(close=99.25, price=99.25, ema200=99.5), "long") is None          # 0.25 ATR under EMA200: allowed
        assert "perforó la EMA200" in funnel.pullback_block(_pb(close=99.1, price=99.1, ema200=99.5), "long")   # 0.4 ATR under: reversal

    def test_testing_levels_include_ema200_and_mid_ema50(self):
        far = dict(ema20=105.0, ema50=104.0, close=100.0, price=100.0)
        assert funnel.pullback_block(_pb(ema200=99.5, **far), "long") is None                      # testing the EMA200 (0.5 ATR)
        assert "no está testeando" in funnel.pullback_block(_pb(ema200=95.0, **far), "long")
        assert funnel.pullback_block(_pb(ema200=95.0, mid_ema50=100.8, **far), "long") is None     # EMA50 of 1H within 0.9 ATR


# ---------- (5)(6) constants ----------
class TestConstants:
    def test_values(self):
        from fx.engine_signals import SignalsMixin
        assert funnel.SL_BUFFER_ATR == 0.15 and funnel.RR_FREE_4H == 0.60 and funnel.RR_FREE_ENTRY == 0.20 and funnel.ADAPTED_RR == 1.5
        assert inspect.signature(funnel.zones).parameters["k"].default == 5
        assert SignalsMixin.funnel_late_atr == 0.60
        assert "TIMING Y FRENO DE VELA" in funnel.DEEP_SYSTEM and "VELA DE FRENO OBLIGATORIA" not in funnel.DEEP_SYSTEM


# ---------- _deep harness ----------
class _Eng(FakeEngine):
    def __init__(self):
        super().__init__(mtf=True, funnel_rich=True)
        self.shadow_kw = []

    async def funnel_shadow(self, *a, **kw):
        self.shadows.append(a)
        self.shadow_kw.append(kw)


def _dm(side="long", supply_4h=None, regime=None):
    return {"price": 100.0, "close": 100.0, "ema20": 99.8, "ema50": 99.5, "ema200": 98.0, "rsi": 55, "macd_hist": 0.1, "adx": 25, "atr": 1.0,
            "activity": 1.2, "activity_kind": "volumen", "trend": "ALCISTA", "candle_ts": 1_700_000_000_000, "rich": True, "tf": "15m",
            "demand": None, "supply": None, "bias": "long", "regime": regime, "market_kind": "crypto",
            "mtf": {"4h": {"tf": "4h", "trend": "ALCISTA", "adx": 25, "ema50": 95.0, "ema200": 90.0, "supply": supply_4h, "demand": None},
                    "1h": {"tf": "1h", "trend": "ALCISTA", "adx": 22, "ema50": 99.0, "ema200": 97.0}}}


def _patch_deep(monkeypatch, res):
    async def s2(*a, **k):
        return dict(res)

    async def no_rules(db, symbol=None):
        return []
    hits = []

    async def hit(db, rid):
        hits.append(rid)
    monkeypatch.setattr(funnel, "stage2", s2)
    monkeypatch.setattr(ai_rules, "active", no_rules)
    monkeypatch.setattr(ai_rules, "hit", hit)
    monkeypatch.setattr(funnel, "rr_block", _REAL_RR_BLOCK)
    return hits


_S1 = {"model": "fast", "ms": 1}
_CAND = {"symbol": "BTCUSDT", "side": "long", "reason": "retroceso"}


def _buy(conf=80, sl=99.0):
    return {"decision": "BUY", "confidence": conf, "sl": sl, "tp": None, "rule": None, "reasoning": "ok", "model": "deep", "ms": 1}


class TestConfidenceThreshold:
    @pytest.mark.asyncio
    async def test_equal_threshold_opens(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, _buy(conf=60))
        eng = _Eng()
        assert await funnel._deep(eng, _settings(ai_min_confidence=60), dict(_CAND), _dm(), (None, 0, True), _S1) == 1
        assert len(eng.opened) == 1 and eng.db.signals.docs[0]["ai_decision"] == "APROBADA" and not eng.shadows

    @pytest.mark.asyncio
    async def test_below_threshold_shadows(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, _buy(conf=59))
        eng = _Eng()
        await funnel._deep(eng, _settings(ai_min_confidence=60), dict(_CAND), _dm(), (None, 0, True), _S1)
        assert not eng.opened and eng.shadows[0][4] == "BAJA_CONFIANZA"

    @pytest.mark.asyncio
    async def test_calibration_uses_ge(self):
        class _C:
            def __init__(self, rows):
                self.rows = rows

            def find(self, *a, **k):
                rows = self.rows

                async def gen():
                    for r in rows:
                        yield r
                return gen()
        db = SimpleNamespace(shadow_trades=_C([{"ai_confidence": 60, "pnl": 5.0}]), signals=_C([]), trades=_C([]))
        lv = {x["threshold"]: x["trades"] for x in (await performance.confidence_calibration(db))["levels"]}
        assert lv[60] == 1 and lv[70] == 0


class TestAdaptiveRR:
    def _sup(self, low):
        return {"low": low, "high": low + 0.4, "dist_atr": low - 100.0, "touches": 2}

    @pytest.mark.asyncio
    async def test_two_to_one_blocked_opens_at_15(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, _buy())
        eng = _Eng()   # stop 1.0 ATR + 0.15 buffer = 1.15 · 4H supply 1.2 ATR away: < 60 % of 2.3 but >= 60 % of 1.725
        await funnel._deep(eng, _settings(atr_levels_enabled=False), dict(_CAND), _dm(supply_4h=self._sup(101.2)), (None, 0, True), _S1)
        assert len(eng.opened) == 1
        doc = eng.db.signals.docs[0]
        assert doc["tp"] == pytest.approx(100 + 1.5 * 1.15, abs=1e-6) and doc["context"]["funnel"]["rr_target"] == 1.5
        assert any("R:R adaptado a 1.5:1 por zona cercana" in r for r in doc["reasons"])
        assert any("R:R adaptado a 1.5:1 por zona cercana" in t for lv, t in eng.logs if lv == "RISK")

    @pytest.mark.asyncio
    async def test_both_blocked_pass(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, _buy())
        eng = _Eng()
        await funnel._deep(eng, _settings(atr_levels_enabled=False), dict(_CAND), _dm(supply_4h=self._sup(100.9)), (None, 0, True), _S1)
        assert not eng.opened
        doc = eng.db.signals.docs[0]
        assert doc["ai_decision"] == "PASS" and "falta de recorrido para 2:1" in doc["note"]

    @pytest.mark.asyncio
    async def test_free_path_stays_two_to_one(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, _buy())
        eng = _Eng()
        await funnel._deep(eng, _settings(atr_levels_enabled=False), dict(_CAND), _dm(supply_4h=self._sup(110.0)), (None, 0, True), _S1)
        assert len(eng.opened) == 1 and eng.db.signals.docs[0]["context"]["funnel"]["rr_target"] == 2.0


# ---------- (7) learned rules ----------
class TestRuleShadow:
    @pytest.mark.asyncio
    async def test_rule_pass_one_shadow_per_candle(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        rule = {"id": "65f000000000000000000001", "text": "TEST_ no comprar bajo la EMA200 de 4H"}
        hits = _patch_deep(monkeypatch, {"decision": "PASS", "confidence": 30, "sl": None, "tp": None, "rule": rule, "reasoning": "regla", "model": "deep", "ms": 1})
        eng = _Eng()
        for _ in range(2):
            await funnel._deep(eng, _settings(), dict(_CAND), _dm(), (None, 0, True), _S1)
        assert len(eng.shadows) == 1 and eng.shadows[0][4] == "REGLA" and eng.shadow_kw[0]["rule_id"] == rule["id"]
        sig = eng.shadows[0][2]
        assert sig["side"] == "long" and sig["tp"] - sig["price"] == pytest.approx(2 * (sig["price"] - sig["sl"]))
        assert hits == [rule["id"]] * 2 and len(eng.db.signals.docs) == 2 and not eng.opened

    @pytest.mark.asyncio
    async def test_plain_pass_no_shadow(self, monkeypatch):
        await _force_in_hours(monkeypatch)
        _patch_deep(monkeypatch, {"decision": "PASS", "confidence": 30, "sl": None, "tp": None, "rule": None, "reasoning": "nada", "model": "deep", "ms": 1})
        eng = _Eng()
        await funnel._deep(eng, _settings(), dict(_CAND), _dm(), (None, 0, True), _S1)
        assert not eng.shadows

    def test_engines_accept_rule_id(self):
        import engine as crypto_engine
        from fx.engine_signals import SignalsMixin
        assert "rule_id" in inspect.signature(crypto_engine.TradingEngine.funnel_shadow).parameters
        assert "rule_id" in inspect.signature(SignalsMixin.funnel_shadow).parameters
        assert "REGLA" in shadow_mod.KINDS and "REGLA" in fx_shadow.KINDS


@pytest_asyncio.fixture
async def scratch_db():
    from motor.motor_asyncio import AsyncIOMotorClient
    cl = AsyncIOMotorClient(os.environ["MONGO_URL"])
    name = f"pytest_inproc_iter136_{os.getpid()}"
    yield cl[name]
    await cl.drop_database(name)
    cl.close()


def _rule_engine(db):
    eng = SimpleNamespace(db=db, logs=[], tgs=[])

    async def log(level, text):
        eng.logs.append((level, text))

    async def tg(text, kind=None):
        eng.tgs.append(text)
    eng.log, eng.tg = log, tg
    return eng


class TestShadowMiss:
    @pytest.mark.asyncio
    async def test_increments_and_disables_at_two(self, scratch_db):
        r = await ai_rules.auto_add(scratch_db, "TEST_ regla de prueba iter136", "t1", "MALA")
        eng = _rule_engine(scratch_db)
        d = {"rule_id": r["id"], "symbol": "BTCUSDT"}
        assert await ai_rules.shadow_miss(eng, d, -3.0, "SL") is None                     # loser: no miss
        assert await ai_rules.shadow_miss(eng, d, 2.0, "TRAILING") is None                # win but not TP
        assert await ai_rules.shadow_miss(eng, {"symbol": "X"}, 2.0, "TP") is None        # not a rule shadow
        one = await ai_rules.shadow_miss(eng, d, 2.0, "TP")
        assert one["misses"] == 1 and one["enabled"] is True and not eng.tgs
        two = await ai_rules.shadow_miss(eng, d, 2.0, "TP")
        assert two["misses"] == 2 and two["enabled"] is False and ai_rules.MAX_MISSES == 2
        assert len(eng.tgs) == 1 and any("APAGADA" in t for _, t in eng.logs)
        assert (await scratch_db.ai_rule_events.find_one({"action": "DESACTIVAR"}))["text"] == r["text"]

    @pytest.mark.asyncio
    async def test_active_limit_six(self, scratch_db):
        for i in range(8):
            await ai_rules.auto_add(scratch_db, f"TEST_ regla numero {i} iter136", f"t{i}", "MALA")
        rules = await ai_rules.active(scratch_db, "BTCUSDT")
        assert ai_rules.ACTIVE_LIMIT == 6 and len(rules) == 6 and rules[0]["text"].startswith("TEST_ regla numero 7")

    @pytest.mark.asyncio
    async def test_crypto_monitor_calls_shadow_miss(self, monkeypatch):
        seen = []

        async def sm(engine, d, net, reason):
            seen.append((d.get("rule_id"), reason, net > 0))
        monkeypatch.setattr(ai_rules, "shadow_miss", sm)
        from tests.test_iter103_bybit_hardening import _Coll
        db = SimpleNamespace(shadow_positions=_Coll(), shadow_trades=_Coll())
        await db.shadow_positions.insert_one({"symbol": "BTCUSDT", "side": "long", "sl": 98.0, "tp": 104.0, "initial_sl": 98.0, "entry_price": 100.0, "qty": 1.0,
                                              "fees": 0.0, "margin": 10.0, "breakeven": False, "atr": 1.0, "opened_at": funnel.now_iso(), "rule_id": "r1", "kind": "REGLA"})
        import risk
        await shadow_mod.monitor_shadows(SimpleNamespace(db=db), {"BTCUSDT": {"price": 105.0}}, risk.DEFAULT_RULES)
        assert seen == [("r1", "TP", True)] and len(db.shadow_trades.docs) == 1

    def test_fx_monitor_calls_shadow_miss(self):
        assert "ai_rules.shadow_miss(engine, d, net, reason)" in inspect.getsource(fx_shadow.monitor_shadows)


class TestTradeLearning:
    async def _learn(self, monkeypatch, verdict, confidence, pnl=-5.0):
        added = []

        async def list_rules(db):
            return []

        async def review(*a, **k):
            return {"verdict": verdict, "verdict_reason": "x", "lesson": "TEST_ no operar contra la EMA200", "confidence": confidence, "rule_actions": []}

        async def auto_add(db, text, tid, v):
            added.append(text)
            return None
        monkeypatch.setattr(ai_rules, "list_rules", list_rules)
        monkeypatch.setattr(ai_rules, "auto_add", auto_add)
        monkeypatch.setattr(trade_learning, "review", review)
        eng = _rule_engine(None)
        await trade_learning.learn(eng, SimpleNamespace(symbol="BTCUSDT", id="t1", pnl=pnl, side="long"))
        return added

    def test_constants(self):
        assert trade_learning.RULE_VERDICTS == ("MALA",) and trade_learning.RULE_MIN_CONFIDENCE == 80

    @pytest.mark.asyncio
    @pytest.mark.parametrize("verdict,conf,expected", [("MALA", 80, 1), ("MALA", 79, 0), ("EVITABLE", 95, 0), ("ACEPTABLE", 95, 0)])
    async def test_rule_only_on_confident_mala(self, monkeypatch, verdict, conf, expected):
        assert len(await self._learn(monkeypatch, verdict, conf)) == expected
