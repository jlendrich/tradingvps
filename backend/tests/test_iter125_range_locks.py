"""Iter125 — two locks of the range-edge path (EXTREMO_OFERTA / EXTREMO_DEMANDA, 1:1): (1) no edge tag when the close is on the trend side of both EMA20 and EMA200;
(2) the 1:1 target may not sit beyond the last opposite swing of the entry timeframe."""
import pytest
import funnel
from tests.test_iter103_bybit_hardening import _force_in_hours
from tests.test_iter119_range_edge_fit import _run


def _m(edge="supply", **over):
    near, far = {"low": 99.8, "high": 100.2, "touches": 3, "dist_atr": 0.2}, {"low": 97.0, "high": 97.4, "touches": 2, "dist_atr": 2.6}
    base = {"atr": 0.3, "adx": 16, "regime": "RANGO / CHOPPY",  # range_ema_lock only bites on an open trend: ADX >= 16 and EMA20/EMA200 > 1.2 ATR apart
            "_": None, "rsi": 65 if edge == "supply" else 35, "activity": 0.5, "activity_kind": "volumen", "close": 100.0, "ema20": 100.0, "ema200": 100.0,
            "supply": near if edge == "supply" else far, "demand": far if edge == "supply" else near}
    base.update(over)
    return base


class TestEmaLock:
    @pytest.mark.parametrize("ema20,ema200,tag", [(100.5, 101.0, None), (100.5, 99.0, "EXTREMO_DEMANDA"), (99.5, 101.0, "EXTREMO_DEMANDA"), (99.5, 99.0, "EXTREMO_DEMANDA"),
                                                  (100.0, 101.0, "EXTREMO_DEMANDA"), (100.5, 100.0, "EXTREMO_DEMANDA")])
    def test_demand_long_needs_the_close_above_one_ema(self, ema20, ema200, tag):
        assert funnel.range_edge(_m("demand", ema20=ema20, ema200=ema200)) == tag

    @pytest.mark.parametrize("ema20,ema200,tag", [(99.5, 99.0, None), (99.5, 101.0, "EXTREMO_OFERTA"), (100.5, 99.0, "EXTREMO_OFERTA"), (100.5, 101.0, "EXTREMO_OFERTA"),
                                                  (100.0, 99.0, "EXTREMO_OFERTA"), (99.5, 100.0, "EXTREMO_OFERTA")])
    def test_supply_short_needs_the_close_below_one_ema(self, ema20, ema200, tag):
        assert funnel.range_edge(_m("supply", ema20=ema20, ema200=ema200)) == tag

    def test_lock_uses_the_closed_candle_not_the_live_price(self):
        assert funnel.range_edge(_m("demand", ema20=100.5, ema200=101.0, price=102.0)) is None
        assert funnel.range_edge(_m("demand", ema20=99.5, ema200=99.0, price=98.0)) == "EXTREMO_DEMANDA"

    def test_lock_applies_with_choppy_regime_too(self):
        assert funnel.range_edge(_m("supply", adx=25, regime="RANGO / CHOPPY", ema20=99.0, ema200=98.0)) is None

    def test_stage0_explains_the_lock(self):
        m = _m("demand", ema20=100.5, ema200=101.0, activity=0.3)
        m["range_edge"] = funnel.range_edge(m)
        why = funnel.stage0(m)
        assert "volumen débil" in why and "EXTREMO_DEMANDA bloqueado" in why and "por debajo de EMA20 y EMA200" in why
        m = _m("supply", ema20=99.0, ema200=98.0, activity=0.3)
        m["range_edge"] = funnel.range_edge(m)
        assert "EXTREMO_OFERTA bloqueado" in funnel.stage0(m) and "por encima de EMA20 y EMA200" in funnel.stage0(m)

    def test_locked_pair_with_trend_strength_still_uses_the_trend_path(self):
        m = _m("supply", adx=25, regime="RANGO / CHOPPY", activity=2.0, ema20=99.0, ema200=98.0)
        m["range_edge"] = funnel.range_edge(m)
        assert m["range_edge"] is None and funnel.stage0(m) is None

    def test_reason_text(self):
        assert funnel.range_ema_lock(_m(), "EXTREMO_OFERTA") is None
        assert funnel.range_ema_lock({"atr": 1.0}, "EXTREMO_OFERTA") is None
        assert "tendencia bajista limpia" in funnel.range_ema_lock(_m(ema20=101, ema200=102), "EXTREMO_DEMANDA")


class TestSwingBlock:
    M = {"atr": 1.0, "tf": "15m", "swing_high": 100.6, "swing_low": 99.4}

    def test_long_target_beyond_the_swing_high_is_blocked(self):
        why = funnel.swing_block(self.M, "long", 100.0, 100.8)
        assert "último swing high de 15m" in why and "a 0.60 ATR" in why and "necesita 0.80 ATR" in why

    def test_short_target_beyond_the_swing_low_is_blocked(self):
        assert "último swing low de 15m" in funnel.swing_block(self.M, "short", 100.0, 99.2)

    @pytest.mark.parametrize("side,tp", [("long", 100.6), ("long", 100.5), ("short", 99.4), ("short", 99.5)])
    def test_target_up_to_the_swing_is_allowed(self, side, tp):
        assert funnel.swing_block(self.M, side, 100.0, tp) is None

    def test_swing_already_behind_the_price_is_no_obstacle(self):
        assert funnel.swing_block({**self.M, "swing_high": 99.9}, "long", 100.0, 101.0) is None
        assert funnel.swing_block({**self.M, "swing_low": 100.1}, "short", 100.0, 99.0) is None

    def test_no_swing_data_no_block(self):
        assert funnel.swing_block({"atr": 1.0}, "long", 100.0, 101.0) is None


def _with_swing(monkeypatch, swing_atr, side):
    inner = funnel.metrics

    def fake(df, i, has_volume, p, rich=False):
        m = inner(df, i, has_volume, p, rich)
        key = "swing_high" if side == "long" else "swing_low"
        m[key] = m["price"] + (1 if side == "long" else -1) * swing_atr * m["atr"]
        return m
    monkeypatch.setattr(funnel, "metrics", fake)


@pytest.mark.asyncio
@pytest.mark.parametrize("side,edge", [("long", "EXTREMO_DEMANDA"), ("short", "EXTREMO_OFERTA")])
async def test_range_trade_with_the_target_behind_a_06_atr_swing_is_discarded(monkeypatch, side, edge):
    """The losing pattern: stop 0.65 + 0.15 = 0.80 ATR → target 0.80 ATR, but the last opposite swing sits 0.6 ATR away."""
    await _force_in_hours(monkeypatch)
    eng, s = _run(monkeypatch, side=side, edge=edge, ai_sl_atr=0.65, opposite_atr=2.0)
    _with_swing(monkeypatch, 0.6, side)
    await funnel.run(eng, s)
    assert not eng.opened and not eng.shadows
    assert any("PASS por el TP 1:1 queda más allá del último swing" in t for _, t in eng.logs)
    doc = eng.db.signals.docs[0]
    assert doc["ai_decision"] == "PASS" if "ai_decision" in doc else True


@pytest.mark.asyncio
@pytest.mark.parametrize("side,edge", [("long", "EXTREMO_DEMANDA"), ("short", "EXTREMO_OFERTA")])
async def test_range_trade_with_the_swing_beyond_the_target_opens(monkeypatch, side, edge):
    await _force_in_hours(monkeypatch)
    eng, s = _run(monkeypatch, side=side, edge=edge, ai_sl_atr=0.65, opposite_atr=2.0)
    _with_swing(monkeypatch, 0.9, side)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


@pytest.mark.asyncio
async def test_trend_trade_ignores_the_swing_lock(monkeypatch):
    await _force_in_hours(monkeypatch)
    eng, s = _run(monkeypatch, side="long", edge=None, ai_sl_atr=1.0, opposite_atr=10)
    _with_swing(monkeypatch, 0.6, "long")
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


pytestmark = pytest.mark.usefixtures("no_trend_entry_lock")   # iter138 RSI / MTF-alignment lock is covered by test_iter138
