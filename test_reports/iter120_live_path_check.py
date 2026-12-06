"""Independent end-to-end verification of the Bybit lot-spec LIVE path, using:
  - A tiny local aiohttp server answering /v5/market/instruments-info with 2 pages via nextPageCursor.
  - A THROWAWAY Mongo database on the real MONGO_URL; dropped at the end.
No touching of the running app config.
"""
import asyncio
import os
import socket
import sys

sys.path.insert(0, "/app/backend")

from aiohttp import web
from motor.motor_asyncio import AsyncIOMotorClient

import instruments  # noqa: E402
import risk  # noqa: E402
import backtest  # noqa: E402
import numpy as np  # noqa: E402

MONGO_URL = os.environ["MONGO_URL"] if "MONGO_URL" in os.environ else open("/app/backend/.env").read().split("MONGO_URL=")[1].split("\n")[0].strip().strip('"')
THROWAWAY_DB = "test_instruments_tmp_iter120"


def _row(symbol, step, min_qty, max_qty, notional="5", tick="0.0001"):
    return {"symbol": symbol, "contractType": "LinearPerpetual", "status": "Trading",
            "priceFilter": {"tickSize": tick},
            "lotSizeFilter": {"maxOrderQty": max_qty, "minOrderQty": min_qty, "qtyStep": step,
                              **({"minNotionalValue": notional} if notional else {})}}


PAGE1 = [
    _row("ENAUSDT", "1", "1", "1800000"),
    _row("UNIUSDT", "0.1", "0.1", "60000"),
    _row("ZECUSDT", "0.01", "0.01", "6000"),
    _row("HYPEUSDT", "0.01", "0.01", "30000"),
    # Noise:
    _row("FOOUSDT", "5", "5", "100"),
    _row("BARUSDT", "2", "2", "100"),
    _row("BAZUSDT", "0.5", "0.5", "100"),
]
PAGE2 = [
    _row("ONDOUSDT", "1", "1", "900000", notional=None),
    _row("BTCUSDT", "0.001", "0.001", "1190"),
    _row("QUXUSDT", "7", "7", "100"),
    _row("QUUXUSDT", "3", "3", "100"),
]


async def _handler_ok(request):
    cursor = request.query.get("cursor", "")
    if cursor == "p2":
        return web.json_response({"retCode": 0, "retMsg": "OK",
                                  "result": {"category": "linear", "list": PAGE2, "nextPageCursor": ""}})
    return web.json_response({"retCode": 0, "retMsg": "OK",
                              "result": {"category": "linear", "list": PAGE1, "nextPageCursor": "p2"}})


async def _handler_403(request):
    return web.Response(status=403, text="<html>blocked by cloudfront</html>")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _start(handler, port):
    app = web.Application()
    app.router.add_get("/v5/market/instruments-info", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", port)
    await site.start()
    return runner


async def main():
    results = []
    client = AsyncIOMotorClient(MONGO_URL)
    db = client[THROWAWAY_DB]
    # Seed minimal settings docs so wanted_symbols works
    await db.settings.update_one({"_id": "main"}, {"$set": {"symbols": ["BTCUSDT"], "ema_test_symbols": []}}, upsert=True)

    # ---- PART 1: live load from local mock, 2 pages ----
    port_ok = _free_port()
    runner_ok = await _start(_handler_ok, port_ok)
    try:
        instruments.SPECS.clear()
        instruments.STATE.update(source=instruments.STATIC, updated_at=None)
        state = await instruments.refresh(db, f"http://127.0.0.1:{port_ok}", risk.LOT_SIZES)
        assert state["source"] == "bybit_v5_public", f"expected bybit_v5_public, got {state}"
        assert state["updated_at"], "updated_at missing"
        # Only wanted (AVAILABLE_SYMBOLS + the ones in settings) are kept
        kept = set(instruments.SPECS)
        for s in ("FOOUSDT", "BARUSDT", "BAZUSDT", "QUXUSDT", "QUUXUSDT"):
            assert s not in kept, f"unwanted {s} leaked into SPECS"
        for s in ("ENAUSDT", "UNIUSDT", "ZECUSDT", "HYPEUSDT", "ONDOUSDT", "BTCUSDT"):
            assert s in kept, f"wanted {s} missing"
        # Mongo doc persisted
        doc = await db.meta.find_one({"_id": "bybit_instruments_linear"})
        assert doc and doc["source"] == "bybit_v5_public" and doc["updated_at"] == state["updated_at"]
        assert set(doc["specs"]) == kept
        # Per-symbol spec fidelity
        ena = instruments.SPECS["ENAUSDT"]
        assert ena["qty_step"] == 1.0 and ena["min_qty"] == 1.0 and ena["min_notional"] == 5.0
        uni = instruments.SPECS["UNIUSDT"]
        assert uni["qty_step"] == 0.1 and uni["min_qty"] == 0.1
        ondo = instruments.SPECS["ONDOUSDT"]
        assert ondo["min_notional"] == 5.0  # Bybit sent no minNotionalValue
        results.append("PART1 live load OK: SPECS={} symbols, state={}".format(len(kept), state))
    finally:
        await runner_ok.cleanup()

    # ---- PART 2: HTTP 403, Mongo snapshot loaded ----
    port_403 = _free_port()
    runner_403 = await _start(_handler_403, port_403)
    try:
        instruments.SPECS.clear()
        instruments.STATE.update(source=instruments.STATIC, updated_at=None)
        # patch PUBLIC_URLS to only the mock so we never hit bybit for real
        orig = instruments.PUBLIC_URLS
        instruments.PUBLIC_URLS = (f"http://127.0.0.1:{port_403}",)
        try:
            state = await instruments.refresh(db, "", risk.LOT_SIZES)
        finally:
            instruments.PUBLIC_URLS = orig
        assert state["source"] == "mongo_cache", f"expected mongo_cache, got {state}"
        assert "ENAUSDT" in instruments.SPECS
        assert instruments.SPECS["ENAUSDT"]["source"] == "mongo_cache"
        # lot_qty uses the cached specs
        assert risk.lot_qty("ENAUSDT", 333.33) == 333.0
        results.append("PART2 mongo_cache fallback OK: state={}".format(state))
    finally:
        await runner_403.cleanup()

    # ---- PART 3: empty db + 403 → static_fallback, no exception ----
    client2 = AsyncIOMotorClient(MONGO_URL)
    empty_db_name = THROWAWAY_DB + "_empty"
    empty_db = client2[empty_db_name]
    port_403b = _free_port()
    runner_403b = await _start(_handler_403, port_403b)
    try:
        instruments.SPECS.clear()
        instruments.STATE.update(source=instruments.STATIC, updated_at=None)
        orig = instruments.PUBLIC_URLS
        instruments.PUBLIC_URLS = (f"http://127.0.0.1:{port_403b}",)
        try:
            state = await instruments.refresh(empty_db, "", risk.LOT_SIZES)
        finally:
            instruments.PUBLIC_URLS = orig
        assert state["source"] == "static_fallback", f"expected static_fallback, got {state}"
        assert instruments.SPECS == {}
        assert risk.lot_spec("BTCUSDT")["source"] == "static_fallback"
        results.append("PART3 static_fallback OK (empty db + 403, no raise)")
    finally:
        await runner_403b.cleanup()
        await client2.drop_database(empty_db_name)

    # ---- PART 4: risk.lot_qty/position_size/partial_qty with injected specs ----
    instruments.SPECS.clear()
    instruments.SPECS.update({
        "ENAUSDT": {"qty_step": 1.0, "min_qty": 1.0, "min_notional": 5.0, "source": "bybit_v5_public"},
        "UNIUSDT": {"qty_step": 0.1, "min_qty": 0.1, "min_notional": 5.0, "source": "bybit_v5_public"},
        "HYPEUSDT": {"qty_step": 0.01, "min_qty": 0.01, "min_notional": 5.0, "source": "bybit_v5_public"},
        "ZECUSDT":  {"qty_step": 0.01, "min_qty": 0.01, "min_notional": 5.0, "source": "bybit_v5_public"},
        "ONDOUSDT": {"qty_step": 1.0, "min_qty": 1.0, "min_notional": 5.0, "source": "bybit_v5_public"},
    })
    assert risk.lot_qty("ENAUSDT", 333.33) == 333.0
    # partial of 1 ENA at 50% → 0 (skipped)
    assert risk.partial_qty("ENAUSDT", 1, 50) == 0.0
    # UNIUSDT 0.1 * 3 exact: no float residue
    v = risk.lot_qty("UNIUSDT", 0.1 + 0.1 + 0.1)
    assert v == 0.3 and str(v) == "0.3", f"float residue: {v!r}"
    # min_notional rejection
    assert risk.position_size(100, 100, 1.0, 0.5, 0.4, 5, "ENAUSDT") != (0.0, 0.0)  # sanity
    instruments.SPECS["ENAUSDT"]["min_notional"] = 20.0
    assert risk.position_size(100, 100, 1.0, 0.5, 0.4, 5, "ENAUSDT") == (0.0, 0.0)
    instruments.SPECS["ENAUSDT"]["min_notional"] = 5.0
    results.append("PART4 risk sizing & partial OK")

    # ---- PART 5: backtest parity with ENAUSDT (step 1) and HYPEUSDT (step 0.01) ----
    def synth_df(n=400, base=1.0):
        # Oscillating saw-tooth: each 30-candle block rises +8% then drops -6%
        prices = np.empty(n)
        p = base
        for i in range(n):
            prices[i] = p
            phase = (i // 30) % 2
            p *= 1.003 if phase == 0 else 0.998
        ts = np.arange(n) * 60_000
        df = {
            "ts": ts, "open": prices, "high": prices * 1.001, "low": prices * 0.999,
            "close": prices, "atr": np.full(n, base * 0.01),
            "ema10": prices, "ema20": prices, "ema9": prices, "ema21": prices, "ema27": prices,
        }
        import pandas as pd
        return pd.DataFrame(df)

    # Synthesize signals at a few candles directly (skip strategies module complexity)
    df = synth_df(n=600, base=0.5)  # price ~0.5 for ENA
    signals = {}
    # Hand-craft a few long signals right at the start of a rising block
    for i in (220, 280, 340, 400, 460, 520):
        p = float(df["close"].iloc[i])
        signals[i] = {"side": "long", "strategy": "ema_test", "price": p,
                      "atr": float(df["atr"].iloc[i]),
                      "sl": p * 0.98,
                      "tp": p * 1.02,
                      "key_ts": int(df["ts"].iloc[i])}
    res = backtest.simulate(df, signals, risk_pct=1.0, leverage=5, trailing=False, initial=10000.0, symbol="ENAUSDT")
    for t in res["trades"]:
        assert float(t["qty"]).is_integer(), f"ENAUSDT qty not integer: {t['qty']!r}"
    results.append(f"PART5a ENAUSDT backtest OK, trades={len(res['trades'])}, all qty integer")

    df2 = synth_df(n=600, base=25.0)
    signals2 = {}
    for i in (220, 280, 340, 400, 460, 520):
        p = float(df2["close"].iloc[i])
        signals2[i] = {"side": "long", "strategy": "ema_test", "price": p,
                       "atr": float(df2["atr"].iloc[i]),
                       "sl": p * 0.98,
                       "tp": p * 1.02,
                       "key_ts": int(df2["ts"].iloc[i])}
    res2 = backtest.simulate(df2, signals2, risk_pct=1.0, leverage=5, trailing=False, initial=10000.0, symbol="HYPEUSDT")
    for t in res2["trades"]:
        s = f"{t['qty']:.10f}".rstrip("0").rstrip(".")
        decimals = len(s.split(".")[1]) if "." in s else 0
        assert decimals <= 2, f"HYPEUSDT qty has >2 decimals: {t['qty']!r}"
        # also no float residue:
        assert "0000000" not in repr(t["qty"]) and "9999999" not in repr(t["qty"]), f"float residue: {t['qty']!r}"
    results.append(f"PART5b HYPEUSDT backtest OK, trades={len(res2['trades'])}, qty decimals<=2, no residue")

    # ---- Cleanup ----
    await client.drop_database(THROWAWAY_DB)

    print("\n".join(results))
    print("\nALL CHECKS PASSED")


if __name__ == "__main__":
    asyncio.run(main())
