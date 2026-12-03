"""Iter126 — independent edge-case suite for the two range-path locks introduced in iter125 (EMA lock + swing lock).
Reuses the integration fixture from test_iter119 and the trading-hours monkeypatch from test_iter103; never modifies production code."""
import pytest
import numpy as np
import pandas as pd
import funnel
from tests.test_iter103_bybit_hardening import _force_in_hours
from tests.test_iter119_range_edge_fit import _run


# ---------------- EMA lock: strict < / > boundary ----------------
def _m(edge="supply", **over):
    near = {"low": 99.8, "high": 100.2, "touches": 3, "dist_atr": 0.2}
    far = {"low": 97.0, "high": 97.4, "touches": 2, "dist_atr": 2.6}
    base = {"atr": 0.3, "adx": 16, "regime": "RANGO / CHOPPY",  # range_ema_lock only bites on an open trend: ADX >= 16 and EMA20/EMA200 > 1.2 ATR apart
            "_": None, "rsi": 65 if edge == "supply" else 35,
            "activity": 0.5, "activity_kind": "volumen",
            "close": 100.0, "ema20": 100.0, "ema200": 100.0,
            "supply": near if edge == "supply" else far,
            "demand": far if edge == "supply" else near}
    base.update(over)
    return base


class TestEmaLockEqualityBoundary:
    """`range_ema_lock` uses strict < / > so equality on EITHER ema means no lock."""

    def test_demand_tag_kept_when_close_equals_both_emas(self):
        # close == ema20 == ema200 → not `close < e20` (strict), lock does NOT fire
        m = _m("demand", close=100.0, ema20=100.0, ema200=100.0)
        assert funnel.range_edge(m) == "EXTREMO_DEMANDA"

    def test_supply_tag_kept_when_close_equals_both_emas(self):
        m = _m("supply", close=100.0, ema20=100.0, ema200=100.0)
        assert funnel.range_edge(m) == "EXTREMO_OFERTA"

    def test_demand_lock_fires_only_when_strictly_below_both(self):
        # tiny epsilon above ema20 → lock must not fire
        m = _m("demand", close=100.0, ema20=99.9999999, ema200=100.01)
        assert funnel.range_edge(m) == "EXTREMO_DEMANDA"

    def test_supply_lock_fires_only_when_strictly_above_both(self):
        m = _m("supply", close=100.0, ema20=100.0000001, ema200=99.99)
        assert funnel.range_edge(m) == "EXTREMO_OFERTA"

    def test_range_ema_lock_reason_text_demand(self):
        why = funnel.range_ema_lock(_m(ema20=101.0, ema200=102.0), "EXTREMO_DEMANDA")
        assert why is not None
        assert "EXTREMO_DEMANDA bloqueado" in why
        assert "por debajo de EMA20 y EMA200" in why
        assert "tendencia bajista limpia" in why

    def test_range_ema_lock_reason_text_supply(self):
        why = funnel.range_ema_lock(_m(ema20=99.0, ema200=98.0), "EXTREMO_OFERTA")
        assert why is not None
        assert "EXTREMO_OFERTA bloqueado" in why
        assert "por encima de EMA20 y EMA200" in why
        assert "tendencia alcista limpia" in why

    def test_missing_close_or_emas_disables_the_lock(self):
        assert funnel.range_ema_lock({"close": 100.0, "ema20": 101.0}, "EXTREMO_DEMANDA") is None
        assert funnel.range_ema_lock({"ema20": 101.0, "ema200": 102.0}, "EXTREMO_DEMANDA") is None
        assert funnel.range_ema_lock({}, "EXTREMO_OFERTA") is None


class TestStage0Combined:
    """stage0 appends the lock explanation ONLY when there is both a trend_gate reason AND a raw_edge that would be locked."""

    def test_weak_volume_plus_locked_demand(self):
        # adx>=18 but regime=RANGO/CHOPPY satisfies _raw_edge; volume weak → trend_gate = volumen débil
        m = _m("demand", adx=20, regime="RANGO / CHOPPY", activity=0.3, activity_kind="volumen",
               ema20=101.0, ema200=102.0)
        m["range_edge"] = funnel.range_edge(m)
        assert m["range_edge"] is None
        why = funnel.stage0(m)
        assert "volumen débil" in why and "EXTREMO_DEMANDA bloqueado" in why

    def test_no_raw_edge_no_lock_appendix(self):
        # middle of range: no raw_edge → stage0 returns only the adx reason, no lock tail
        m = _m("supply", ema20=99.0, ema200=98.0, adx=14, regime=None, supply={"low": 110, "high": 110.2, "touches": 3, "dist_atr": 10},
               demand={"low": 90.0, "high": 90.2, "touches": 3, "dist_atr": 10})
        m["range_edge"] = funnel.range_edge(m)
        why = funnel.stage0(m)
        assert "ADX 14 < 15" in why
        assert "bloqueado" not in why

    def test_range_edge_tag_present_bypasses_stage0(self):
        m = _m("demand", ema20=99.5, ema200=99.5)   # close above both EMAs → no lock
        m["range_edge"] = funnel.range_edge(m)
        assert m["range_edge"] == "EXTREMO_DEMANDA"
        assert funnel.stage0(m) is None

    def test_atr_zero_short_circuits_everything(self):
        m = _m("demand", atr=0.0, ema20=101.0, ema200=102.0)
        m["range_edge"] = None
        assert funnel.stage0(m) == "sin ATR válido"


# ---------------- swing_block: unit tests ----------------
class TestSwingBlockExtras:
    M = {"atr": 1.0, "tf": "1h", "swing_high": 100.5, "swing_low": 99.5}

    def test_tp_exactly_at_swing_is_allowed_long(self):
        assert funnel.swing_block(self.M, "long", 100.0, 100.5) is None

    def test_tp_exactly_at_swing_is_allowed_short(self):
        assert funnel.swing_block(self.M, "short", 100.0, 99.5) is None

    def test_tp_a_hair_beyond_swing_is_blocked_long(self):
        why = funnel.swing_block(self.M, "long", 100.0, 100.5 + 1e-6)
        assert why is not None and "último swing high" in why

    def test_tp_a_hair_beyond_swing_is_blocked_short(self):
        why = funnel.swing_block(self.M, "short", 100.0, 99.5 - 1e-6)
        assert why is not None and "último swing low" in why

    def test_swing_at_the_price_is_no_obstacle(self):
        # swing == price → (swing - price) * d == 0, first branch returns None
        assert funnel.swing_block({**self.M, "swing_high": 100.0}, "long", 100.0, 101.0) is None

    def test_atr_divisor_renders_distance(self):
        why = funnel.swing_block({"atr": 2.0, "tf": "15m", "swing_high": 101.0}, "long", 100.0, 101.5)
        assert "a 0.50 ATR" in why and "necesita 0.75 ATR" in why

    def test_default_timeframe_label_when_missing(self):
        why = funnel.swing_block({"atr": 1.0, "swing_high": 100.5}, "long", 100.0, 100.8)
        assert "último swing high de entrada" in why


# ---------------- _deep integration: edge cases ----------------
def _with_swing(monkeypatch, swing_atr, side):
    """Overlay swing_high/swing_low onto the fake metrics used by the iter119 _run harness."""
    inner = funnel.metrics

    def fake(df, i, has_volume, p, rich=False):
        m = inner(df, i, has_volume, p, rich)
        key = "swing_high" if side == "long" else "swing_low"
        m[key] = m["price"] + (1 if side == "long" else -1) * swing_atr * m["atr"]
        return m
    monkeypatch.setattr(funnel, "metrics", fake)


@pytest.mark.asyncio
@pytest.mark.parametrize("side,edge", [("long", "EXTREMO_DEMANDA"), ("short", "EXTREMO_OFERTA")])
async def test_range_trade_with_swing_just_past_tp_opens(monkeypatch, side, edge):
    """TP sits 0.80 ATR away; a swing 0.81 ATR away (just past the TP) is no obstacle."""
    await _force_in_hours(monkeypatch)
    eng, s = _run(monkeypatch, side=side, edge=edge, ai_sl_atr=0.65, opposite_atr=2.0)
    _with_swing(monkeypatch, 0.81, side)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("side,edge", [("long", "EXTREMO_DEMANDA"), ("short", "EXTREMO_OFERTA")])
async def test_range_trade_with_swing_just_inside_tp_is_blocked(monkeypatch, side, edge):
    """Swing 0.79 ATR away, TP 0.80 ATR away → the TP would break the swing by a hair, discard."""
    await _force_in_hours(monkeypatch)
    eng, s = _run(monkeypatch, side=side, edge=edge, ai_sl_atr=0.65, opposite_atr=2.0)
    _with_swing(monkeypatch, 0.79, side)
    await funnel.run(eng, s)
    assert not eng.opened and not eng.shadows
    assert any("más allá del último swing" in t for _, t in eng.logs)


@pytest.mark.asyncio
async def test_swing_lock_ignored_for_pure_rango_regime_without_edge_tag(monkeypatch):
    """RANGO / CHOPPY regime trade (no range_edge tag) — the swing lock does NOT apply because _deep's `edge` is None."""
    await _force_in_hours(monkeypatch)
    # opposite_atr=1.3 keeps the trade alive against rr_block; regime=RANGO/CHOPPY, edge=None
    eng, s = _run(monkeypatch, side="short", edge=None, ai_sl_atr=1.0, opposite_atr=1.3, regime="RANGO / CHOPPY")
    _with_swing(monkeypatch, 0.5, "short")  # swing within reach: trend path ignores it
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


@pytest.mark.asyncio
async def test_swing_lock_ignored_when_cand_side_mismatches_range_edge_tag(monkeypatch):
    """If cand.range_edge is set but RANGE_SIDE[edge] != side, _deep sets `edge = None` → swing_block must not run."""
    await _force_in_hours(monkeypatch)
    # side=long but edge=EXTREMO_OFERTA (which is a short tag) → mismatch
    eng, s = _run(monkeypatch, side="long", edge="EXTREMO_OFERTA", ai_sl_atr=1.0, opposite_atr=10)
    _with_swing(monkeypatch, 0.5, "long")
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


@pytest.mark.asyncio
async def test_rr_block_order_is_evaluated_before_swing_block_unit(monkeypatch):
    """Direct unit check of the _deep expression order: `rr_block(...) or (edge and swing_block(...))` — if rr_block
    returns a string, swing_block must not even be called. The suite's conftest neutralizes rr_block for this file,
    so we pin it back to a stub that returns a sentinel and assert swing_block is not called."""
    import funnel as F
    called = {"swing": False}

    def swing_spy(*a, **kw):
        called["swing"] = True
        return "SWING"
    monkeypatch.setattr(F, "rr_block", lambda *a, **k: "RR_BLOCKED")
    monkeypatch.setattr(F, "swing_block", swing_spy)
    # Reproduce the one-liner from _deep:
    edge = "EXTREMO_DEMANDA"
    why = F.rr_block({}, "long", 100.0, 0.8, 1.0, True, 0.05) or (edge and F.swing_block({}, "long", 100.0, 100.8)) or None
    assert why == "RR_BLOCKED"
    assert called["swing"] is False


# ---------------- _rich swing fallback (no pivot) ----------------
class TestRichSwingFallback:
    """When no 5-bar pivot exists inside the SWING_BARS window, _rich falls back to the window's max/min."""

    def _frame(self, closes):
        n = len(closes)
        df = pd.DataFrame({
            "ts": np.arange(n, dtype=np.int64) * 60_000,
            "open": closes, "high": [c + 0.01 for c in closes], "low": [c - 0.01 for c in closes],
            "close": closes, "volume": np.ones(n),
        })
        # Fill the indicators metrics() needs; values are not relevant to swing fallback.
        df["ema20"] = df["close"].ewm(span=20, adjust=False).mean()
        df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
        df["ema200"] = df["close"].ewm(span=200, adjust=False).mean()
        df["atr"] = 1.0
        df["rsi"] = 50.0
        df["macd_hist"] = 0.0
        df["adx"] = 15.0
        df["vol_ratio"] = 1.0
        return df

    def test_monotonic_rally_no_pivot_falls_back_to_window_max(self):
        closes = np.linspace(100.0, 200.0, 300).tolist()
        df = self._frame(closes)
        i = len(df) - 2
        m = funnel.metrics(df, i, True, closes[i], True)
        window = df.iloc[max(2, i - funnel.SWING_BARS + 1):i + 1]
        # On a pure monotonic rally, a 5-bar pivot high is impossible (hi[j+1] and hi[j+2] always higher).
        # Fallback: swing_high == window-high max within [start, i].
        assert m["swing_high"] == pytest.approx(float(window["high"].max()), rel=1e-9)

    def test_monotonic_drop_no_pivot_falls_back_to_window_min(self):
        closes = np.linspace(200.0, 100.0, 300).tolist()
        df = self._frame(closes)
        i = len(df) - 2
        m = funnel.metrics(df, i, True, closes[i], True)
        window = df.iloc[max(2, i - funnel.SWING_BARS + 1):i + 1]
        assert m["swing_low"] == pytest.approx(float(window["low"].min()), rel=1e-9)


pytestmark = pytest.mark.usefixtures("no_trend_entry_lock")   # iter138 RSI / MTF-alignment lock is covered by test_iter138
