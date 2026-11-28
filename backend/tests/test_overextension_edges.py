"""Extra edge cases for the over-extension filter (iteration 108 QA): boundaries, cross-exit bypass, follow-ups, Labs e2e, short data."""
import os
import sys
import asyncio
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import overextension  # noqa: E402
from test_overextension import frame, SIG, _fx_engine, _bybit_engine  # noqa: E402
from test_overextension import no_ai as no_ai  # noqa: E402,F401,F811


# ---------- boundaries (strict > for EMA / run) ----------
def test_ema_exactly_1_8_not_blocked_both_sides():
    assert overextension.check(frame(last_close=100.2, ema=98.4), "long") == ""   # 1.80 ATR
    assert overextension.check(frame(last_close=99.8, ema=101.6), "short") == ""  # 1.80 ATR


def test_run_exactly_1_5_not_blocked():
    assert overextension.check(frame(last3=[(99.5, 100.0), (100.0, 100.5), (100.5, 101.0)], wide=True), "long") == ""
    assert overextension.check(frame(last3=[(100.5, 100.0), (100.0, 99.5), (99.5, 99.0)], wide=True, side_mirror=True), "short") == ""


def test_short_three_red_small_ok():
    assert overextension.check(frame(last3=[(100.4, 100.1), (100.1, 99.8), (99.8, 99.5)], wide=True, side_mirror=True), "short") == ""


def test_doji_in_run_breaks_it():
    # close == open is not bullish -> not "3 alcistas seguidas"
    assert overextension.check(frame(last3=[(99.0, 100.0), (100.0, 100.0), (100.0, 101.0)], wide=True), "long") == ""


def test_short_df_or_missing_cols_returns_empty():
    df = frame(last_close=100.8)
    assert overextension.check(df.iloc[:21], "long") == ""
    assert overextension.check(df.drop(columns=["ema20"]), "long") == ""


def test_metrics_window_is_20_closed_candles():
    df = frame(last_close=100.8)
    df.loc[len(df) - 22, "high"] = 200.0  # 21st closed candle back: outside window
    assert overextension.metrics(df)["pos_rango_20"] == pytest.approx(0.9)
    df.loc[len(df) - 21, "high"] = 200.0  # 20th closed candle back: inside window
    assert overextension.metrics(df)["pos_rango_20"] < 0.1


def test_combined_reason_format():
    r = overextension.check(frame(last_close=100.8, ema=98.0), "long")
    assert r == "Descartada por sobreextensión: precio en 90% del rango de 20 velas (máx. 82% para LONG) / a 2.80 ATR por encima de la EMA20 (máx. 1.8)"


# ---------- wiring ----------
def _patch_bybit(monkeypatch):
    import engine as eng_mod
    import ai_advisor

    async def nobal():
        return None

    async def shadow(*a, **k):
        return None
    monkeypatch.setattr(ai_advisor, "balance_block", nobal)
    monkeypatch.setattr(eng_mod, "open_shadow", shadow)
    monkeypatch.setattr(eng_mod.price_action, "late_entry", lambda *a, **k: None)


def test_bybit_cross_exit_signal_bypasses_filter(no_ai, monkeypatch):
    from models import Settings
    _patch_bybit(monkeypatch)
    e = _bybit_engine()
    df = frame(last_close=100.8)
    e.market.tickers["SOLUSDT"]["price"] = 100.8
    asyncio.run(e._handle_signal("SOLUSDT", {**SIG("long", 100.8), "exit_mode": "cross"}, Settings(), df, 0, "4h"))
    assert all(d.get("ai_decision") != "SOBREEXTENSION" for d in e.db.signals.docs)


def test_bybit_followup_blocked_only_logged(no_ai, monkeypatch):
    from models import Settings
    _patch_bybit(monkeypatch)
    e = _bybit_engine()
    df = frame(last_close=100.8)
    e.market.tickers["SOLUSDT"]["price"] = 100.8
    asyncio.run(e._handle_signal("SOLUSDT", SIG("long", 100.8), Settings(), df, 0, "4h", followup=(1, 3), live={"label": "x"}))
    assert e.db.signals.docs == [] and no_ai == [] and e.opened == []
    assert any(a[0] == "FILTER" and "sobreextensión" in a[1] for a in e.logs)


def test_labs_engine_not_blocked_e2e(no_ai, monkeypatch):
    from models import Settings
    _patch_bybit(monkeypatch)
    e = _bybit_engine(lab=True)
    df = frame(last_close=100.8)
    e.market.tickers["SOLUSDT"]["price"] = 100.8
    try:
        asyncio.run(e._handle_signal("SOLUSDT", SIG("long", 100.8), Settings(), df, 0, "4h"))
    except Exception:
        pass  # lab-specific downstream deps not faked; only care the filter did not fire
    assert all(d.get("ai_decision") != "SOBREEXTENSION" for d in e.db.signals.docs)
    assert not any("sobreextensión" in str(a) for a in e.logs)


def test_hotforex_cross_exit_bypasses_filter(no_ai):
    from fx.models import FxSettings
    e = _fx_engine()
    df = frame(last_close=100.8)
    try:
        asyncio.run(e._handle_signal("EURUSD", {**SIG("long", 100.8), "exit_mode": "cross"}, FxSettings(ai_enabled=True, price_action_block=False), df, 0, "4h"))
    except Exception:
        pass
    assert all(d.get("ai_decision") != "SOBREEXTENSION" for d in e.db.signals.docs)


def test_hotforex_note_and_shadow_kind(no_ai, monkeypatch):
    from fx.models import FxSettings
    from fx import engine_signals as es
    kinds = []

    async def shadow(*a, **k):
        kinds.append(a[5])
    monkeypatch.setattr(es, "open_shadow", shadow)
    e = _fx_engine()
    df = frame(last_close=99.2)
    asyncio.run(e._handle_signal("EURUSD", SIG("short", 99.2), FxSettings(ai_enabled=True, price_action_block=False), df, 0, "4h"))
    assert kinds == ["SOBREEXTENSION"]
    assert "10% del rango de 20 velas" in e.db.signals.docs[0]["note"]
