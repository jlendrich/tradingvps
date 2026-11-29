"""Iter129 — extra independent edge-case coverage for the counter-trend 1.3:1 path (funnel.counter_turn / counter_block,
risk.rules_for) and its interaction with the paper-position monitors. All LLM calls are monkeypatched; no live backend."""
import pytest
from bson import ObjectId
import funnel
import risk
from tests.test_iter110_monitor_partial import StubCryptoEngine, _make_pos, _insert, _FX_AVAILABLE
if _FX_AVAILABLE:
    from tests.test_iter110_monitor_partial import StubFxEngine
    import fx.risk as fx_risk
    from fx.symbols import SPECS as FX_SPECS
    from models import Position as FxPosition  # same Position class


# ------------- counter_turn edge cases -------------
class TestCounterTurnEdgeCases:
    def _m(self, **over):
        m = {"bias": "short", "turn": "GIRO_ALCISTA_CONFIRMADO"}
        m.update(over)
        return m

    def test_missing_bias_key(self):
        assert funnel.counter_turn({"turn": "GIRO_ALCISTA_CONFIRMADO"}, "long") is False

    def test_missing_turn_key(self):
        assert funnel.counter_turn({"bias": "short"}, "long") is False

    def test_empty_dict(self):
        assert funnel.counter_turn({}, "long") is False

    def test_unknown_turn_string(self):
        assert funnel.counter_turn(self._m(turn="GIRO_ALCISTA"), "long") is False
        assert funnel.counter_turn(self._m(turn="FOO"), "long") is False

    def test_bias_equal_to_side_rejects(self):
        assert funnel.counter_turn(self._m(bias="long"), "long") is False

    def test_short_counter_against_long_bias(self):
        m = {"bias": "long", "turn": "GIRO_BAJISTA_CONFIRMADO"}
        assert funnel.counter_turn(m, "short") is True
        assert funnel.counter_turn(m, "long") is False


# ------------- counter_block edge cases -------------
def _mlong(**over):
    """Long-side metrics with no barriers ahead by default; price 100, atr 1.0, tp 101.625."""
    m = {"atr": 1.0, "tf": "1h", "price": 100.0, "ema200": 90.0, "bias": "short", "turn": "GIRO_ALCISTA_CONFIRMADO",
         "mtf": {"1d": {"trend": "BAJISTA", "ema50": 120.0, "ema200": 130.0, "supply": None, "demand": None},
                 "4h": {"trend": "MIXTA", "ema50": 115.0, "ema200": 118.0}}}
    m.update(over)
    return m


class TestCounterBlockEdgeCases:
    TP = 101.625
    PRICE = 100.0

    def test_barrier_beyond_target_does_not_block(self):
        m = _mlong()
        m["mtf"]["4h"]["ema50"] = 101.7   # just past tp
        assert funnel.counter_block(m, "long", self.PRICE, self.TP) is None

    def test_demand_zone_never_blocks_a_long(self):
        """For a long, only supply zones ahead are checked, not demand zones."""
        m = _mlong()
        m["mtf"]["1d"]["demand"] = {"low": 101.0, "high": 101.3, "touches": 2, "dist_atr": 1.0}
        assert funnel.counter_block(m, "long", self.PRICE, self.TP) is None

    def test_supply_zone_never_blocks_a_short(self):
        m = {"atr": 1.0, "tf": "15m", "price": 100.0, "ema200": 110.0, "bias": "long", "turn": "GIRO_BAJISTA_CONFIRMADO",
             "mtf": {"4h": {"trend": "ALCISTA", "ema50": 85.0, "ema200": 82.0, "supply": {"low": 98.7, "high": 99.0, "touches": 2, "dist_atr": 1.3}, "demand": None},
                     "1h": {"ema50": 90.0, "ema200": 88.0}}}
        assert funnel.counter_block(m, "short", self.PRICE, 98.375) is None

    def test_price_already_inside_structure_zone_always_blocks(self):
        m = _mlong()
        m["mtf"]["1d"]["supply"] = {"low": 99.5, "high": 100.5, "touches": 2, "dist_atr": 0.0}
        why = funnel.counter_block(m, "long", self.PRICE, self.TP)
        assert why and "oferta de 1D" in why

    def test_only_barriers_ahead_of_price_are_checked(self):
        """EMA50 of 4h behind the long (lower price) must not block."""
        m = _mlong()
        m["mtf"]["4h"]["ema50"] = 99.5
        assert funnel.counter_block(m, "long", self.PRICE, self.TP) is None

    def test_mtf_empty_only_entry_ema200_checked(self):
        """With no mtf frame, only the entry-timeframe EMA200 can block."""
        m = {"atr": 1.0, "tf": "1h", "price": 100.0, "ema200": 101.0, "bias": "short",
             "turn": "GIRO_ALCISTA_CONFIRMADO", "mtf": {}}
        why = funnel.counter_block(m, "long", self.PRICE, self.TP)
        assert why and "EMA200 de 1H" in why

    def test_message_format_contains_atr_and_100pct(self):
        m = _mlong()
        m["mtf"]["4h"]["ema50"] = 101.0
        why = funnel.counter_block(m, "long", self.PRICE, self.TP)
        assert "1.3:1 de contratendencia" in why
        assert "ATR" in why
        assert "100%" in why


# ------------- rules_for Mongo round-trip -------------
class TestMongoRoundTrip:
    """BSON stores IEEE-754 doubles identically to Python float; rr_target == 1.3 must still match after a round-trip."""
    def test_bson_roundtrip_preserves_counter_rr_equality(self):
        import bson
        doc = bson.BSON.encode({"rr_target": risk.COUNTER_RR}).decode()
        assert doc["rr_target"] == risk.COUNTER_RR
        assert doc["rr_target"] == 1.3

        class _P:
            rr_target = doc["rr_target"]
            rules = None
        out = risk.rules_for({**risk.DEFAULT_RULES}, _P())
        assert out["partial_tp_enabled"] is False
        assert out["be_start_r"] == 0.85

    def test_funnel_and_risk_constants_match(self):
        assert funnel.COUNTER_RR == risk.COUNTER_RR == 1.3
        assert funnel.COUNTER_BE_R == risk.COUNTER_BE_R == 0.85


# ------------- rules_for interaction -------------
class TestRulesForInteraction:
    def _p(self, rr, rules=None):
        return type("P", (), {"rr_target": rr, "rules": rules})()

    def test_trailing_untouched_for_counter(self):
        base = {**risk.DEFAULT_RULES, "trailing_enabled": True, "trail_start_r": 1.7, "trail_atr_mult": 1.2}
        out = risk.rules_for(base, self._p(1.3))
        assert out["trailing_enabled"] is True
        assert out["trail_start_r"] == 1.7
        assert out["trail_atr_mult"] == 1.2

    def test_counter_be_start_is_min_of_bot_and_085(self):
        """Bot already uses a tighter be_start_r (e.g. 0.5): keep it, don't widen."""
        r = risk.rules_for({**risk.DEFAULT_RULES, "be_start_r": 0.5}, self._p(1.3))
        assert r["be_start_r"] == 0.5
        r = risk.rules_for({**risk.DEFAULT_RULES, "be_start_r": 1.5}, self._p(1.3))
        assert r["be_start_r"] == 0.85

    def test_position_rules_override_bypasses_counter_adjustments(self):
        """Documented behaviour: a manual-order rules dict wins outright; counter adjustments are NOT re-applied."""
        base = {**risk.DEFAULT_RULES, "partial_tp_enabled": True, "be_start_r": 1.0}
        out = risk.rules_for(base, self._p(1.3, {"partial_tp_enabled": True, "be_start_r": 2.0}))
        assert out["partial_tp_enabled"] is True
        assert out["be_start_r"] == 2.0

    def test_rr_target_none_passthrough(self):
        base = {**risk.DEFAULT_RULES}
        assert risk.rules_for(base, self._p(None)) is base

    def test_rr_target_two_passthrough(self):
        base = {**risk.DEFAULT_RULES, "partial_tp_enabled": True}
        assert risk.rules_for(base, self._p(2.0)) is base


# ------------- crypto monitor: counter 1.3 position behaviour -------------
class TestCounterPositionMonitor:
    @pytest.mark.asyncio
    async def test_counter_position_no_partial_at_plus_15r(self):
        """Even with partial_tp_r set to 1.0 R, a 1.3 position must not partial (partial_tp_enabled flipped off by rules_for)."""
        eng = StubCryptoEngine()
        base = {**risk.DEFAULT_RULES, "partial_tp_enabled": True, "partial_tp_r": 1.0, "partial_tp_pct": 50,
                "breakeven_enabled": True, "trailing_enabled": True}
        # Entry 100, SL 98 → R = 2. TP = 100 + 1.3*2 = 102.6. Push price to +1.0R (102) → no partial, BE already engaged (0.85R = 101.7).
        pos = await _insert(eng.db, _make_pos(eng.db, symbol="ARBUSDT", rr_target=1.3, entry=100.0, sl=98.0, tp=102.6))
        await eng._manage_paper_position(pos, 102.0, risk.rules_for(base, pos))
        doc = eng.db.positions.docs[ObjectId(pos.id)]
        assert doc["partial_done"] is False
        assert doc["qty"] == 0.1
        assert doc["breakeven"] is True
        assert not eng.partial_announces

    @pytest.mark.asyncio
    async def test_counter_position_breakeven_boundary(self):
        """At exactly +0.85R the SL must be moved to breakeven; at +0.84R it must NOT yet."""
        eng = StubCryptoEngine()
        base = {**risk.DEFAULT_RULES, "breakeven_enabled": True}
        pos = await _insert(eng.db, _make_pos(eng.db, symbol="SOLUSDT", rr_target=1.3, entry=100.0, sl=98.0, tp=102.6))
        await eng._manage_paper_position(pos, 100 + 0.84 * 2, risk.rules_for(base, pos))
        assert eng.db.positions.docs[ObjectId(pos.id)]["breakeven"] is False
        # Reload position state with updated mfe_r
        from models import Position
        pos2 = Position.from_mongo(eng.db.positions.docs[ObjectId(pos.id)])
        await eng._manage_paper_position(pos2, 100 + 0.85 * 2, risk.rules_for(base, pos2))
        assert eng.db.positions.docs[ObjectId(pos.id)]["breakeven"] is True


# ------------- FX monitor: counter 1.3 FX position -------------
@pytest.mark.skipif(not _FX_AVAILABLE, reason="fx module unavailable")
class TestFxCounterPosition:
    @pytest.mark.asyncio
    async def test_fx_counter_no_partial_and_be_at_085r(self):
        from datetime import datetime, timezone
        eng = StubFxEngine()
        base = {**fx_risk.DEFAULT_RULES, "partial_tp_enabled": True, "partial_tp_r": 1.0, "partial_tp_pct": 50,
                "breakeven_enabled": True, "trailing_enabled": True}
        sym = "EURUSD"
        spec = FX_SPECS[sym]
        eng.market.tickers[sym] = {"bid": 1.1, "ask": 1.1 + spec["spread"], "price": 1.1}
        entry, sl = 1.1000, 1.0950   # R = 0.005
        tp = round(entry + 1.3 * (entry - sl), 5)   # 1.10650
        pos = FxPosition(symbol=sym, side="long", strategy="x", rr_target=1.3,
                         entry_price=entry, qty=0.10, initial_qty=0.10, leverage=10,
                         margin=1000.0, sl=sl, tp=tp, initial_sl=sl, atr=0.001,
                         fees=0.0, mark_price=entry, horizon="short", entry_type="market")
        res = await eng.db.positions.insert_one(pos.to_mongo())
        pos.id = str(res.inserted_id)
        now = datetime.now(timezone.utc)
        # Price at +1.0R = 1.1050: no partial allowed, BE engaged (since 0.85R = 1.10425 crossed)
        await eng._manage_paper_position(pos, 1.1050, risk.rules_for(base, pos), now)
        doc = eng.db.positions.docs[ObjectId(pos.id)]
        assert doc["partial_done"] is False
        assert doc["qty"] == 0.10
        assert doc["breakeven"] is True
        assert not eng.partial_announces
