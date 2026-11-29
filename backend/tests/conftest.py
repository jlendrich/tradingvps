import pytest

# Suites written before the EMA-cross candle-colour entry rule build doji / flat candles: they keep testing their own concern
# (cross detection, exits, sizing) with the colour rule neutralised. The rule itself is covered by test_ema27_touch_lab.py.
LEGACY_FLAT_CANDLES = {"test_iter80_ema_test", "test_iter86_ema_confirm", "test_iter82_safety_sl_pips", "test_iter83_fx_ema_test", "test_iter101_pepper_ema_only",
                       "test_iter122_close_beyond_ema21", "test_iter85_extra", "test_iter89_rules_gate_lab"}


@pytest.fixture(autouse=True)
def _legacy_colour_rule(request, monkeypatch):
    if request.module.__name__.rsplit(".", 1)[-1] in LEGACY_FLAT_CANDLES:
        import strategies
        monkeypatch.setattr(strategies, "candle_colour_ok", lambda a, long: True)
