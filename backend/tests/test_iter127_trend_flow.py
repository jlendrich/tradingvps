"""Iter127 — trend path loosened: (1) orderly pullback needs only the structure timeframe in favour; the confirmation timeframe may be neutral or pulling back
unless it trends against the side with ADX > 28. (2) 2:1 free path: entry-timeframe micro-zones checked at 30 % (was 50 %), structure timeframe still at 75 %."""
import pytest
import funnel


def _m(top="ALCISTA", mid="ALCISTA", mid_adx=20, frames=("4h", "1h"), **over):
    return {"atr": 1.0, "price": 100.0, "close": 100.0, "ema20": 100.2, "ema50": 99.4, "swing_high": 101.5, "swing_low": 98.5, "turn": None,
            "mtf": {frames[0]: {"trend": top, "adx": 30}, frames[1]: {"trend": mid, "adx": mid_adx}}, **over}


class TestPullback:
    def test_constants(self):
        assert funnel.PULLBACK_MID_ADX == 28 and funnel.PULLBACK_ZONE_ATR == 0.9 and funnel.SWING_BARS == 20

    @pytest.mark.parametrize("mid,adx", [("ALCISTA", 35), ("MIXTA", 15), ("MIXTA", 40), ("BAJISTA", 20), ("BAJISTA", 28), ("BAJISTA", None)])
    def test_structure_in_favour_and_mid_not_strongly_against_passes(self, mid, adx):
        assert funnel.pullback_block(_m(mid=mid, mid_adx=adx), "long") is None

    def test_mid_strongly_against_blocks(self):
        assert funnel.pullback_block(_m(mid="BAJISTA", mid_adx=28.1), "long") == "1H en tendencia opuesta fuerte (ADX 28.1 > 28)"
        short = _m(top="BAJISTA", mid="ALCISTA", mid_adx=35, close=100.0, ema50=100.6, ema20=99.8)
        assert funnel.pullback_block(short, "short") == "1H en tendencia opuesta fuerte (ADX 35 > 28)"
        assert funnel.pullback_block({**short, "mtf": {"4h": {"trend": "BAJISTA"}, "1h": {"trend": "ALCISTA", "adx": 25}}}, "short") is None

    def test_mixta_structure_allowed(self):
        assert funnel.pullback_block(_m(top="MIXTA"), "long") is None

    @pytest.mark.parametrize("top", ["BAJISTA", None])
    def test_structure_must_be_clearly_in_favour(self, top):
        assert funnel.pullback_block(_m(top=top), "long") == "4H no apoya el lado"

    def test_1h_entry_uses_1d_and_4h(self):
        assert funnel.pullback_block(_m(mid="MIXTA", frames=("1d", "4h")), "long") is None
        assert funnel.pullback_block(_m(top="BAJISTA", frames=("1d", "4h")), "long") == "1D no apoya el lado"
        assert funnel.pullback_block(_m(mid="BAJISTA", mid_adx=30, frames=("1d", "4h")), "long") == "4H en tendencia opuesta fuerte (ADX 30 > 28)"

    def test_other_locks_untouched(self):
        ok = dict(mid="MIXTA")
        assert "EMA200" in funnel.pullback_block(_m(**ok, close=98.6, ema200=99.0), "long")
        assert "no está testeando la EMA20/EMA50" in funnel.pullback_block(_m(**ok, price=101.5, close=101.5), "long")
        assert "rompió el último swing low de 20 velas" in funnel.pullback_block(_m(**ok, swing_low=100.1), "long")
        assert "giro de estructura en contra" in funnel.pullback_block(_m(**ok, turn="GIRO_BAJISTA_CONFIRMADO"), "long")


def _r(supply=None, supply_top=None, tf="15m", top="4h"):
    return {"atr": 1.0, "tf": tf, "supply": supply, "demand": None, "mtf": {top: {"supply": supply_top, "demand": None}}}


def _z(low):
    return {"low": low, "high": low + 0.5, "touches": 2, "dist_atr": 0}


class TestFreePath:
    """Entry 100, stop 1.25 → 2:1 target 2.5 away: entry timeframe needs 0.5 free (20 %), structure timeframe 1.5 (60 %)."""

    def test_constants(self):
        assert (funnel.RR_FREE_ENTRY, funnel.RR_FREE_4H, funnel.TREND_RR) == (0.20, 0.60, 2.0)

    @pytest.mark.parametrize("low,blocked", [(100.49, True), (100.5, False), (101.0, False), (101.24, False)])
    def test_entry_micro_zone_at_20pct(self, low, blocked):
        why = funnel.rr_block(_r(supply=_z(low)), "long", 100.0, 1.25, 2.0, False)
        assert bool(why) is blocked and (not why or ("oferta de 15m" in why and "20%" in why))

    @pytest.mark.parametrize("tf,top", [("15m", "4h"), ("1h", "1d")])
    def test_structure_zone_at_60pct(self, tf, top):
        assert f"oferta de {top}" in funnel.rr_block(_r(supply_top=_z(101.49), tf=tf, top=top), "long", 100.0, 1.25, 2.0, False)
        assert funnel.rr_block(_r(supply_top=_z(101.5), tf=tf, top=top), "long", 100.0, 1.25, 2.0, False) is None

    def test_range_margins_untouched(self):
        assert (funnel.RANGE_ROOM_GAP_ATR, funnel.RANGE_EDGE_GAP_ATR) == (0.2, 0.05)
