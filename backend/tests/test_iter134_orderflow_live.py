"""Iter134 — Order Flow bot REAL mode on its Bybit sub-account, end to end against the signed local Bybit mock (scripts/bybit_mock.py on :8013)."""
import asyncio, os, socket, subprocess, sys, time
import httpx
import pytest
from bson import ObjectId
from fastapi import FastAPI
from motor.motor_asyncio import AsyncIOMotorClient
from orderflow import registry
from orderflow.engine import OrderFlowBot, DEFAULTS


PORT = 8013
MOCK = f"http://127.0.0.1:{PORT}"


@pytest.fixture(scope="module", autouse=True)
def mock_server():
    up = lambda: socket.socket().connect_ex(("127.0.0.1", PORT)) == 0  # noqa: E731
    proc = None
    if not up():
        proc = subprocess.Popen([sys.executable, "/app/scripts/bybit_mock.py"], env={**os.environ, "BYBIT_MOCK_PORT": str(PORT)},
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(50):
            if up():
                break
            time.sleep(0.2)
    yield
    if proc:
        proc.terminate()


@pytest.fixture(autouse=True)
def keys(monkeypatch):
    monkeypatch.setenv("BYBIT_OF_API_KEY", "mockkey")
    monkeypatch.setenv("BYBIT_OF_API_SECRET", "mocksecret")
    httpx.post(f"{MOCK}/mock/reset")
    httpx.post(f"{MOCK}/mock/price/SOLUSDT", params={"price": 100.0})


def with_bot(fn, live=True):
    async def go():
        client = AsyncIOMotorClient(os.environ["MONGO_URL"])
        name = f"of_live_test_{os.getpid()}_{time.time_ns()}"
        bot = OrderFlowBot(client[name])
        await bot.db.of_settings.insert_one({**DEFAULTS, "live_base_url": MOCK, **({"mode": "live", "live_verified_at": "x"} if live else {})})
        await bot.db.of_account.insert_one({"_id": "main", "initial": 10_000.0, "balance": 10_000.0, "peak": 10_000.0})
        try:
            return await fn(bot)
        finally:
            await client.drop_database(name)
    return asyncio.run(go())


async def place(bot, sym="SOLUSDT"):
    sig = {"symbol": sym, "side": 1, "entry": 100.0, "sl": 99.0, "tp": 103.0, "risk": 1.0}
    sid = str((await bot.db.of_signals.insert_one(dict(sig))).inserted_id)
    await bot._place(sig, sid, registry.VALIDATED[2], await bot.settings())
    return sid


def test_live_order_sized_on_real_equity_fills_and_closes_on_exchange_stop():
    async def run(bot):
        sid = await place(bot)
        o = await bot.db.of_orders.find_one({"status": "open"})
        assert o["live"] and o["order_id"] and o["qty"] == pytest.approx(10.0)       # 1 % of the mock's 1,000 USDT / risk 1
        assert (await bot.db.of_signals.find_one({"_id": ObjectId(sid)}))["executed"]
        bot.feed.state["SOLUSDT"].last = 100.0
        await bot.manage()
        p = await bot.db.of_positions.find_one({"status": "open"})
        assert p["live"] and p["qty"] == pytest.approx(10.0) and p["entry"] == pytest.approx(100.0)
        await bot.db.of_positions.update_one({"_id": p["_id"]}, {"$set": {"opened_ts": time.time() - 60}})
        httpx.post(f"{MOCK}/mock/close/SOLUSDT", params={"reason": "sl"})
        bot.next_pos_sync = 0
        await bot.manage()
        t = await bot.db.of_trades.find_one()
        assert t["live"] and t["reason"] == "stop" and t["exit"] == pytest.approx(99.0) and t["pnl"] < -10 and t["r"] < -1
        assert (await bot.db.of_account.find_one())["balance"] == 10_000.0                 # paper balance untouched by real trades
        rd = await bot.readiness()
        assert rd["metrics"]["trades"] == 0                                                # real trades never count as paper evidence
    with_bot(run)


def test_live_time_exit_and_manual_close_go_through_bybit():
    async def run(bot):
        await place(bot)
        bot.feed.state["SOLUSDT"].last = 100.0
        await bot.manage()
        p = await bot.db.of_positions.find_one({"status": "open"})
        httpx.post(f"{MOCK}/mock/price/SOLUSDT", params={"price": 101.0})
        assert await bot.close_manual(str(p["_id"]))
        t = await bot.db.of_trades.find_one()
        assert t["reason"] == "manual" and t["exit"] == pytest.approx(101.0) and t["pnl"] > 0
        assert not httpx.get(f"{MOCK}/mock/state").json()["positions"]
    with_bot(run)


def test_live_order_rejected_leaves_note_and_no_order():
    async def run(bot):
        await bot.db.of_settings.update_one({"_id": "main"}, {"$set": {"live_base_url": "http://127.0.0.1:9"}})
        sid = await place(bot)
        assert await bot.db.of_orders.count_documents({}) == 0
        assert (await bot.db.of_signals.find_one({"_id": ObjectId(sid)}))["note"].startswith("No ejecutada")
    with_bot(run)


def test_live_cancelled_by_exchange_marks_order():
    async def run(bot):
        sid = str((await bot.db.of_signals.insert_one({"x": 1})).inserted_id)
        await bot.db.of_orders.insert_one({"symbol": "SOLUSDT", "side": 1, "limit": 100.0, "status": "open", "expires": time.time() + 900, "signal_id": sid,
                                           "live": True, "order_id": "missing"})
        bot.feed.state["SOLUSDT"].last = 100.0
        await bot.manage()                                    # unknown order id → mock returns nothing → order stays open, no crash
        assert (await bot.db.of_orders.find_one())["status"] == "open"
    with_bot(run)


def test_mode_api_gates_and_switch(monkeypatch):
    async def run(bot):
        from orderflow import routes
        app = FastAPI()
        app.include_router(routes.build_router(bot))
        import deps
        app.dependency_overrides[deps.require_auth] = lambda: None
        c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")
        await bot.db.of_registry.insert_one({"_id": "main", "combos": []})
        m = (await c.get("/api/of/mode")).json()
        assert m["mode"] == "paper" and not m["can_go_live"] and [x["ok"] for x in m["checks"]] == [True, False, True, True]
        assert (await c.post("/api/of/mode", json={"mode": "live", "confirm": "REAL"})).status_code == 409
        assert (await c.post("/api/of/live/test", json={"env": "mainnet", "base_url": "ftp://x"})).status_code == 422
        r = (await c.post("/api/of/live/test", json={"env": "testnet", "base_url": MOCK}))
        assert r.status_code == 200 and r.json()["wallet"]["equity"] == pytest.approx(1000.0)
        assert (await c.post("/api/of/mode", json={"mode": "live", "confirm": "no"})).status_code == 400
        m = (await c.post("/api/of/mode", json={"mode": "live", "confirm": "real"})).json()
        assert m["mode"] == "live" and m["env"] == "testnet" and m["wallet"]["equity"] == pytest.approx(1000.0)
        st = (await c.get("/api/of/state")).json()
        assert st["account"]["live"] and st["account"]["equity"] == pytest.approx(1000.0) and st["account"]["initial"] == pytest.approx(1000.0)
        assert (await c.post("/api/of/reset", json={"initial": 1000})).status_code == 409
        assert (await c.put("/api/of/settings", json={"running": True})).status_code == 200
        assert (await c.post("/api/of/mode", json={"mode": "paper"})).status_code == 409          # running
        (await c.put("/api/of/settings", json={"running": False}))
        assert (await c.post("/api/of/mode", json={"mode": "paper"})).json()["mode"] == "paper"
        monkeypatch.delenv("BYBIT_OF_API_KEY")
        assert (await c.post("/api/of/live/test", json={"env": "mainnet"})).status_code == 424
        await bot.feed.stop()
    with_bot(run, live=False)
