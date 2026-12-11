"""Iter128 — third target path: counter-trend against the structure timeframe WITH a confirmed structural turn of the entry timeframe → exact 1.3:1,
free path up to 100 % of the target before every major barrier, no partial close and breakeven kept on from +0.85 R. Trend 2:1 and range 1:1 stay as they were."""
import pytest
from bson import ObjectId
import funnel
import risk
from tests.test_iter103_bybit_hardening import FakeEngine, _settings, _force_in_hours
from tests.test_iter110_monitor_partial import StubCryptoEngine, _make_pos, _insert


def _m(side="long", **over):
    d = 1 if side == "long" else -1
    m = {"atr": 1.0, "tf": "1h", "price": 100.0, "ema200": 100.0 - d * 5, "bias": "short" if side == "long" else "long",
         "turn": "GIRO_ALCISTA_CONFIRMADO" if side == "long" else "GIRO_BAJISTA_CONFIRMADO", "supply": None, "demand": None,
         "mtf": {"1d": {"trend": "BAJISTA", "ema50": 100.0 + d * 9, "ema200": 100.0 + d * 12, "supply": None, "demand": None},
                 "4h": {"trend": "MIXTA", "ema50": 100.0 + d * 6, "ema200": 100.0 + d * 8}}}
    m.update(over)
    return m


class TestPath:
    def test_constants(self):
        assert (funnel.COUNTER_RR, funnel.COUNTER_BE_R, funnel.TREND_RR, funnel.RANGE_RR) == (1.3, 0.85, 2.0, 1.0)

    @pytest.mark.parametrize("side", ["long", "short"])
    def test_needs_counter_bias_and_a_turn_on_the_same_side(self, side):
        other = "short" if side == "long" else "long"
        assert funnel.counter_turn(_m(side), side) is True
        assert funnel.counter_turn(_m(side, turn=None), side) is False                       # counter-trend without a turn: 2:1
        assert funnel.counter_turn(_m(side, bias=side), side) is False                       # turn in favour of the structure: 2:1
        assert funnel.counter_turn(_m(side, bias=None), side) is False
        assert funnel.counter_turn(_m(side, turn=_m(other)["turn"]), side) is False


class TestBarriers:
    """Long from 100, stop 1.25 away → 1.3:1 target at 101.625."""
    TP = 101.625

    def test_free_path(self):
        assert funnel.counter_block(_m(), "long", 100.0, self.TP) is None

    def test_ema50_of_4h_before_the_target_blocks(self):
        m = _m()
        m["mtf"]["4h"]["ema50"] = 101.2
        why = funnel.counter_block(m, "long", 100.0, self.TP)
        assert "1.3:1 de contratendencia" in why and "EMA50 de 4H (101.2) a 1.20 ATR" in why and "100%" in why

    @pytest.mark.parametrize("where,key,name", [("1d", "ema50", "EMA50 de 1D"), ("4h", "ema200", "EMA200 de 4H")])
    def test_other_higher_timeframe_emas_block(self, where, key, name):
        m = _m()
        m["mtf"][where][key] = 101.0
        assert name in funnel.counter_block(m, "long", 100.0, self.TP)

    def test_ema200_of_the_entry_timeframe_blocks(self):
        assert "EMA200 de 1H (100.9)" in funnel.counter_block(_m(ema200=100.9), "long", 100.0, self.TP)

    def test_structure_zone_blocks_up_to_100pct(self):
        m = _m()
        m["mtf"]["1d"]["supply"] = {"low": 101.6, "high": 102.5, "touches": 2, "dist_atr": 1.6}   # 98 % of the way: passes the 75 % trend rule, not this one
        assert "oferta de 1D" in funnel.counter_block(m, "long", 100.0, self.TP)
        m["mtf"]["1d"]["supply"]["low"] = 101.63
        assert funnel.counter_block(m, "long", 100.0, self.TP) is None

    def test_target_exactly_on_the_barrier_blocks(self):
        m = _m()
        m["mtf"]["4h"]["ema50"] = self.TP
        assert funnel.counter_block(m, "long", 100.0, self.TP)
        m["mtf"]["4h"]["ema50"] = self.TP + 0.001
        assert funnel.counter_block(m, "long", 100.0, self.TP) is None

    def test_barriers_behind_the_price_do_not_count(self):
        m = _m(ema200=99.0)
        m["mtf"]["4h"].update(ema50=99.5, ema200=98.0)
        assert funnel.counter_block(m, "long", 100.0, self.TP) is None

    def test_nearest_barrier_is_reported(self):
        m = _m(ema200=101.5)
        m["mtf"]["4h"]["ema50"] = 100.9
        assert "EMA50 de 4H" in funnel.counter_block(m, "long", 100.0, self.TP)

    def test_short_side_and_15m_names(self):
        m = _m("short", tf="15m", mtf={"4h": {"ema50": 99.0, "ema200": 90.0, "demand": None}, "1h": {"ema50": 95.0, "ema200": 94.0}})
        assert "EMA50 de 4H (99) a 1.00 ATR" in funnel.counter_block(m, "short", 100.0, 98.375)
        m["mtf"]["4h"]["ema50"] = 98.0
        assert funnel.counter_block(m, "short", 100.0, 98.375) is None
        m["mtf"]["4h"]["demand"] = {"low": 98.0, "high": 98.6, "touches": 2, "dist_atr": 1.4}
        assert "demanda de 4H" in funnel.counter_block(m, "short", 100.0, 98.375)

    def test_htf_frame_exposes_its_emas(self):
        import inspect
        assert '"ema50": e50, "ema200": e200' in inspect.getsource(funnel._htf)


class TestExitRules:
    RULES = {**risk.DEFAULT_RULES, "partial_tp_enabled": True, "partial_tp_r": 1.5, "be_start_r": 1.0}

    def _p(self, rr, rules=None):
        return type("P", (), {"rr_target": rr, "rules": rules})()

    def test_counter_trade_rules(self):
        r = risk.rules_for(self.RULES, self._p(1.3))
        assert r["partial_tp_enabled"] is False and r["breakeven_enabled"] is True and r["be_start_r"] == 0.85 and r["trailing_enabled"] is True
        assert risk.rules_for({**self.RULES, "breakeven_enabled": False}, self._p(1.3))["breakeven_enabled"] is True
        assert risk.rules_for({**self.RULES, "be_start_r": 0.5}, self._p(1.3))["be_start_r"] == 0.5

    @pytest.mark.parametrize("rr", [2.0, 1.0, None])
    def test_other_paths_keep_the_bot_rules(self, rr):
        assert risk.rules_for(self.RULES, self._p(rr)) is self.RULES

    def test_position_overrides_win(self):
        assert risk.rules_for(self.RULES, self._p(1.3, {"be_start_r": 2.0}))["be_start_r"] == 2.0

    @pytest.mark.asyncio
    async def test_breakeven_at_085r_and_no_partial(self):
        """Entry 100, stop 98 (R = 2), target 102.6 (1.3:1): breakeven from 101.7 (+0.85 R); no partial close ever."""
        eng = StubCryptoEngine()
        rules = {**self.RULES, "partial_tp_r": 0.5}
        pos = await _insert(eng.db, _make_pos(eng.db, symbol="ARBUSDT", rr_target=1.3, entry=100.0, sl=98.0, tp=102.6))
        await eng._manage_paper_position(pos, 101.6, risk.rules_for(rules, pos))
        doc = eng.db.positions.docs[ObjectId(pos.id)]
        assert doc["breakeven"] is False and doc["sl"] == 98.0 and doc["partial_done"] is False and doc["qty"] == 0.1
        await eng._manage_paper_position(pos, 101.7, risk.rules_for(rules, pos))
        doc = eng.db.positions.docs[ObjectId(pos.id)]
        assert doc["breakeven"] is True and doc["sl"] >= 100.0 and doc["partial_done"] is False and doc["qty"] == 0.1 and not eng.partial_announces

    @pytest.mark.asyncio
    async def test_trend_trade_keeps_breakeven_at_1r_and_its_partial(self):
        eng = StubCryptoEngine()
        pos = await _insert(eng.db, _make_pos(eng.db, symbol="BTCUSDT", rr_target=2.0, entry=100.0, sl=98.0, tp=104.0))
        await eng._manage_paper_position(pos, 101.8, risk.rules_for(self.RULES, pos))
        assert eng.db.positions.docs[ObjectId(pos.id)]["breakeven"] is False
        await eng._manage_paper_position(pos, 103.0, risk.rules_for(self.RULES, pos))
        doc = eng.db.positions.docs[ObjectId(pos.id)]
        assert doc["partial_done"] is True and doc["breakeven"] is True


# ---------- integration: funnel.run → _deep ----------
def _run(monkeypatch, *, side="long", turn=True, bias_against=True, ema50_mid_atr=10.0, ai_sl_atr=1.0, regime=None, edge=None):
    eng = FakeEngine(mtf=True, funnel_rich=True)
    real, d = funnel.metrics, (1 if side == "long" else -1)
    names = {"long": "GIRO_ALCISTA_CONFIRMADO", "short": "GIRO_BAJISTA_CONFIRMADO"}
    box = {}

    def fake(df, i, has_volume, p, rich=False):
        m = real(df, i, has_volume, p, rich)
        box.update(price=m["price"], atr=m["atr"])
        m.update(swing_high=m["price"] + 50 * m["atr"], swing_low=m["price"] - 50 * m["atr"], adx=25, activity=2.0, rsi=50, dist_ema20_atr=0.5,
                 fast_cross="ALCISTA" if side == "long" else "BAJISTA", turn=names[side] if turn else None, regime=regime, supply=None, demand=None,
                 ema200=m["price"] - d * 5 * m["atr"])
        return m
    monkeypatch.setattr(funnel, "metrics", fake)
    monkeypatch.setattr(funnel, "range_edge", lambda m: edge)
    against, favour = ("BAJISTA", "ALCISTA") if side == "long" else ("ALCISTA", "BAJISTA")

    async def mtf(engine, symbol, price):
        a = box["atr"]
        return {"4h": {"tf": "4h", "trend": against if bias_against else favour, "rsi": 50, "adx": 25, "dist_ema50_atr": -3, "demand": None, "supply": None,
                       "ema50": price + d * 20 * a, "ema200": price + d * 30 * a},
                "1h": {"tf": "1h", "trend": "MIXTA", "rsi": 50, "adx": 20, "dist_ema50_atr": -1, "ema50": price + d * ema50_mid_atr * a, "ema200": price + d * 25 * a}}
    monkeypatch.setattr(funnel, "_mtf", mtf)

    async def s1(kind, tf, rows, limit, usage_kind):
        return {"candidates": [{"symbol": "BTCUSDT", "side": side, "reason": "giro"}], "model": "fast", "ms": 1}
    seen = []

    async def s2(kind, symbol, tf, cand, m, *a, **kw):
        seen.append(cand)
        return {"decision": "BUY" if side == "long" else "SELL", "confidence": 80, "rule": None, "reasoning": "ok", "model": "deep", "ms": 1,
                "sl": m["price"] - d * ai_sl_atr * m["atr"], "tp": None}
    monkeypatch.setattr(funnel, "stage1", s1)
    monkeypatch.setattr(funnel, "stage2", s2)
    return eng, _settings(atr_levels_enabled=False), seen


def _levels(eng):
    doc = eng.db.signals.docs[0]
    a = doc["indicators"]["atr"]
    return abs(doc["price"] - doc["sl"]) / a, abs(doc["tp"] - doc["price"]) / a, doc


@pytest.mark.asyncio
@pytest.mark.parametrize("side", ["long", "short"])
async def test_counter_trend_with_turn_opens_at_13_to_1(monkeypatch, side):
    await _force_in_hours(monkeypatch)
    eng, s, seen = _run(monkeypatch, side=side)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1 and seen[0].get("counter_trend") is True
    risk_atr, reward, doc = _levels(eng)
    assert risk_atr == pytest.approx(1.15, abs=1e-3) and reward == pytest.approx(1.3 * 1.15, abs=1e-3)       # 1.0 ATR + 0.15 buffer
    f = doc["context"]["funnel"]
    assert f["rr_target"] == 1.3 and f["counter_turn"] is True and f["counter_trend"] is True and f["range_trade"] is False
    assert any("Objetivo exacto 1.3:1 (contratendencia con giro, sin cierre parcial, breakeven a +0.85 R)" in r for r in doc["reasons"])
    assert any("APROBADA · R:R 1.3:1 (contratendencia con giro)" in t for lv, t in eng.logs if lv == "AI_EVAL")


@pytest.mark.asyncio
async def test_ema50_before_the_target_blocks(monkeypatch):
    """EMA50 of the confirmation timeframe 1.4 ATR away, target 1.625 ATR: discarded; at 1.7 ATR it opens."""
    await _force_in_hours(monkeypatch)
    eng, s, _ = _run(monkeypatch, ema50_mid_atr=1.4)
    await funnel.run(eng, s)
    assert not eng.opened and not eng.shadows
    assert any("PASS por falta de recorrido para 1.3:1 de contratendencia: EMA50 de 1H" in t for lv, t in eng.logs if lv == "RISK")
    eng, s, _ = _run(monkeypatch, ema50_mid_atr=1.7)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1


@pytest.mark.asyncio
async def test_old_two_to_one_would_have_hit_the_barrier(monkeypatch):
    """The reported case: barrier at 1.9 ATR. 2:1 (2.5 ATR) crossed it; 1.3:1 (1.625 ATR) sits before it."""
    await _force_in_hours(monkeypatch)
    eng, s, _ = _run(monkeypatch, ema50_mid_atr=1.9)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1 and _levels(eng)[1] == pytest.approx(1.3 * 1.15, abs=1e-3)   # 1.0 ATR + 0.15 buffer


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{"turn": False}, {"bias_against": False}, {"turn": False, "bias_against": False}])
async def test_other_trend_trades_stay_at_two_to_one(monkeypatch, kw):
    await _force_in_hours(monkeypatch)
    eng, s, _ = _run(monkeypatch, **kw)
    await funnel.run(eng, s)
    assert len(eng.opened) == 1
    risk_atr, reward, doc = _levels(eng)
    assert reward == pytest.approx(2 * risk_atr, abs=1e-3) and doc["context"]["funnel"]["rr_target"] == 2.0 and doc["context"]["funnel"]["counter_turn"] is False
    assert any("R:R 2:1 exacto" in t for lv, t in eng.logs if lv == "AI_EVAL")


@pytest.mark.asyncio
async def test_range_regime_wins_over_the_counter_path(monkeypatch):
    await _force_in_hours(monkeypatch)
    eng, s, _ = _run(monkeypatch, regime="RANGO / CHOPPY")
    s.range_trading_enabled = True
    await funnel.run(eng, s)
    assert _levels(eng)[2]["context"]["funnel"]["rr_target"] == 1.0


@pytest.mark.asyncio
@pytest.mark.parametrize("turn", [True, False])
async def test_strong_model_prompt(monkeypatch, turn):
    seen = {}
    monkeypatch.setattr(funnel, "_chat", lambda system, kind: seen.setdefault("system", system) and None)

    async def ask(chat, prompt, timeout=None):
        seen["prompt"] = prompt
        return '{"decision":"PASS","confidence":10,"sl":null,"tp":null,"rule":0,"reasoning":"x"}'
    monkeypatch.setattr(funnel, "_ask", ask)
    eng = FakeEngine(mtf=True, funnel_rich=True)
    df, has_volume = await eng.funnel_frame("BTCUSDT", "1h", 300)
    i = len(df) - 2
    m = funnel.metrics(df, i, has_volume, 100.0, True)
    m.update(mtf={"1d": {"tf": "1d", "trend": "BAJISTA", "rsi": 40, "adx": 30, "dist_ema50_atr": -2}, "4h": {"tf": "4h", "trend": "MIXTA", "rsi": 50, "adx": 20, "dist_ema50_atr": -1}},
             bias="short", turn="GIRO_ALCISTA_CONFIRMADO" if turn else None, tf="1h")
    cand = {"symbol": "BTCUSDT", "side": "long", "reason": "giro", "counter_trend": True}
    await funnel.stage2("crypto", "BTCUSDT", "1h", cand, m, df, i, has_volume, m["mtf"]["1d"], [], {}, _settings(atr_levels_enabled=False), "crypto")
    assert ("CONTRATENDENCIA CON GIRO CONFIRMADO (GIRO_ALCISTA_CONFIRMADO)" in seen["system"]) is turn
    assert ("ANTES de la EMA 50 de 1D / 4H, de la EMA 200 de 4H / 1h" in seen["system"]) is turn and ("objetivo 1.3:1 antes de la EMA50 de 1D/4H" in seen["prompt"]) is turn
    assert "1.3× en contratendencia con giro de estructura confirmado" in seen["system"] and "2× la distancia del stop final" in seen["system"] and "CONTRATENDENCIA (contra 1D)" in seen["prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("rr", [2.0, 1.0, 1.3, None])
async def test_closed_trade_keeps_its_target_path(rr):
    """Iter130: the history shows the path of each trade (trend / range / counter-trend), so Trade carries rr_target."""
    import inspect
    import engine
    from fx import engine_positions
    from models import Trade
    assert Trade(symbol="BTCUSDT", side="long", strategy="ai_funnel", rr_target=rr, entry_price=1, exit_price=1, qty=1, leverage=1, margin=1, pnl=0, pnl_pct=0, fees=0,
                 reason="TP", opened_at="2026-01-01T00:00:00+00:00").to_mongo().get("rr_target") == rr
    for mod in (engine, engine_positions):
        assert "strategy=p.strategy, rr_target=p.rr_target," in inspect.getsource(mod)


pytestmark = pytest.mark.usefixtures("no_trend_entry_lock")   # iter138 RSI / MTF-alignment lock is covered by test_iter138
