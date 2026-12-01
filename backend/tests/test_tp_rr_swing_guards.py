"""ema_pullback TP 2:1 · AI-adjusted levels from R:R 1.3 · hard block on a near opposing swing (< 0.65 ATR) in Bybit / HotForex, never Pepperstone."""
import asyncio
import inspect

import pandas as pd
import pytest

import ai_funnel
import overextension
import price_action
import strategies


def _pullback(monkeypatch, long, params):
    out = {}
    monkeypatch.setattr(strategies, "_structure", lambda df, i, up: up == long)
    monkeypatch.setattr(strategies, "_against_htf", lambda htf, lg: False)
    monkeypatch.setattr(strategies, "_with_htf", lambda htf, lg: False)
    monkeypatch.setattr(strategies, "_signal", lambda side, r, sl, tp, *a, **k: out.update(side=side, sl=sl, tp=tp) or out)
    prev = {"open": 100, "high": 101 if long else 100.5, "low": 99.5 if long else 99, "close": 100, "ema21": 100.0}
    cur = {"open": 100.0, "close": 101.0 if long else 99.0, "high": 101.2, "low": 98.8, "ema21": 100.0, "adx": 30, "rsi": 55 if long else 45, "atr": 2.0, "vol_ratio": 1, "ts": 1}
    df = pd.DataFrame([prev, cur])
    assert strategies.ema_pullback(df, 1, None, params, {"pb_adx": 20, "pb_rsi": (40, 70), "vol_conf": 1.5})
    return out, cur["close"]


@pytest.mark.parametrize("long", [True, False])
@pytest.mark.parametrize("params,sl_k", [(None, 1.5), ({"sl_atr": 1.0, "tp_atr": 6.0}, 1.0), ({"sl_atr": 2.0, "tp_atr": 8.0}, 2.0)])
def test_pullback_tp_is_two_r(monkeypatch, long, params, sl_k):
    sig, c = _pullback(monkeypatch, long, params)
    d = 1 if long else -1
    assert sig["sl"] == pytest.approx(c - d * sl_k * 2.0)
    assert sig["tp"] == pytest.approx(c + d * 2 * sl_k * 2.0)
    assert (sig["tp"] - c) * d / ((c - sig["sl"]) * d) == pytest.approx(2.0)
    if params and params["sl_atr"] == 1.0:
        assert abs(sig["tp"] - c) == pytest.approx(2.0 * 2.0)  # SL 1×ATR → TP 2×ATR (was 6×ATR)


def test_ai_levels_accepted_from_rr_1_3():
    assert ai_funnel.RULE_MIN_RR == 1.3
    sig = {"side": "short", "price": 100.0, "sl": 101.0, "tp": 94.0}
    assert ai_funnel.apply_rule_levels(dict(sig), None, 98.65) is not None   # R:R 1.35 → accepted
    s2 = dict(sig)
    assert ai_funnel.apply_rule_levels(s2, None, 98.69) is not None and s2["tp"] == pytest.approx(98.69)  # ~1.31
    assert ai_funnel.apply_rule_levels(dict(sig), None, 98.8) is None         # R:R 1.2 → discarded
    long = {"side": "long", "price": 100.0, "sl": 99.0, "tp": 106.0}
    assert ai_funnel.apply_rule_levels(dict(long), None, 101.4) is not None
    assert ai_funnel.apply_rule_levels(dict(long), None, 101.2) is None


def test_fx_main_ai_levels_use_1_3():
    import fx.engine_signals as es
    assert "min(settings.min_rr, ai_funnel.RULE_MIN_RR)" in inspect.getsource(es)
    sig = {"side": "long", "price": 100.0, "sl": 99.0, "tp": 106.0}
    ai_funnel.apply_levels(sig, None, 101.3, min(1.5, ai_funnel.RULE_MIN_RR))
    assert sig["tp"] == pytest.approx(101.3)


@pytest.mark.parametrize("side,opp,blocked", [("short", 0.5, True), ("short", 0.64, True), ("short", 0.65, False), ("long", 0.3, True), ("long", 1.2, False)])
def test_swing_block(side, opp, blocked):
    why = overextension.swing_block({"opposing_swing_atr": opp, "opposing_swing": 99.5}, side)
    assert bool(why) is blocked
    if blocked:
        assert why.startswith(overextension.SWING_PREFIX) and ("soporte" if side == "short" else "resistencia") in why


def test_swing_block_no_swing():
    assert overextension.swing_block({"opposing_swing_atr": None}, "long") == ""
    assert overextension.swing_block({}, "short") == ""


def _swing_frame(long: bool):
    """Pivot swing 0.4 ATR away against the trade (ATR 1)."""
    n = 80
    base = [100.0] * n
    rows = []
    for i in range(n):
        c = base[i]
        hi, lo = c + 0.2, c - 0.2
        if i == 60:
            hi, lo = (c + 0.4, lo) if long else (hi, c - 0.4)
        rows.append({"open": c, "high": hi, "low": lo, "close": c})
    return rows


@pytest.mark.parametrize("long", [True, False])
def test_price_action_feeds_swing_block(long):
    pa = price_action.facts(_swing_frame(long), "long" if long else "short", 100.0, 1.0)
    assert pa["opposing_swing_atr"] < overextension.SWING_MIN_ATR
    assert overextension.swing_block(pa, "long" if long else "short")


def test_engines_wire_swing_block_and_pepperstone_excluded():
    import engine
    import fx.engine_signals as es
    src = inspect.getsource(engine)
    assert "overextension.swing_block(context[\"price_action\"], sig[\"side\"])" in src and '"SWING_CERCANO"' in src
    fsrc = inspect.getsource(es)
    assert 'ai_flow = sig.get("exit_mode") != "cross" and not getattr(self.profile, "ema_only", False)' in fsrc
    assert 'sw_block = overextension.swing_block(pa, sig["side"]) if ai_flow else ""' in fsrc


def test_pepperstone_profile_is_ema_only_and_untouched():
    from deps import FX_BOTS
    pep = next(e for e, _s, _n in FX_BOTS if e.profile.key == "pepperstone" or getattr(e.profile, "ema_only", False))
    assert getattr(pep.profile, "ema_only", False) is True
    hfm = [e for e, _s, _n in FX_BOTS if not getattr(e.profile, "ema_only", False)]
    assert hfm  # HotForex keeps the AI flow (swing block applies)
