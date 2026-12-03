"""Iter133 — Order Flow AI bot: in-process /api/of/* API + engine gate (_signal → blocked / AI judge / limit order) + paper fills.
Needs MONGO_URL / DB_NAME (scratch) / JWT_SECRET / INITIAL_PASSWORD env; uses live Bybit ws, Deribit, CFTC."""
import os
import time
import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.skipif(not os.environ.get("MONGO_URL") or not os.environ.get("INITIAL_PASSWORD"), reason="in-process env not set")
PWD = os.environ.get("INITIAL_PASSWORD")


@pytest.fixture(scope="module")
def client(app_client):
    import server
    c = app_client
    if True:
        # wait for websocket + bootstrap (2 days of archives)
        t0 = time.time()
        while time.time() - t0 < 180:
            st = c.get("/api/of/state").json()
            if st["feed"]["connected"] and len(st["feed"]["bootstrap"]) == 2 and all(v["last"] for v in st["feed"]["symbols"].values()):
                break
            time.sleep(5)
        time.sleep(35)   # at least one heatmap sample
        c.bot = server.of_bot
        yield c


# ---- auth + state
class TestState:
    def test_requires_auth(self, client):
        tok = client.headers.pop("Authorization")
        try:
            for p in ("/api/of/state", "/api/of/overview", "/api/of/signals", "/api/of/context/ETHUSDT"):
                assert client.get(p).status_code in (401, 403), p
            assert client.put("/api/of/settings", json={"running": True}).status_code in (401, 403)
        finally:
            client.headers["Authorization"] = tok

    def test_state_defaults(self, client):
        d = client.get("/api/of/state").json()
        s = d["settings"]
        assert s["running"] is False and s["mode"] == "paper" and s["risk_pct"] == 1 and s["min_confidence"] == 55
        assert s["max_positions"] == 2 and s["order_ttl_bars"] == 2
        assert d["account"]["initial"] == 10000 and d["account"]["equity"] == 10000
        ids = [c["id"] for c in d["registry"]["combos"]]
        assert sorted(ids) == sorted(["ETH_vwap_reclaim", "SOL_vwap_reclaim", "SOL_div_at_value", "SOL_cvd_divergence"])
        assert all(c["enabled"] and c["all"]["n"] > 0 for c in d["registry"]["combos"])
        assert d["positions"] == [] and d["orders"] == []
        rd = d["readiness"]
        assert [c["id"] for c in rd["checks"]] == ["trades", "avg_r", "pf", "dd_r", "days", "keys"] and rd["ready"] is False

    def test_feed(self, client):
        f = client.get("/api/of/state").json()["feed"]
        print("FEED", {k: v for k, v in f.items() if k != "symbols"}, f["symbols"])
        assert f["source"] == "Bybit" and f["connected"] is True
        assert set(f["symbols"]) == {"ETHUSDT", "SOLUSDT"}
        for v in f["symbols"].values():
            assert v["last"] > 0 and 0 <= v["exact_8h"] <= 1 and v["minutes"] > 0
        assert all(b["ok"] for b in f["bootstrap"].values()), f["bootstrap"]

    def test_overview(self, client):
        o = client.get("/api/of/overview").json()
        assert o == {"running": False, "equity": 10000, "mode": "paper", "total_return_pct": 0.0, "open_positions": 0}


# ---- settings validation
class TestSettings:
    @pytest.mark.parametrize("body", [{"risk_pct": 0.05}, {"risk_pct": 3.1}, {"min_confidence": -1}, {"min_confidence": 101},
                                      {"max_positions": 0}, {"max_positions": 5}, {"order_ttl_bars": 0}, {"order_ttl_bars": 9}])
    def test_out_of_range_422(self, client, body):
        assert client.put("/api/of/settings", json=body).status_code == 422

    def test_update_and_running_persist(self, client):
        r = client.put("/api/of/settings", json={"risk_pct": 0.1, "min_confidence": 100, "max_positions": 4, "order_ttl_bars": 8})
        assert r.status_code == 200 and r.json()["risk_pct"] == 0.1 and r.json()["order_ttl_bars"] == 8
        assert client.put("/api/of/settings", json={"running": True}).json()["running"] is True
        s = client.get("/api/of/state").json()["settings"]
        assert s["running"] is True and s["max_positions"] == 4 and s["min_confidence"] == 100
        assert client.get("/api/of/overview").json()["running"] is True
        r = client.put("/api/of/settings", json={"running": False, "risk_pct": 1.0, "min_confidence": 55, "max_positions": 2, "order_ttl_bars": 2})
        assert r.json()["running"] is False
        logs = [x["msg"] for x in client.get("/api/of/logs").json()]
        assert any("Bot iniciado" in m for m in logs) and any("Bot detenido" in m for m in logs)


# ---- context
class TestContext:
    @pytest.mark.parametrize("sym", ["ETHUSDT", "SOLUSDT", "solusdt"])
    def test_context(self, client, sym):
        r = client.get(f"/api/of/context/{sym}")
        assert r.status_code == 200, r.text
        c = r.json()
        g, cot, cal = c["gamma"], c["cot"], c["calendar"]
        print(sym, "GAMMA", {k: g.get(k) for k in ("spot", "net_gex", "flip", "call_wall", "put_wall", "error")}, "strikes", len(g.get("strikes", [])))
        print(sym, "COT", cot.get("latest"), cot.get("change"), cot.get("error"))
        print(sym, "CAL", cal, "BOOK", {k: c["book"].get(k) for k in ("mid", "balance_1pct", "error")}, "HEAT", len(c["heatmap"]), "TAPE", len(c["tape"]),
              "BARS", len(c["bars"]), "PROFILE", c["profile"])
        assert "error" not in g and g["spot"] > 0 and isinstance(g["net_gex"], (int, float)) and g["call_wall"] and g["put_wall"] and len(g["strikes"]) > 0
        assert "error" not in cot and {"dealers", "asset_managers", "leveraged"} <= set(cot["latest"]) and set(cot["change"]) == {"dealers", "asset_managers", "leveraged"}
        assert "blocked" in cal and all(e["country"] in ("USD", "All") for e in cal["upcoming"])
        assert "error" not in c["book"] and c["book"]["bid_walls"] and c["book"]["ask_walls"]
        assert len(c["heatmap"]) >= 1 and c["heatmap"][-1]["cells"]
        assert len(c["bars"]) > 10 and {"t", "o", "h", "l", "c", "delta", "cvd", "vwap", "stb", "sts"} <= set(c["bars"][-1])
        assert all(b["t"] % 900 == 0 for b in c["bars"])
        assert c["profile"] and c["profile"]["val"] <= c["profile"]["poc"] <= c["profile"]["vah"]

    def test_heatmap_every_30s(self, client):
        h = client.get("/api/of/context/ETHUSDT").json()["heatmap"]
        if len(h) >= 2:
            assert 25 <= h[-1]["t"] - h[-2]["t"] <= 40

    @pytest.mark.parametrize("sym", ["BTCUSDT", "XXX"])
    def test_unknown_404(self, client, sym):
        assert client.get(f"/api/of/context/{sym}").status_code == 404


# ---- lists + 404s
class TestLists:
    @pytest.mark.parametrize("p", ["/api/of/signals", "/api/of/trades", "/api/of/logs", "/api/of/signals?limit=1000", "/api/of/trades?limit=1000"])
    def test_lists(self, client, p):
        r = client.get(p)
        assert r.status_code == 200 and isinstance(r.json(), list)

    @pytest.mark.parametrize("sid", ["nope", "0" * 24, "abc"])
    def test_bad_signal_404(self, client, sid):
        assert client.get(f"/api/of/signals/{sid}").status_code == 404

    @pytest.mark.parametrize("pid", ["nope", "0" * 24])
    def test_bad_close_404(self, client, pid):
        assert client.post(f"/api/of/positions/{pid}/close").status_code == 404


# ---- engine gate: _signal → blocked / judge / limit order
def _frame(client, sym, side):
    import numpy as np
    from orderflow import core
    st = client.bot.feed.state[sym]
    bar = int(time.time() // core.TF * core.TF - core.TF)
    b = st.frame(bar + core.TF).copy()
    atr = float(b.atr.iloc[-1])
    c = float(b.c.iloc[-1])
    b.iloc[-1, b.columns.get_loc("l" if side == 1 else "h")] = c - 0.6 * atr if side == 1 else c + 0.6 * atr   # stop 0.8 ATR away
    assert np.isfinite(atr)
    return st, b, bar


def _combo(cid):
    from orderflow import registry
    return {**next(c for c in registry.VALIDATED if c["id"] == cid), "min_risk": 0.0, "all": registry.STUDY[cid], "enabled": True}


def _sig(client, combo, side, settings, judge_fn=None, warm=0.0, cal=None):
    import types
    eng = types.SimpleNamespace()
    g = client.bot._signal.__func__.__globals__   # the bot's own module globals: another suite may have reloaded orderflow.engine
    judge, context = g["judge"], g["context"]
    st, b, bar = _frame(client, combo["symbol"], side)
    old = g["WARM_SHARE"], judge.judge, context.calendar
    g["WARM_SHARE"] = warm
    if judge_fn:
        judge.judge = judge_fn
    real_cal = old[2]
    context.calendar = cal or (lambda s: {**real_cal(s), "blocked": None})   # a real red USD event in the window must not flip the gate tests
    if not getattr(client, "_keep_open", False):   # scratch DB: an order / position left by an earlier suite must not turn the gate into «ya hay una posición»
        async def _flat():
            await client.bot.db.of_orders.update_many({"symbol": combo["symbol"], "status": "open"}, {"$set": {"status": "cancelled"}})
            await client.bot.db.of_positions.update_many({"symbol": combo["symbol"], "status": "open"}, {"$set": {"status": "closed"}})
        client.portal.call(_flat)
    try:
        client.portal.call(client.bot._signal, combo, side, b, st, settings, bar)
    finally:
        g["WARM_SHARE"], judge.judge, context.calendar = old
    return client.get("/api/of/signals?limit=1").json()[0]


def _approve(dec, conf):
    async def j(sig, b, ctx, combo):
        return {"decision": dec, "confidence": conf, "reasoning": "test", "risks": [], "model": "fake"}
    return j


S = {"risk_pct": 1.0, "min_confidence": 55, "max_positions": 2, "leverage_cap": 5.0, "order_ttl_bars": 2}


class TestEngineGate:
    def test_warmup_block(self, client):
        sig = _sig(client, _combo("ETH_vwap_reclaim"), 1, S, judge_fn=_approve("BUY", 90), warm=1.01)
        assert sig["decision"] == "BLOQUEADA" and "calentando" in sig["note"] and "ai" not in sig and sig["executed"] is False

    def test_real_judge_fails_closed_or_answers(self, client):
        sig = _sig(client, _combo("ETH_vwap_reclaim"), -1, S)
        print("REAL JUDGE", sig["decision"], sig.get("note"), sig.get("ai"))
        assert sig["decision"] in ("PASS", "APROBADA") and sig["ai"]["decision"] in ("SELL", "PASS")
        if not os.environ.get("EMERGENT_LLM_KEY"):
            assert sig["decision"] == "PASS" and sig["ai"].get("error")
        assert {"gamma", "cot", "calendar", "book"} <= set(sig["context"])
        full = client.get(f"/api/of/signals/{sig['id']}").json()
        assert full["id"] == sig["id"] and "strikes" in full["context"]["gamma"]

    def test_low_confidence_pass(self, client):
        sig = _sig(client, _combo("ETH_vwap_reclaim"), 1, S, judge_fn=_approve("BUY", 54))
        assert sig["decision"] == "PASS" and "54" in sig["note"] and sig["executed"] is False, sig.get("note")

    def test_side_mismatch_pass(self, client):
        sig = _sig(client, _combo("ETH_vwap_reclaim"), 1, S, judge_fn=_approve("PASS", 90))
        assert sig["decision"] == "PASS"
        assert client.get("/api/of/state").json()["orders"] == []

    def test_red_event_block(self, client):
        cal = lambda s: {"blocked": "TEST CPI", "upcoming": [], "before_min": 15, "after_min": 15}  # noqa: E731
        sig = _sig(client, _combo("SOL_vwap_reclaim"), 1, S, judge_fn=_approve("BUY", 90), cal=cal)
        assert sig["decision"] == "BLOQUEADA" and "TEST CPI" in sig["note"]

    def test_approved_places_limit_then_busy_and_max(self, client):
        sig = _sig(client, _combo("ETH_vwap_reclaim"), 1, S, judge_fn=_approve("BUY", 55))
        assert sig["decision"] == "APROBADA" and sig["executed"] is True
        o = client.get("/api/of/state").json()["orders"]
        assert len(o) == 1 and o[0]["status"] == "open" and o[0]["limit"] <= sig["entry"] and o[0]["signal_id"] == sig["id"]   # post-only: a buy limit above the market is re-quoted at the touch
        risk = abs(o[0]["limit"] - o[0]["sl"])
        qty = min(10000 * 0.01 / risk, 10000 * 5 / o[0]["limit"])
        assert o[0]["risk"] == pytest.approx(risk)
        assert o[0]["qty"] == pytest.approx(qty) and o[0]["expires"] - time.time() == pytest.approx(2 * 900, abs=30)
        client._keep_open = True   # this call must see the order just placed
        try:
            busy = _sig(client, _combo("ETH_vwap_reclaim"), -1, S, judge_fn=_approve("SELL", 90))
        finally:
            client._keep_open = False
        assert busy["decision"] == "BLOQUEADA" and "ya hay" in busy["note"]
        mx = _sig(client, _combo("SOL_cvd_divergence"), 1, {**S, "max_positions": 1}, judge_fn=_approve("BUY", 90))
        assert mx["decision"] == "BLOQUEADA" and "máximo" in mx["note"]

    def test_fill_time_exit_and_manual_close(self, client):
        from orderflow import core
        bot = client.bot
        st = bot.feed.state["ETHUSDT"]
        o = client.get("/api/of/state").json()["orders"][0]

        async def fill_then_time():
            # force a touch of the limit
            st.lo = o["limit"] - 0.01
            st.hi = max(st.hi or o["limit"], o["limit"])
            await bot.manage()
            p = await bot.db.of_positions.find_one({"symbol": "ETHUSDT", "status": "open"})
            assert p and p["entry"] == o["limit"] and p["fee_in"] == pytest.approx(o["limit"] * o["qty"] * core.MAKER)
            assert (await bot.db.of_orders.find_one({"signal_id": o["signal_id"]}))["status"] == "filled"
            # push it past its hold time while price stays between stop and target
            await bot.db.of_positions.update_one({"_id": p["_id"]}, {"$set": {"opened_ts": time.time() - p["hold"] * 900 - 1}})
            mid = (p["sl"] + p["tp"]) / 2
            st.last = st.hi = st.lo = mid
            st.last = mid
            await bot.manage()
            st.last = st.hi = st.lo = None
            return p, mid
        p, _ = client.portal.call(fill_then_time)
        t = client.get("/api/of/trades").json()[0]
        assert t["reason"] == "time" and t["status"] if "status" in t else True
        exp_fee_out = t["exit"] * p["qty"] * (core.TAKER + core.SLIP)
        gross = (t["exit"] - p["entry"]) * p["qty"]
        assert t["pnl"] == pytest.approx(gross - p["fee_in"] - exp_fee_out, abs=0.02)
        acc = client.get("/api/of/state").json()["account"]
        assert acc["balance"] == pytest.approx(10000 + t["pnl"], abs=0.02)
        assert client.portal.call(bot.db.of_positions.count_documents, {"status": "closed"}) == 1
        rd = client.get("/api/of/state").json()["readiness"]
        assert rd["metrics"]["trades"] == 1 and rd["ready"] is False

    def test_sell_fill_and_manual_close_api(self, client):
        from orderflow import core
        bot = client.bot
        sig = _sig(client, _combo("SOL_div_at_value"), -1, S, judge_fn=_approve("SELL", 70))
        assert sig["decision"] == "APROBADA" and sig["sl"] > sig["entry"] > sig["tp"]
        st = bot.feed.state["SOLUSDT"]
        lim = client.get("/api/of/state").json()["orders"][0]["limit"]   # post-only re-quote may have moved it to the touch

        async def touch(hi):
            st.hi, st.lo, st.last = hi, lim - 0.001, lim
            await bot.manage()
        client.portal.call(touch, lim - 0.0005)          # below a sell limit → no fill
        assert len(client.get("/api/of/state").json()["orders"]) == 1
        client.portal.call(touch, lim)                   # touches → filled
        d = client.get("/api/of/state").json()
        assert d["orders"] == [] and len(d["positions"]) == 1 and d["positions"][0]["side"] == -1
        pid = d["positions"][0]["id"]
        assert client.post(f"/api/of/positions/{pid}/close").status_code == 200
        t = client.get("/api/of/trades").json()[0]
        assert t["reason"] == "manual" and t["combo_id"] == "SOL_div_at_value"
        assert t["fees"] == pytest.approx(d["positions"][0]["fee_in"] + t["exit"] * d["positions"][0]["qty"] * (core.TAKER + core.SLIP), abs=0.02)
        assert client.post(f"/api/of/positions/{pid}/close").status_code == 404
        assert client.get("/api/of/state").json()["positions"] == []
        assert client.get("/api/of/overview").json()["open_positions"] == 0


# ---- walk-forward trigger (last: starts a long background download)
class TestRevalidate:
    def test_revalidate_starts_then_409(self, client):
        r = client.post("/api/of/revalidate")
        assert r.status_code == 200 and r.json() == {"started": True}
        time.sleep(1)
        assert client.get("/api/of/state").json()["revalidating"] is True
        assert client.post("/api/of/revalidate").status_code == 409
