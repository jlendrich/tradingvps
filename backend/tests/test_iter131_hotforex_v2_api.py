"""Iter131 — Hotforex V2 in-process API + engine flow (TestClient; needs MONGO_URL/DB_NAME/JWT_SECRET/INITIAL_PASSWORD env, scratch DB)."""
import os
import time
import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.skipif(not os.environ.get("MONGO_URL") or not os.environ.get("INITIAL_PASSWORD"), reason="in-process env not set")

PWD = os.environ.get("INITIAL_PASSWORD")


@pytest.fixture(scope="module")
def client():
    import server
    with TestClient(server.app) as c:
        r = c.post("/api/auth/login", json={"password": PWD})
        assert r.status_code == 200, r.text
        c.headers.update({"Authorization": f"Bearer {r.json()['token']}"})
        yield c


# ---- endpoints exist / auth / other bots unaffected
class TestHotforexV2Api:
    @pytest.mark.parametrize("path", ["/api/fx2/overview", "/api/fx2/dashboard", "/api/fx2/meta", "/api/fx2/settings", "/api/fx2/v2/state"])
    def test_v2_endpoints_200(self, client, path):
        r = client.get(path)
        assert r.status_code == 200, r.text

    def test_requires_auth(self, client):
        tok = client.headers.pop("Authorization")
        try:
            assert client.get("/api/fx2/v2/state").status_code in (401, 403)
            assert client.get("/api/fx2/settings").status_code in (401, 403)
        finally:
            client.headers["Authorization"] = tok

    @pytest.mark.parametrize("path", ["/api/fx/settings", "/api/fx/overview", "/api/pepper/settings", "/api/pepper/overview"])
    def test_other_fx_bots_still_work(self, client, path):
        assert client.get(path).status_code == 200

    def test_defaults(self, client):
        s = client.get("/api/fx2/settings").json()
        assert s["timeframe"] == "5m" and s["v2_target_r"] == 1.5 and s["v2_edge_min"] == 10 and s["v2_sessions"] == ["asia", "london", "newyork"]
        assert not s["trailing_enabled"] and not s["breakeven_enabled"] and not s["partial_tp_enabled"]
        # other bots keep their own timeframe (not forced to 5m by V2)
        assert "v2_sessions" in client.get("/api/fx/settings").json()

    def test_state_shape(self, client):
        d = client.get("/api/fx2/v2/state").json()
        assert len(d["sessions"]) == 3
        for s in d["sessions"]:
            assert {"id", "open", "until", "flat", "active"} <= set(s) and isinstance(s["active"], bool)
            assert s["open"] < s["until"] < s["flat"]
        assert set(d["settings"]) >= {"v2_sessions", "v2_target_r", "v2_edge_min", "v2_or_minutes"}
        assert isinstance(d["pairs"], list) and isinstance(d["runs"], list) and isinstance(d["trades_today"], int)
        assert set(d["setups"]) == {"orb", "asia_range"}

    @pytest.mark.parametrize("rid", ["nope", "0" * 24, "abc123"])
    def test_bad_run_404(self, client, rid):
        assert client.get(f"/api/fx2/v2/runs/{rid}").status_code == 404


# ---- settings validation
    @pytest.mark.parametrize("body", [{"v2_sessions": []}, {"v2_sessions": ["mars"]}, {"v2_or_minutes": 7}, {"v2_or_minutes": 0},
                                      {"v2_target_r": 0.5}, {"v2_target_r": 3.5}, {"v2_edge_min": -1}, {"v2_edge_min": 31}])
    def test_invalid_422(self, client, body):
        r = client.put("/api/fx2/settings", json=body)
        assert r.status_code == 422, (body, r.status_code, r.text)

    def test_partial_invalid_session_list(self, client):
        r = client.put("/api/fx2/settings", json={"v2_sessions": ["asia", "mars"]})
        print("asia+mars ->", r.status_code, r.json().get("v2_sessions") if r.status_code == 200 else r.text)
        assert r.status_code in (200, 422)

    def test_valid_update_persists(self, client):
        r = client.put("/api/fx2/settings", json={"v2_sessions": ["london", "newyork"], "v2_or_minutes": 30, "v2_target_r": 2.0, "v2_edge_min": 15})
        assert r.status_code == 200, r.text
        s = client.get("/api/fx2/settings").json()
        assert s["v2_sessions"] == ["london", "newyork"] and s["v2_or_minutes"] == 30 and s["v2_target_r"] == 2.0 and s["v2_edge_min"] == 15
        st = client.get("/api/fx2/v2/state").json()["settings"]
        assert st["v2_or_minutes"] == 30
        # fx bot not touched
        assert client.get("/api/fx/settings").json()["v2_or_minutes"] == 15
        client.put("/api/fx2/settings", json={"v2_sessions": ["asia", "london", "newyork"], "v2_or_minutes": 15, "v2_target_r": 1.5, "v2_edge_min": 10})


# ---- engine _v2_evaluate with a forced Time Machine verdict
    def _res(self, eng):
        from fx.v2 import sessions
        now = time.time()
        o = int(now) - int(now) % 300 - 600
        flat = int(now) + 3 * 3600
        entry = 150.000
        res = {"state": "triggered", "side": "long", "hi": 149.950, "lo": 149.800, "close": entry, "bar_ts": o, "index": 10,
               "plan": {"entry": entry, "sl": 149.875, "tp": round(entry + 1.5 * 0.125, 3), "risk": 0.125}}
        return res, (o - 3600, o + 3600, flat), sessions

    def _patch(self, monkeypatch, ok=True):
        from fx.v2 import timemachine as tm
        import fx.engine_signals as es
        import trade_guard
        monkeypatch.setattr(es, "market_open", lambda: True)
        monkeypatch.setattr(trade_guard, "entry_block", lambda *a, **k: (None, None))
        fake = {"mc": {"resolved_target": 0.62, "replays": 10000, "p_target": 0.5, "p_stop": 0.3, "p_neither": 0.2, "avg_r": 0.3, "bands": [[1, 2, 3, 4, 5]]},
                "history": {"sessions": 40, "fired": 10, "target": 6, "stop": 4, "neither": 0, "avg_r": 0.2, "rows": []},
                "verdict": {"pass": ok, "label": "Claramente a favor del objetivo", "edge_pts": 22.0, "breakeven": 0.4, "required": 0.5, "reason": None if ok else "ventaja baja"},
                "seed": 19, "pool_days": 10, "pool": "conditioned", "until": "x", "ms": 5}
        monkeypatch.setattr(tm, "run", lambda *a, **k: fake)

    def test_approved_opens_position_then_same_session_rejected(self, client, monkeypatch):
        import deps
        from bson import ObjectId
        eng = deps.v2_engine
        self._patch(monkeypatch)
        res, b, sessions = self._res(eng)
        async def go():
            async def pool(sym):
                return []
            eng._v2_pool = pool
            s = await eng.get_settings()
            st = await eng.funnel_state(s)
            st["block"] = None
            day = "2099-01-01"
            k1 = f"v2:USDJPY:asia:orb:{day}"
            state1 = await eng._v2_evaluate("USDJPY", "asia", "orb", res, s, st, b, k1, 0.1, res["close"], 0.012, 3, 3)
            pos = await eng.db.positions.find_one({"symbol": "USDJPY", "strategy": "v2_orb"})
            sig = await eng.db.signals.find_one({"key": k1})
            run = await eng.db.timemachine.find_one({"signal_id": str(sig["_id"])})
            # second setup same pair same session
            k2 = f"v2:USDJPY:asia:asia_range:{day}"
            state2 = await eng._v2_evaluate("USDJPY", "asia", "asia_range", res, s, st, b, k2, 0.1, res["close"], 0.012, 3, 3)
            sig2 = await eng.db.signals.find_one({"key": k2})
            out = (state1, pos, sig, run, state2, sig2)
            if pos:
                await eng.db.positions.delete_one({"_id": pos["_id"]})
            for x in (sig, sig2):
                if x:
                    await eng.db.signals.delete_one({"_id": x["_id"]})
            if run:
                await eng.db.timemachine.delete_one({"_id": run["_id"]})
            return out
        state1, pos, sig, run, state2, sig2 = client.portal.call(go)
        print("state1", state1, "note", sig.get("note"))
        assert state1 == "executed", sig.get("note")
        assert pos["strategy"] == "v2_orb" and pos["rr_target"] == 1.5
        assert pos["expires_at"] == sessions.iso(b[2])
        assert pos["rules"]["trailing_enabled"] is False and pos["rules"]["breakeven_enabled"] is False and pos["rules"]["partial_tp_enabled"] is False
        assert sig["ai_model"] == "Máquina del tiempo" and sig["ai_decision"] == "APROBADA" and sig.get("executed") is True
        assert run is not None and run["mc"]["bands"]
        assert state2 == "rejected" and "una operación por par y sesión" in sig2["note"]

    def test_run_endpoint_and_latest_bands(self, client, monkeypatch):
        import deps
        eng = deps.v2_engine
        async def ins():
            r = await eng.db.timemachine.insert_one({"symbol": "TEST_X", "mc": {"bands": [[1, 2, 3, 4, 5]], "resolved_target": 0.5}, "history": {"rows": [1]}, "verdict": {}})
            return str(r.inserted_id)
        rid = client.portal.call(ins)
        try:
            d = client.get("/api/fx2/v2/state").json()
            assert d["runs"][0]["id"] == rid and d["runs"][0]["mc"]["bands"]
            one = client.get(f"/api/fx2/v2/runs/{rid}").json()
            assert one["id"] == rid and one["history"]["rows"] == [1]
        finally:
            from bson import ObjectId
            client.portal.call(lambda: eng.db.timemachine.delete_one({"_id": ObjectId(rid)}))

    def test_pass_verdict_does_not_open(self, client, monkeypatch):
        import deps
        eng = deps.v2_engine
        self._patch(monkeypatch, ok=False)
        res, b, _ = self._res(eng)
        async def go():
            async def pool(sym):
                return []
            eng._v2_pool = pool
            s = await eng.get_settings()
            st = await eng.funnel_state(s)
            st["block"] = None
            k = "v2:AUDUSD:asia:orb:2099-01-02"
            state = await eng._v2_evaluate("AUDUSD", "asia", "orb", res, s, st, b, k, 0.1, res["close"], 0.012, 3, 3)
            sig = await eng.db.signals.find_one({"key": k})
            pos = await eng.db.positions.find_one({"symbol": "AUDUSD", "strategy": "v2_orb"})
            await eng.db.signals.delete_one({"_id": sig["_id"]})
            await eng.db.timemachine.delete_many({"signal_id": str(sig["_id"])})
            return state, sig, pos
        state, sig, pos = client.portal.call(go)
        assert state == "rejected" and sig["ai_decision"] == "PASS" and pos is None

    def test_max_trades_per_day(self, client, monkeypatch):
        import deps
        eng = deps.v2_engine
        self._patch(monkeypatch)
        res, b, _ = self._res(eng)
        called = []
        async def go():
            from models import now_iso
            s = await eng.get_settings()
            ids = [(await eng.db.trades.insert_one({"symbol": "TEST_T", "strategy": "v2_orb", "opened_at": now_iso()})).inserted_id for _ in range(s.v2_max_trades_day)]
            async def pool(sym):
                called.append(sym)
                return []
            eng._v2_pool = pool
            st = await eng.funnel_state(s)
            st["block"] = None
            k = "v2:NZDUSD:asia:orb:2099-01-03"
            state = await eng._v2_evaluate("NZDUSD", "asia", "orb", res, s, st, b, k, 0.1, res["close"], 0.012, 3, 3)
            sig = await eng.db.signals.find_one({"key": k})
            await eng.db.trades.delete_many({"_id": {"$in": ids}})
            await eng.db.signals.delete_one({"_id": sig["_id"]})
            return state, sig
        state, sig = client.portal.call(go)
        assert state == "rejected" and "máximo de operaciones del día" in sig["note"] and sig["ai_model"] == "Reglas V2" and not called
