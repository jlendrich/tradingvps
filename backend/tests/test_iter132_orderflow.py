"""Iter132 — Order Flow AI bot: core maths, paper limit-order engine, AI judge gate, readiness checklist."""
import asyncio, os, time
import numpy as np
import pandas as pd
import pytest
from motor.motor_asyncio import AsyncIOMotorClient
from orderflow import core, judge, registry
from orderflow.engine import OrderFlowBot, DEFAULTS
from orderflow.feed import SymbolState


def test_stacked_imbalances_and_value_area():
    lv = {100: (10, 1), 101: (30, 1), 102: (30, 1), 103: (30, 1), 104: (1, 1)}   # ask at p vs bid at p-1 → 3 stacked buy imbalances
    stb, sts, poc = core.stacked({k: list(v) for k, v in lv.items()})
    assert stb >= 3 and sts == 0 and poc in (101, 102, 103)
    poc, vah, val = core.value_area({1: 1, 2: 5, 3: 10, 4: 5, 5: 1}, 1.0)
    assert poc == 3 and val <= 3 <= vah and (vah - val) <= 2


def test_plan_respects_cost_floor_and_atr_cap():
    p = core.plan(1, 100, 101, 99.9, 0.9, 3, 0.002)
    assert p["sl"] == pytest.approx(99.72) and p["tp"] == pytest.approx(100.84) and p["risk"] == pytest.approx(0.28)
    assert core.plan(1, 100, 101, 99.9, 0.9, 3, 0.004) is None            # 0.3 < 0.4 % of price: the fees would eat the edge
    assert core.plan(1, 100, 101, 99.95, 0.2, 3, 0.006) is None          # risk 0.09 < 0.6 % of price
    p = core.plan(-1, 100, 100.8, 99, 0.5, 3, 0.004)
    assert p["sl"] == pytest.approx(100.9) and p["tp"] == pytest.approx(100 - 3 * 0.9)
    assert core.plan(1, 100, 101, 90, 1.0, 3, 0.004) is None              # wider than 3 ATR


def test_costs_in_r_maker_vs_taker():
    assert core.cost_r(100, 1, "target", True) == pytest.approx(2 * core.MAKER * 100)
    assert core.cost_r(100, 1, "stop", True) == pytest.approx((core.MAKER + core.TAKER + core.SLIP) * 100)
    assert core.cost_r(100, 1, "stop", False) == pytest.approx(2 * (core.TAKER + core.SLIP) * 100)


def _bars(n=300):
    t0 = 1_790_000_000 // 900 * 900
    idx = np.arange(n) * 60 + t0
    px = 100 + np.cumsum(np.sin(np.arange(n) / 9) * 0.05)
    m = pd.DataFrame({"o": px, "h": px + 0.1, "l": px - 0.1, "c": px, "buy": 10.0, "sell": 9.0, "bigb": 0.0, "bigs": 0.0, "qv": 1900.0, "n": 5}, index=idx)
    return m


def test_build_and_signals_shapes():
    b = core.build(_bars(3000), pd.DataFrame(columns=["stb", "sts"]), {})
    assert {"vwap", "cvd", "cvd_d", "atr", "poc", "vah", "val"} <= set(b.columns) and len(b) == 200
    sg = core.signals(b)
    assert set(sg) >= {"vwap_reclaim", "cvd_divergence", "div_at_value"} and all(len(a) == len(b) for a, _ in sg.values())


def test_registry_only_validated_eth_sol():
    assert {c["symbol"] for c in registry.VALIDATED} == {"ETHUSDT", "SOLUSDT"}
    assert all(c["maker"] and c["R"] == 3.0 for c in registry.VALIDATED)


def test_live_state_aggregates_trades():
    st = SymbolState("ETHUSDT")
    t = 1_790_000_000
    st.add(t, 2000, 30, True)       # $60k ≥ big threshold
    st.add(t + 1, 1999, 1, False)
    b = st.m1[t // 60 * 60]
    assert b[4] == 30 and b[5] == 1 and b[6] == 60_000 and st.tape[0]["side"] == "buy" and st.hi == 2000 and st.lo == 1999


def test_judge_side_mismatch_and_failure_are_pass(monkeypatch):
    sig = {"symbol": "SOLUSDT", "side": 1, "setup_name": "x", "entry": 1, "sl": 0.9, "tp": 1.3}

    async def ask(chat, prompt, timeout=None):
        return '{"decision": "SELL", "confidence": 90, "reasoning": "no"}'
    monkeypatch.setattr(judge.ai_advisor, "_ask", ask)
    b = core.build(_bars(3000), pd.DataFrame(columns=["stb", "sts"]), {})
    assert asyncio.run(judge.judge(sig, b, {}, {"R": 3}))["decision"] == "PASS"

    async def boom(chat, prompt, timeout=None):
        raise RuntimeError("down")
    monkeypatch.setattr(judge.ai_advisor, "_ask", boom)
    j = asyncio.run(judge.judge(sig, b, {}, {"R": 3}))
    assert j["decision"] == "PASS" and j.get("error")


def with_bot(fn):
    """Runs `fn(bot)` on a scratch test database (own event loop, dropped afterwards)."""
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        name = f"of_test_{os.getpid()}_{time.time_ns()}"
        bot = OrderFlowBot(client[name])
        await bot.db.of_settings.insert_one(dict(DEFAULTS))
        await bot.db.of_account.insert_one({"_id": "main", "initial": 10_000.0, "balance": 10_000.0, "peak": 10_000.0})
        try:
            return await fn(bot)
        finally:
            await client.drop_database(name)
    return asyncio.run(go())


def test_paper_limit_fill_target_and_fees():
    async def run(bot):
        sig = {"symbol": "SOLUSDT", "side": 1, "entry": 100.0, "sl": 99.0, "tp": 103.0, "risk": 1.0}
        sid = str((await bot.db.of_signals.insert_one(dict(sig))).inserted_id)
        await bot._place(sig, sid, registry.VALIDATED[2], await bot.settings())
        o = await bot.db.of_orders.find_one({"status": "open"})
        assert o["qty"] == pytest.approx(100)    # 1 % of 10k / risk 1
        st = bot.feed.state["SOLUSDT"]
        st.last, st.hi, st.lo = 100.2, 100.5, 100.1
        await bot.manage()
        assert await bot.db.of_orders.count_documents({"status": "open"}) == 1          # price never reached the limit
        st.hi, st.lo = 100.2, 99.95
        await bot.manage()
        assert await bot.db.of_positions.count_documents({"status": "open"}) == 1
        st.hi, st.lo, st.last = 103.2, 101, 103.1
        await bot.manage()
        t = await bot.db.of_trades.find_one()
        fees = 100 * 100 * core.MAKER + 103 * 100 * core.MAKER
        assert t["reason"] == "target" and t["pnl"] == pytest.approx(300 - fees, abs=0.01) and t["r"] == pytest.approx((300 - fees) / 100, abs=1e-3)
        assert (await bot.db.of_account.find_one())["balance"] == pytest.approx(10_000 + 300 - fees, abs=0.01)
        assert await bot.db.of_positions.count_documents({"status": "closed"}) == 1
    with_bot(run)


def test_paper_stop_first_and_order_expiry():
    async def run(bot):
        st = bot.feed.state["ETHUSDT"]
        await bot.db.of_positions.insert_one({"symbol": "ETHUSDT", "side": -1, "entry": 2000.0, "sl": 2020.0, "tp": 1940.0, "risk": 20.0, "qty": 5, "combo_id": "x", "setup": "x",
                                              "hold": 64, "R": 3, "signal_id": "x", "opened_at": "2026-01-01T00:00:00+00:00", "opened_ts": time.time(), "fee_in": 2, "status": "open"})
        st.last, st.hi, st.lo = 1990, 2021, 1930      # both touched in the same check → stop first
        await bot.manage()
        t = await bot.db.of_trades.find_one()
        assert t["reason"] == "stop" and t["r"] < -1
        sid = str((await bot.db.of_signals.insert_one({"x": 1})).inserted_id)
        await bot.db.of_orders.insert_one({"symbol": "ETHUSDT", "side": 1, "limit": 1000.0, "status": "open", "expires": time.time() - 1, "signal_id": sid})
        await bot.manage()
        assert (await bot.db.of_orders.find_one({"signal_id": sid}))["status"] == "expired"
    with_bot(run)


def test_readiness_needs_trades_and_keys(monkeypatch):
    monkeypatch.delenv("BYBIT_OF_API_KEY", raising=False)
    rd = with_bot(lambda bot: bot.readiness())
    assert not rd["ready"] and [c["id"] for c in rd["checks"]] == ["trades", "avg_r", "pf", "dd_r", "days", "keys"]


def test_reset_archives_history_and_sets_new_balance():
    async def run(bot):
        await bot.db.of_trades.insert_one({"r": 1.0, "opened_at": "2026-01-01T00:00:00+00:00", "closed_at": "2026-01-01T01:00:00+00:00"})
        await bot.db.of_signals.insert_one({"symbol": "ETHUSDT"})
        await bot.db.of_orders.insert_one({"symbol": "ETHUSDT", "status": "open"})
        await bot.db.of_positions.insert_one({"symbol": "SOLUSDT", "status": "open"})
        acc = await bot.reset(2500.0)
        assert acc["initial"] == acc["balance"] == acc["peak"] == 2500.0 and acc["reset_at"]
        assert await bot.db.of_orders.count_documents({"status": "open"}) == 0 and await bot.db.of_positions.count_documents({"status": "cancelled"}) == 1
        assert await bot.db.of_trades.count_documents({"archived": True}) == 1 and await bot.db.of_signals.count_documents({"archived": True}) == 1
        assert (await bot.readiness())["metrics"]["trades"] == 0      # history kept in the DB but not counted
    with_bot(run)


def test_reset_api_validates_amount():
    from orderflow.routes import OfResetRequest
    with pytest.raises(ValueError):
        OfResetRequest(initial=50)
    with pytest.raises(ValueError):
        OfResetRequest(initial=2_000_000)
    assert OfResetRequest(initial=5000).initial == 5000
