"""Iter130 — Hotforex V2: session breakouts (Asia / London / New York) + Time Machine gate, no AI, flat by the session end."""
from datetime import date, datetime, timezone
import pytest
import risk
from fx.models import FxSettings
from fx.broker import PROFILES
from fx.v2 import sessions, setups, timemachine as tm
from fx.v2.engine import NO_MGMT, V2_DEFAULTS


def _utc(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%H:%M")


def _day_rows(day, sid="london", base=1.1000, step=0.0, drift=0.0, wiggle=0.0002, start=None, end=None):
    """5m candles across a session: flat range candles, then a constant drift per candle."""
    o, _, f = sessions.bounds(sid, day)
    t, rows, px = (start or o), [], base
    while t < (end or f):
        c = px + drift
        rows.append([t * 1000, px, max(px, c) + wiggle, min(px, c) - wiggle, c, 0])
        px = c
        t += 300
    return rows


class TestSessions:
    def test_dst_aware_bounds(self):
        assert [_utc(x) for x in sessions.bounds("london", date(2026, 7, 1))] == ["07:00", "10:30", "15:00"]
        assert [_utc(x) for x in sessions.bounds("london", date(2026, 12, 1))] == ["08:00", "11:30", "16:00"]
        assert [_utc(x) for x in sessions.bounds("newyork", date(2026, 7, 1))] == ["13:30", "16:30", "20:30"]
        assert [_utc(x) for x in sessions.bounds("newyork", date(2026, 12, 1))] == ["14:30", "17:30", "21:30"]
        assert [_utc(x) for x in sessions.bounds("asia", date(2026, 12, 1))] == ["00:00", "03:00", "06:00"]

    def test_weekend_and_active(self):
        sat = datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc).timestamp()
        assert sessions.active(sat) == []
        tue = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc).timestamp()
        assert [s for s, _ in sessions.active(tue)] == ["london"]
        assert sessions.active(tue, ["asia", "newyork"]) == []

    def test_pairs_by_session_currency(self):
        syms = ["EURUSD", "USDJPY", "AUDUSD", "XAUUSD", "USDCAD", "EURCHF"]
        assert sessions.pairs_for("asia", syms) == ["USDJPY", "AUDUSD", "XAUUSD"]
        assert sessions.pairs_for("london", syms) == ["EURUSD", "XAUUSD", "EURCHF"]
        assert "USDCAD" in sessions.pairs_for("newyork", syms) and "EURCHF" not in sessions.pairs_for("newyork", syms)


class TestRule:
    DAY = date(2026, 12, 1)

    def _bars(self, closes_after_or):
        o, _, _ = sessions.bounds("london", self.DAY)
        rows = [[(o + k * 300) * 1000, 1.1000, 1.1010, 1.0990, 1.1000, 0] for k in range(3)]   # OR 1.0990–1.1010
        for k, c in enumerate(closes_after_or, start=3):
            rows.append([(o + k * 300) * 1000, 1.1000, max(1.1000, c) + 0.0003, min(1.1000, c) - 0.0001, c, 0])
        return setups.Bars(rows)

    def test_close_on_the_level_or_a_wick_is_not_a_trigger(self):
        b = self._bars([1.1010, 1.1005])          # close exactly at the high, then a wick above (high 1.1013) closing inside
        assert setups.rule(b, "orb", "london", self.DAY, 3, 1.5, 0.00012, 5)["state"] == "waiting"

    def test_first_close_beyond_triggers_with_mid_stop_and_r_target(self):
        b = self._bars([1.1005, 1.1014])
        r = setups.rule(b, "orb", "london", self.DAY, 3, 1.5, 0.00012, 5)
        assert r["state"] == "triggered" and r["side"] == "long" and r["index"] == 4
        assert r["plan"]["sl"] == pytest.approx(1.1000) and r["plan"]["tp"] == pytest.approx(1.1014 + 1.5 * 0.0014)

    def test_short_side_and_chase(self):
        r = setups.rule(self._bars([1.0985]), "orb", "london", self.DAY, 3, 1.0, 0.00012, 5)
        assert r["state"] == "triggered" and r["side"] == "short" and r["plan"]["tp"] == pytest.approx(1.0985 - 0.0015)
        late = setups.rule(self._bars([1.0975]), "orb", "london", self.DAY, 3, 1.5, 0.00012, 5)   # 0.0015 past the low > ½ × 0.0020
        assert late["state"] == "blocked" and late["reason"].startswith("entrada tardía")

    def test_trend_filter(self):
        b = self._bars([1.1014])
        assert setups.rule(b, "orb", "london", self.DAY, 3, 1.5, 0.00012, 5, lambda t: (1.10, 1.11))["state"] == "blocked"
        assert setups.rule(b, "orb", "london", self.DAY, 3, 1.5, 0.00012, 5, lambda t: (1.11, 1.10))["state"] == "triggered"

    def test_stop_too_tight_for_the_spread(self):
        p, why = setups.plan("long", 1.1001, 1.1001, 1.0999, 1.5, 0.00012, 5)
        assert p is None and "ajustado" in why

    def test_asia_range_only_in_london(self):
        rows = _day_rows(self.DAY, "asia", end=sessions.bounds("london", self.DAY)[0])
        b = setups.Bars(rows)
        assert setups.levels(b, "asia_range", "london", self.DAY, 3) is not None
        assert setups.levels(b, "asia_range", "newyork", self.DAY, 3) is None


class TestTimeMachine:
    def _pool(self, drift):
        rows = []
        for d in range(1, 26):
            day = date(2026, 11, d)
            if day.weekday() < 5:
                rows += _day_rows(day, drift=drift, wiggle=0.00002)
        return setups.Bars(rows)

    def test_replays_follow_the_pool_and_are_reproducible(self):
        bars = self._pool(0.00005)
        days = tm.session_days(bars, "london", int(datetime(2026, 11, 27, 9, tzinfo=timezone.utc).timestamp()))
        assert len(days) >= 15
        a = tm.simulate(bars, days, "long", 1.1, 1.099, 1.1015, 6, 90, 2000, 0.0)
        b = tm.simulate(bars, days, "long", 1.1, 1.099, 1.1015, 6, 90, 2000, 0.0)
        assert a["p_target"] == 1.0 and a["avg_r"] == pytest.approx(1.5) and a == b
        down = tm.simulate(bars, days, "short", 1.1, 1.101, 1.0985, 6, 90, 2000, 0.0)
        assert down["p_stop"] == 1.0 and down["avg_r"] == pytest.approx(-1.0)

    def test_spread_is_charged_in_r(self):
        bars = self._pool(0.00005)
        days = tm.session_days(bars, "london", int(datetime(2026, 11, 27, 9, tzinfo=timezone.utc).timestamp()))
        r = tm.simulate(bars, days, "long", 1.1, 1.099, 1.1015, 6, 90, 1000, 0.0001)
        assert r["avg_r"] == pytest.approx(1.5 - 0.1)

    @pytest.mark.parametrize("rt,hist,ok,why", [
        (0.55, {"fired": 20, "avg_r": 0.2, "resolved_target": 0.5}, True, None),
        (0.45, {"fired": 20, "avg_r": 0.2, "resolved_target": 0.5}, False, "ventaja"),
        (0.60, {"fired": 20, "avg_r": -0.1, "resolved_target": 0.5}, False, "historial real es perdedor"),
        (0.60, {"fired": 20, "avg_r": 0.1, "resolved_target": 0.35}, False, "historial real el objetivo"),
        (0.60, {"fired": 3, "avg_r": -0.5, "resolved_target": 0.0}, True, None),    # too few real fires: history does not veto
    ])
    def test_strict_verdict(self, rt, hist, ok, why):
        mc = {"resolved_target": rt, "resolved": 5000, "avg_r": 0.1}
        v = tm.verdict(mc, hist, 1.5, 10, 50)
        assert v["pass"] is ok and v["required"] == pytest.approx(0.5)
        assert (why is None and v["reason"] is None) or why in v["reason"]

    def test_negative_mean_r_and_small_pool_block(self):
        h = {"fired": 0, "avg_r": None, "resolved_target": None}
        assert "R medio" in tm.verdict({"resolved_target": 0.6, "resolved": 5000, "avg_r": -0.01}, h, 1.5, 10, 50)["reason"]
        assert "sesiones completas" in tm.verdict({"resolved_target": 0.9, "resolved": 5000, "avg_r": 1}, h, 1.5, 10, 10)["reason"]


class TestBot:
    def test_profile_and_defaults(self):
        p = PROFILES["hfm2"]
        assert (p.prefix, p.api_prefix, p.panel, p.bot_name, p.bridge_account, p.rules_only) == ("fx2_", "/api/fx2", "fx2", "Hotforex V2", "hfm_v3", False)
        s = FxSettings(**V2_DEFAULTS)
        assert s.timeframe == "5m" and s.v2_target_r == 1.5 and s.v2_edge_min == 10 and s.v2_sessions == ["asia", "london", "newyork"]

    def test_settings_validation(self):
        with pytest.raises(ValueError):
            FxSettings(v2_sessions=["mars"])
        with pytest.raises(ValueError):
            FxSettings(v2_sessions=["asia", "mars"])   # unknown ids are rejected, not silently dropped
        with pytest.raises(ValueError):
            FxSettings(v2_or_minutes=7)

    def test_positions_are_pure_brackets(self):
        class P:
            rules, rr_target = NO_MGMT, 1.5
        r = risk.rules_for(risk.trade_rules({"partial_tp_enabled": True}), P())
        assert not (r["trailing_enabled"] or r["breakeven_enabled"] or r["partial_tp_enabled"])
