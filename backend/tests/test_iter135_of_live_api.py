"""Iter135 — Order Flow REAL-mode gates via HTTP (no keys loaded) + paper flows unaffected. Never switches the bot to REAL."""
import asyncio, os, time
import httpx
import pytest
import requests
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from orderflow.engine import OrderFlowBot, DEFAULTS

BASE = os.environ["REACT_APP_BACKEND_URL"].rstrip("/")


@pytest.fixture(scope="module")
def s():
    r = requests.post(f"{BASE}/api/auth/login", json={"password": "BlackCat2233@"}, timeout=15)
    if r.status_code != 200:
        pytest.skip("login failed")
    ses = requests.Session()
    ses.headers["Authorization"] = f"Bearer {r.json()['token']}"
    return ses


# ---- mode checklist ----
def test_mode_checklist_no_keys(s):
    m = s.get(f"{BASE}/api/of/mode").json()
    assert [c["id"] for c in m["checks"]] == ["keys", "verified", "stopped", "flat"]
    ok = {c["id"]: c["ok"] for c in m["checks"]}
    assert ok["keys"] is False and ok["verified"] is False and m["can_go_live"] is False
    assert m["mode"] == "paper" and m["keys"] == ["BYBIT_OF_API_KEY", "BYBIT_OF_API_SECRET"] and m["wallet"] is None


def test_golive_blocked_409(s):
    r = s.post(f"{BASE}/api/of/mode", json={"mode": "live", "confirm": "REAL"})
    assert r.status_code == 409
    d = r.json()["detail"]
    assert "Faltan requisitos" in d and "Claves API" in d and "verificada" in d
    assert s.get(f"{BASE}/api/of/mode").json()["mode"] == "paper"


def test_golive_wrong_confirm(s):
    r = s.post(f"{BASE}/api/of/mode", json={"mode": "live", "confirm": "nope"})
    print("wrong confirm w/o requirements ->", r.status_code, r.text)
    assert r.status_code in (400, 409)
    assert s.get(f"{BASE}/api/of/mode").json()["mode"] == "paper"


def test_mode_paper_noop(s):
    r = s.post(f"{BASE}/api/of/mode", json={"mode": "paper"})
    assert r.status_code == 200 and r.json()["mode"] == "paper"


def test_mode_invalid_422(s):
    assert s.post(f"{BASE}/api/of/mode", json={"mode": "xx"}).status_code == 422


# ---- connection test ----
def test_live_test_no_keys_424(s):
    r = s.post(f"{BASE}/api/of/live/test", json={"env": "mainnet"})
    assert r.status_code == 424 and r.json()["detail"].startswith("Faltan las claves API")


def test_live_test_bad_url_422(s):
    assert s.post(f"{BASE}/api/of/live/test", json={"env": "mainnet", "base_url": "ftp://x"}).status_code == 422


def test_live_test_bad_env_422(s):
    assert s.post(f"{BASE}/api/of/live/test", json={"env": "foo"}).status_code == 422


# ---- state/overview ----
def test_state_live_object(s):
    st = s.get(f"{BASE}/api/of/state").json()
    assert st["live"]["mode"] == "paper" and st["account"]["live"] is False
    assert isinstance(st["account"]["equity"], (int, float))


def test_overview_mode(s):
    o = s.get(f"{BASE}/api/of/overview").json()
    assert o["mode"] == "paper" and "equity" in o and "running" in o


def test_unauth_401():
    assert requests.get(f"{BASE}/api/of/mode").status_code == 401


# ---- paper flows unaffected ----
def test_settings_roundtrip(s):
    before = s.get(f"{BASE}/api/of/state").json()["settings"]
    try:
        r = s.put(f"{BASE}/api/of/settings", json={"risk_pct": 1.5})
        assert r.status_code == 200 and r.json()["risk_pct"] == 1.5
        assert s.get(f"{BASE}/api/of/state").json()["settings"]["risk_pct"] == 1.5
    finally:
        s.put(f"{BASE}/api/of/settings", json={"risk_pct": before["risk_pct"]})
    assert s.get(f"{BASE}/api/of/state").json()["settings"]["risk_pct"] == before["risk_pct"]


def test_reset_validation_422(s):
    assert s.post(f"{BASE}/api/of/reset", json={"initial": 50}).status_code == 422


def test_reset_paper_scratch_db():
    """Reset on a scratch DB (in-process) so the user's paper history is not archived."""
    async def go():
        cl = AsyncIOMotorClient(os.environ["MONGO_URL"])
        name = f"of_reset_test_{os.getpid()}_{time.time_ns()}"
        bot = OrderFlowBot(cl[name])
        await bot.db.of_settings.insert_one(dict(DEFAULTS))
        await bot.db.of_account.insert_one({"_id": "main", "initial": 10_000.0, "balance": 9000.0, "peak": 10_000.0})
        await bot.db.of_registry.insert_one({"_id": "main", "combos": []})
        try:
            from orderflow import routes
            import deps
            app = FastAPI()
            app.include_router(routes.build_router(bot))
            app.dependency_overrides[deps.require_auth] = lambda: None
            c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
            r = await c.post("/api/of/reset", json={"initial": 5000})
            assert r.status_code == 200 and r.json()["balance"] == 5000 and r.json()["initial"] == 5000
            st = (await c.get("/api/of/state")).json()
            assert st["account"]["equity"] == 5000 and st["account"]["live"] is False
            await bot.feed.stop()
        finally:
            await cl.drop_database(name)
    asyncio.run(go())
