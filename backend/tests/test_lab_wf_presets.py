"""Bybit Lab / Lab 4H: per-pair EMA params (ema_settings_for), weekdays_only, ema27_close_candle_on, Walk-Forward 4Y presets, migration and REAL mode on Lab 4H."""
import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
import numpy as np
import pandas as pd
import pytest
import requests

import backtest
import ema27_touch
import lab_presets
import migrations
from fx.market import in_sessions_clock
from models import Settings, SettingsUpdate, ema_settings_for
from risk import trade_rules
from strategies import ema_test_params

API = "http://localhost:8001"
SAT = datetime(2026, 12, 5, 14, 0, tzinfo=timezone.utc)  # Saturday, London + New York open by clock
FRI = datetime(2026, 12, 4, 14, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def h():
    return {"Authorization": "Bearer " + requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]}


def test_weekdays_only_clock():
    assert in_sessions_clock(["london", "newyork"], FRI, weekdays_only=True)
    assert not in_sessions_clock(["london", "newyork"], SAT, weekdays_only=True)
    assert in_sessions_clock(["london", "newyork"], SAT)
    assert not in_sessions_clock(["sydney", "tokyo", "london", "newyork"], SAT, weekdays_only=True)  # even with every session selected


def test_candle_close_rule():
    assert ema27_touch.candle_close_rule_on(Settings())
    assert not ema27_touch.candle_close_rule_on(Settings(ema27_close_candle_on=False))
    assert not ema27_touch.candle_close_rule_on(Settings(ema27_touch_close_on=True))
    assert ema27_touch.candle_close_rule_on(SimpleNamespace())  # other bots without the field keep the rule
    assert trade_rules(Settings())["ema27_close_candle_on"] is True


def test_ema_settings_for_overrides():
    s = Settings(**lab_presets.LAB_1H_PRESET)
    eth, sol = ema_settings_for(s, "ETHUSDT"), ema_settings_for(s, "SOLUSDT")
    assert sol is s  # no override → the same object
    assert eth.ema_sl_atr == 2.0 and eth.ema_trail_on and eth.ema_trail_atr == 1.5 and eth.ema27_touch_close_on and not eth.ema27_close_candle_on
    assert s.ema_sl_atr == 2.0 and not s.ema_trail_on and not s.ema27_touch_close_on  # the general settings are untouched
    assert ema_test_params(eth) == {"ema_test_confirm": {"adx": 30.0, "dist_atr": 0.75, "bars": 10, "sl_atr": 2.0}}
    r = trade_rules(eth)
    assert r["ema_partial_on"] and r["ema_partial_at_atr"] == 1.5 and r["ema_be_on"] and r["ema_be_atr"] == 1.0 and r["ema27_touch_close_atr"] == 0.5
    s4 = Settings(**lab_presets.LAB_4H_PRESET)
    assert ema_test_params(ema_settings_for(s4, "UNIUSDT")) == {"ema_test_adx_min": 26.0, "ema_test_sl_atr": 4.0}
    assert ema27_touch.candle_close_rule_on(ema_settings_for(s4, "ADAUSDT")) and not ema27_touch.candle_close_rule_on(ema_settings_for(s4, "SOLUSDT"))


def test_ema_symbol_params_sanitized():
    s = Settings(ema_symbol_params={"BTCUSDT": {"ema_sl_atr": 2.0, "bot_running": True, "leverage": 50}, "FAKEUSDT": {"ema_sl_atr": 2.0}, "ETHUSDT": {}})
    assert s.ema_symbol_params == {"BTCUSDT": {"ema_sl_atr": 2.0}}
    assert SettingsUpdate().ema_symbol_params is None and SettingsUpdate().weekdays_only is None and SettingsUpdate().ema27_close_candle_on is None


def test_presets_shape():
    p1, p4 = lab_presets.PRESETS["lab"], lab_presets.PRESETS["lab4h"]
    assert set(lab_presets.PRESETS) == {"lab", "lab4h"}
    assert p1["timeframe"] == "1h" and p1["weekdays_only"] is True and len(p1["ema_test_symbols"]) == 10 and set(p1["ema_symbol_params"]) == set(p1["ema_test_symbols"])
    assert p4["timeframe"] == "4h" and p4["weekdays_only"] is False and len(p4["ema_test_symbols"]) == 11 and set(p4["ema_symbol_params"]) == set(p4["ema_test_symbols"])
    for p in (p1, p4):
        assert p["sessions_allowed"] == ["london", "newyork"] and p["risk_per_trade"] == 1.0 and p["leverage"] == 5 and p["daily_loss_limit"] == 5.0
        assert Settings(**p).ema_symbol_params == p["ema_symbol_params"]  # nothing dropped by the validator


class _Col:
    def __init__(self, doc=None, count=0):
        self.doc, self.count, self.updates = doc, count, []

    async def find_one(self, *a, **k):
        return self.doc

    async def count_documents(self, q):
        return self.count

    async def update_one(self, q, u, **k):
        self.updates.append(u)


class _DB(dict):
    def __getattr__(self, k):
        return self.setdefault(k, _Col())

    __getitem__ = __getattr__


def test_migration_applies_presets_only_to_labs():
    db = _DB(lab_account=_Col({"initial_balance": 500.0}), lab_trades=_Col(count=0))
    asyncio.run(migrations._lab_wf_presets(None, db))
    assert "2026-12-05-lab-wf-presets" in migrations.MIGRATIONS
    assert db["lab_settings"].updates == [{"$set": lab_presets.LAB_1H_PRESET}] and db["lab4h_settings"].updates == [{"$set": lab_presets.LAB_4H_PRESET}]
    assert "bot_running" not in lab_presets.LAB_1H_PRESET and "bot_running" not in lab_presets.LAB_4H_PRESET
    assert "cripto2_settings" not in db and "settings" not in db
    assert db["lab_account"].updates == [{"$set": {"initial_balance": 1000.0}, "$inc": {"balance": 500.0, "peak_equity": 500.0, "day_start_equity": 500.0}}]


@pytest.mark.parametrize("acc,trades,cfg", [({"initial_balance": 500.0}, 3, None), ({"initial_balance": 2000.0}, 0, None), ({"initial_balance": 500.0}, 0, {"trading_mode": "live"})])
def test_migration_keeps_used_or_real_account(acc, trades, cfg):
    db = _DB(lab_account=_Col(acc), lab_trades=_Col(count=trades), lab_config=_Col(cfg))
    asyncio.run(migrations._lab_wf_presets(None, db))
    assert db["lab_account"].updates == []


def _df(n=400, weekday_start=True):
    """Hourly candles: a rise then a fall, so there is at least one EMA9/21 cross each way."""
    t0 = int(datetime(2026, 11, 2, tzinfo=timezone.utc).timestamp() * 1000)  # Monday
    x = np.arange(n)
    close = 100 + 10 * np.sin(x / 25)
    df = pd.DataFrame({"ts": t0 + x * 3_600_000, "open": close, "high": close + 0.3, "low": close - 0.3, "close": close, "volume": 1000.0})
    from indicators import build_df
    return build_df(df.values.tolist())


def test_backtest_session_gate_blocks_entries_only():
    df = _df()
    sigs = backtest.simple_cross_signals(df)
    assert sigs
    rules = trade_rules(Settings())
    free = backtest.simulate(df, sigs, 1.0, 5, rules, 1000.0, close_exit_ema=True, ema_exits=True)
    none = backtest.simulate(df, sigs, 1.0, 5, rules, 1000.0, close_exit_ema=True, ema_exits=True, sessions_allowed=[], tf_sec=3600)
    assert free["total_trades"] > 0 and none["total_trades"] == 0
    wk = backtest.simulate(df, sigs, 1.0, 5, rules, 1000.0, close_exit_ema=True, ema_exits=True, weekdays_only=True, tf_sec=3600)
    for t in wk["trades"]:
        opened = datetime.fromisoformat(t["opened_at"]).timestamp() + 3607
        assert datetime.fromtimestamp(opened, tz=timezone.utc).weekday() < 5
    assert wk["total_trades"] <= free["total_trades"]


def test_backtest_close_candle_rule_per_pair():
    df = _df()
    sigs = backtest.simple_cross_signals(df)
    on = backtest.simulate(df, sigs, 1.0, 5, trade_rules(Settings()), 1000.0, close_exit_ema=True, ema_exits=True)
    off = backtest.simulate(df, sigs, 1.0, 5, trade_rules(Settings(ema27_close_candle_on=False)), 1000.0, close_exit_ema=True, ema_exits=True)
    assert all(t["reason"] != backtest.CLOSE_EMA_REASON for t in off["trades"])
    assert any(t["reason"] == backtest.CLOSE_EMA_REASON for t in on["trades"])


def test_scan_and_monitor_use_pair_settings(monkeypatch):
    """LabEngine: the scan passes the pair's settings to the candle exits and to ema_test; the monitor passes the pair's rules."""
    import lab
    s = Settings(**lab_presets.LAB_4H_PRESET, bot_running=True)
    seen = {"exit": {}, "params": {}, "rules": {}}
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.simple_cross, e.running, e.analysis, e.live, e.broker, e.ema27 = False, True, {}, False, None, {s_: 1.0 for s_ in s.ema_test_symbols}
    df = _df(300)

    class _Cur:
        def __init__(self, docs): self.docs = docs
        def to_list(self, n): return asyncio.sleep(0, self.docs)
        def __aiter__(self):
            async def gen():
                for d in self.docs:
                    yield d
            return gen()

    pos = [{"_id": "1", "symbol": "BNBUSDT"}, {"_id": "2", "symbol": "UNIUSDT"}]
    e.db = SimpleNamespace(positions=SimpleNamespace(find=lambda *a, **k: _Cur(pos), distinct=lambda k: asyncio.sleep(0, [p["symbol"] for p in pos])))
    e.market = SimpleNamespace(fetch_klines=lambda *a, **k: asyncio.sleep(0, None), tickers={"BNBUSDT": {"price": 1.0}, "UNIUSDT": {"price": 1.0}})
    monkeypatch.setattr(lab, "build_df", lambda rows: df)
    monkeypatch.setattr(lab, "ema_test", lambda df, i, params=None: None)
    monkeypatch.setattr(lab, "ema_test_params", lambda st: seen["params"].setdefault(st.ema_sl_atr, True) and {})
    monkeypatch.setattr(lab.Position, "from_mongo", classmethod(lambda cls, d: SimpleNamespace(symbol=d["symbol"], live=False)))

    async def exit_on_cross(symbol, df, i, tf, st): seen["exit"][symbol] = ema27_touch.candle_close_rule_on(st)
    async def manage(p, price, rules): seen["rules"][p.symbol] = rules
    async def noop(*a, **k): pass
    async def get_settings(): return s
    e._exit_on_cross, e._manage_paper_position, e.log, e._update_account_metrics, e.get_settings = exit_on_cross, manage, noop, noop, get_settings

    asyncio.run(e.scan_once(s))
    assert seen["exit"]["ADAUSDT"] is True and seen["exit"]["SOLUSDT"] is False and seen["exit"]["BNBUSDT"] is False  # BNB: touch-close replaces it
    assert {1.5, 2.0, 4.0} <= set(seen["params"])
    asyncio.run(e._monitor_once())
    assert seen["rules"]["BNBUSDT"]["ema_trail_on"] and seen["rules"]["BNBUSDT"]["ema_trail_atr"] == 2.0 and seen["rules"]["BNBUSDT"]["ema27_safety_close_on"]
    assert not seen["rules"]["UNIUSDT"]["ema_trail_on"] and not seen["rules"]["UNIUSDT"]["ema_partial_on"]


def test_weekend_block_reason(monkeypatch):
    import engine as eng
    src = open(eng.__file__).read()
    assert "fin de semana (solo lunes a viernes)" in src and "weekdays_only=wk" in src


# API (running backend)
@pytest.mark.parametrize("bot,tf,wk,n", [("lab", "1h", True, 10), ("lab4h", "4h", False, 11)])
def test_preset_apply_api(h, bot, tf, wk, n):
    before = requests.get(f"{API}/api/{bot}/settings", headers=h).json()
    r = requests.post(f"{API}/api/{bot}/preset/apply", headers=h)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["timeframe"] == tf and s["weekdays_only"] is wk and s["sessions_allowed"] == ["london", "newyork"] and len(s["ema_test_symbols"]) == n
    assert s["ema_symbol_params"] == lab_presets.PRESETS[bot]["ema_symbol_params"] and s["bot_running"] == before["bot_running"]
    # a general save without ema_symbol_params keeps the per-pair params; the new toggles round-trip
    r = requests.put(f"{API}/api/{bot}/settings", headers=h, json={"ema27_close_candle_on": True, "weekdays_only": not wk})
    assert r.status_code == 200 and r.json()["ema27_close_candle_on"] is True and r.json()["weekdays_only"] is (not wk) and len(r.json()["ema_symbol_params"]) == n
    requests.post(f"{API}/api/{bot}/preset/apply", headers=h)


def test_preset_not_on_cripto2_and_lab4h_live(h):
    assert requests.post(f"{API}/api/cripto2/preset/apply", headers=h).status_code in (404, 405)
    c2 = requests.get(f"{API}/api/cripto2/settings", headers=h).json()
    assert c2["ema_symbol_params"] == {} and c2["weekdays_only"] is False
    st = requests.get(f"{API}/api/lab4h/dashboard", headers=h).json()["status"]
    assert st["live_capable"] is True and st["paper_only"] is False
    for p in ("config", "mode", "exchange"):
        assert requests.get(f"{API}/api/lab4h/{p}", headers=h).status_code == 200


def test_next_sessions_open_after_weekend():
    from fx.market import next_sessions_open
    t = next_sessions_open(["london", "newyork"], SAT, weekdays_only=True)
    assert t == datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)  # Monday 08:00 London (GMT in December)
    assert next_sessions_open(["sydney", "tokyo", "london", "newyork"], SAT, weekdays_only=True) == datetime(2026, 12, 7, 0, 0, tzinfo=timezone.utc)
    assert next_sessions_open([], SAT, weekdays_only=True) is None


def test_dashboard_weekend_pause(h):
    weekend = datetime.now(timezone.utc).weekday() >= 5
    p = requests.get(f"{API}/api/lab/dashboard", headers=h).json()["status"]["entry_pause"]  # lab 1h preset: weekdays_only
    assert (p is not None and p["reason"] == "weekend" and datetime.fromisoformat(p["reopens_at"]).weekday() == 0) if weekend else p is None
    assert requests.get(f"{API}/api/lab4h/dashboard", headers=h).json()["status"]["entry_pause"] is None  # 7 days
    assert requests.get(f"{API}/api/cripto2/dashboard", headers=h).json()["status"]["entry_pause"] is None


# Precedence: the pair's own profile always wins over the global values
STALE_GLOBALS = dict(ema_sl_atr=4.0, ema_partial_on=True, ema_partial_pct=80.0, ema_trail_on=True, ema_trail_atr=5.0, ema27_touch_close_on=True, ema27_safety_close_on=True,
                     ema27_close_candle_on=False, ema_test_adx_filter=True, ema_test_adx_min=35.0)


def test_pair_candle_rule_not_cancelled_by_global_touch_close():
    s = Settings(**{**lab_presets.LAB_4H_PRESET, **STALE_GLOBALS})
    assert s.ema27_touch_close_on is True and not ema27_touch.candle_close_rule_on(s)  # the global alone would cancel it
    for sym in ("ADAUSDT", "NEARUSDT", "HYPEUSDT", "ONDOUSDT"):
        cfg = ema_settings_for(s, sym)
        assert cfg.ema27_close_candle_on is True and cfg.ema27_touch_close_on is False and ema27_touch.candle_close_rule_on(cfg), sym
        r = trade_rules(cfg)
        assert r["ema27_close_candle_on"] is True and r["ema27_touch_close_on"] is False, sym
    sol = trade_rules(ema_settings_for(s, "SOLUSDT"))
    assert not sol["ema_partial_on"] and not sol["ema_trail_on"] and not sol["ema27_touch_close_on"] and not sol["ema27_safety_close_on"] and sol["ema_be_on"]
    assert ema_test_params(ema_settings_for(s, "SOLUSDT")) == {"ema_test_confirm": {"adx": 25.0, "dist_atr": 0.75, "bars": 10, "sl_atr": 2.0}}
    assert ema_test_params(ema_settings_for(s, "DOGEUSDT")) == {"ema_test_sl_atr": 2.0}  # no ADX filter although the global one is on


def test_engine_candle_exit_uses_pair_touch_flag():
    """LabEngine._exit_on_cross (real code): a long whose candle closed under the EMA27 is closed for a pair with its own candle rule, even with the global touch-close on."""
    import lab
    from strategies import CLOSE_EMA_REASON
    s = Settings(**{**lab_presets.LAB_4H_PRESET, **STALE_GLOBALS})
    df = pd.DataFrame([{"ts": 1_700_000_000_000, "close": 99.0, "ema27": 100.0, "ema9": 102.0, "ema21": 101.0, "ema10": 102.0, "ema20": 101.0}])

    def run(symbol, settings):
        e = lab.LabEngine.__new__(lab.LabEngine)
        e.ema27, closed = {}, []

        class _Cur:
            def __aiter__(self):
                async def gen():
                    yield {"_id": "1", "side": "long", "strategy": "ema_test", "opened_at": "2020-01-01T00:00:00+00:00"}
                return gen()
        e.db = SimpleNamespace(positions=SimpleNamespace(find=lambda *a, **k: _Cur()))

        async def log(*a): pass
        async def close(pid, price, reason): closed.append(reason)
        e.log, e.close_position = log, close
        asyncio.run(e._exit_on_cross(symbol, df, 0, "4h", settings))
        return closed

    assert run("ADAUSDT", ema_settings_for(s, "ADAUSDT")) == [CLOSE_EMA_REASON]
    assert run("ADAUSDT", s) == []  # what the stale globals alone would have done
    assert run("SOLUSDT", ema_settings_for(s, "SOLUSDT")) == []  # pair profile: candle rule off


def test_backtest_pair_rules_ignore_stale_globals():
    s = Settings(**{**lab_presets.LAB_4H_PRESET, **STALE_GLOBALS})
    df = _df()
    sigs = backtest.simple_cross_signals(df)
    ada = backtest.simulate(df, sigs, 1.0, 5, trade_rules(ema_settings_for(s, "ADAUSDT")), 1000.0, close_exit_ema=True, ema_exits=True)
    glob = backtest.simulate(df, sigs, 1.0, 5, trade_rules(s), 1000.0, close_exit_ema=True, ema_exits=True)
    assert any(t["reason"] == backtest.CLOSE_EMA_REASON for t in ada["trades"])
    assert all(t["reason"] != backtest.CLOSE_EMA_REASON for t in glob["trades"])


def test_global_fallback_neutral_and_migration():
    g = lab_presets.GLOBAL_FALLBACK
    assert g == {"ema_test_adx_filter": False, "ema_test_confirm_enabled": False, "ema_sl_atr": 2.0, "ema27_close_candle_on": False, "ema27_touch_close_on": False,
                 "ema27_touch_partial_on": False, "ema27_safety_close_on": False, "ema_partial_on": False, "ema_be_on": False, "ema_trail_on": False, "ema_test_partial_enabled": False}
    for p in lab_presets.PRESETS.values():
        assert all(p[k] == v for k, v in g.items())
    db = _DB()
    asyncio.run(migrations._lab_global_fallback(None, db))
    assert set(db) == {"lab_settings", "lab4h_settings"} and "2026-12-06-lab-global-fallback" in migrations.MIGRATIONS
    for c in db.values():
        assert c.updates == [{"$set": g}]  # no ema_symbol_params, pairs, account or history in the patch


@pytest.mark.parametrize("bot,n", [("lab", 10), ("lab4h", 11)])
def test_api_globals_neutral_and_params_kept(h, bot, n):
    s = requests.get(f"{API}/api/{bot}/settings", headers=h).json()
    assert all(s[k] == v for k, v in lab_presets.GLOBAL_FALLBACK.items()), {k: s[k] for k in lab_presets.GLOBAL_FALLBACK}
    assert len(s["ema_symbol_params"]) == n and s["risk_per_trade"] == 1.0 and s["leverage"] == 5 and s["daily_loss_limit"] == 5.0
    # a general save that carries an (empty) ema_symbol_params key removed by the panel never wipes the per-pair profiles
    r = requests.put(f"{API}/api/{bot}/settings", headers=h, json={"risk_per_trade": 1.0, "ema_sl_atr": 2.0})
    assert r.status_code == 200 and r.json()["ema_symbol_params"] == lab_presets.PRESETS[bot]["ema_symbol_params"]


# Plan only: Bybit Lab / Lab 4H accept and trade only the pairs with their own profile
def test_plan_only_rejects_pairs_outside_plan(h):
    r = requests.put(f"{API}/api/lab/settings", headers=h, json={"ema_test_symbols": ["BTCUSDT", "SOLUSDT"]})  # SOL is not in the 1h plan
    assert r.status_code == 422 and "SOLUSDT" in r.text
    r = requests.put(f"{API}/api/lab/settings", headers=h, json={"ema_test_symbols": ["BTCUSDT", "ETHUSDT"], "symbols": ["BTCUSDT", "SOLUSDT"]})
    assert r.status_code == 200 and r.json()["symbols"] == ["BTCUSDT"] and r.json()["ema_test_symbols"] == ["BTCUSDT", "ETHUSDT"]
    requests.post(f"{API}/api/lab/preset/apply", headers=h)
    m = requests.get(f"{API}/api/lab/meta", headers=h).json()
    assert m["plan_only"] is True and set(m["symbols"]) == set(lab_presets.LAB_1H_SYMBOLS)
    assert set(requests.get(f"{API}/api/lab4h/meta", headers=h).json()["symbols"]) == set(lab_presets.LAB_4H_SYMBOLS)
    r = requests.post(f"{API}/api/lab/backtest", headers=h, json={"symbol": "SOLUSDT", "timeframe": "1h", "strategy": "ema_test", "days": 30, "risk_per_trade": 1.0, "leverage": 5})
    assert r.status_code == 400, r.text
    c2 = requests.get(f"{API}/api/cripto2/meta", headers=h).json()
    assert c2["plan_only"] is False and len(c2["symbols"]) > 11
    r = requests.put(f"{API}/api/cripto2/settings", headers=h, json={"risk_per_trade": requests.get(f"{API}/api/cripto2/settings", headers=h).json()["risk_per_trade"]})
    assert r.status_code == 200  # Cripto Bot 2: no plan restriction


def test_monitor_closes_position_outside_plan():
    import lab
    s = Settings(**lab_presets.LAB_1H_PRESET)
    closed, managed = [], []
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.simple_cross, e.plan_only, e._plan_close_try, e.live, e.broker, e.ema27 = False, True, {}, False, None, {"SOLUSDT": 1.0, "BTCUSDT": 1.0}
    docs = [{"_id": "1", "symbol": "SOLUSDT"}, {"_id": "2", "symbol": "BTCUSDT"}]

    class _Cur:
        def __aiter__(self):
            async def gen():
                for d in docs:
                    yield d
            return gen()
    e.db = SimpleNamespace(positions=SimpleNamespace(find=lambda *a, **k: _Cur(), distinct=lambda k: asyncio.sleep(0, ["SOLUSDT", "BTCUSDT"])))
    e.market = SimpleNamespace(tickers={"SOLUSDT": {"price": 1.0}, "BTCUSDT": {"price": 1.0}})

    async def get_settings(): return s
    async def noop(*a, **k): pass
    async def close(pid, price=None, reason="MANUAL"): closed.append((pid, reason))
    async def manage(p, price, rules): managed.append(p.symbol)
    e.get_settings, e.log, e._update_account_metrics, e.close_position, e._manage_paper_position = get_settings, noop, noop, close, manage
    orig = lab.Position.from_mongo
    lab.Position.from_mongo = classmethod(lambda cls, d: SimpleNamespace(symbol=d["symbol"], live=False, id=d["_id"]))
    try:
        asyncio.run(e._monitor_once())
        asyncio.run(e._monitor_once())  # a failed close is retried only once a minute
    finally:
        lab.Position.from_mongo = orig
    assert closed == [("1", lab.OUT_OF_PLAN_REASON)] and managed == ["BTCUSDT", "BTCUSDT"]
    c2 = lab.LabEngine.__new__(lab.LabEngine)
    assert lab.LabEngine.plan_only is False  # class default: Cripto Bot 2 never closes by plan


def test_monitor_never_closes_everything_with_empty_plan():
    """Settings without ema_symbol_params (old backup restored): no position is closed by the plan rule; the scan opens nothing."""
    import lab
    s = Settings(**{**lab_presets.LAB_1H_PRESET, "ema_symbol_params": {}})
    closed, managed = [], []
    e = lab.LabEngine.__new__(lab.LabEngine)
    e.simple_cross, e.plan_only, e._plan_close_try, e.live, e.broker, e.ema27 = False, True, {}, False, None, {"SOLUSDT": 1.0, "BTCUSDT": 1.0}
    docs = [{"_id": "1", "symbol": "SOLUSDT"}, {"_id": "2", "symbol": "BTCUSDT"}]

    class _Cur:
        def __aiter__(self):
            async def gen():
                for d in docs:
                    yield d
            return gen()
    e.db = SimpleNamespace(positions=SimpleNamespace(find=lambda *a, **k: _Cur(), distinct=lambda k: asyncio.sleep(0, ["SOLUSDT", "BTCUSDT"])))
    e.market = SimpleNamespace(tickers={"SOLUSDT": {"price": 1.0}, "BTCUSDT": {"price": 1.0}})

    async def get_settings(): return s
    async def noop(*a, **k): pass
    async def close(pid, price=None, reason="MANUAL"): closed.append(pid)
    async def manage(p, price, rules): managed.append(p.symbol)
    e.get_settings, e.log, e._update_account_metrics, e.close_position, e._manage_paper_position = get_settings, noop, noop, close, manage
    orig = lab.Position.from_mongo
    lab.Position.from_mongo = classmethod(lambda cls, d: SimpleNamespace(symbol=d["symbol"], live=False, id=d["_id"]))
    try:
        asyncio.run(e._monitor_once())
    finally:
        lab.Position.from_mongo = orig
    assert closed == [] and managed == ["SOLUSDT", "BTCUSDT"]
