"""4-year candle history for every backtest: crypto from Bybit (Bitget mirror), forex/metals from Dukascopy · cached in Mongo by month, only the newest part is re-downloaded."""
import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone

import httpx

logger = logging.getLogger(__name__)
YEARS = 4
TF_MS = {"1m": 60_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "1d": 86_400_000}
DUKA_TF = {"1m": "1MIN", "5m": "5MIN", "15m": "15MIN", "30m": "30MIN", "1h": "1HOUR", "4h": "4HOUR", "1d": "1DAY"}
DUKA_URL = "https://freeserv.dukascopy.com/2.0/"
JOBS: dict = {}
_TASKS: set = set()  # strong references: a running backtest task is never garbage-collected
_locks: dict = {}


def _month(ts: int) -> str:
    return datetime.fromtimestamp(ts / 1000, timezone.utc).strftime("%Y-%m")


def duka_instrument(symbol: str) -> str:
    return f"{symbol[:3]}/{symbol[3:]}"


async def _duka_page(client: httpx.AsyncClient, symbol: str, tf: str, end_ms: int) -> list:
    r = await client.get(DUKA_URL, params={"path": "chart/json3", "instrument": duka_instrument(symbol), "offer_side": "B", "interval": DUKA_TF[tf],
                                           "splits": "true", "stocks": "true", "limit": 5000, "time_direction": "P", "timestamp": end_ms, "jsonp": "_cb"},
                         headers={"User-Agent": "Mozilla/5.0", "Referer": "https://freeserv.dukascopy.com/"})
    r.raise_for_status()
    t = r.text
    rows = json.loads(t[t.index("(") + 1:t.rindex(")")])
    return sorted([int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in rows if int(k[0]) < end_ms)


async def _crypto_page(market, symbol: str, tf: str, end_ms: int) -> list:
    from market import TF_MAP
    bybit_tf, bitget_tf = TF_MAP[tf]
    rows = None
    if market.provider == "bybit":
        try:
            rows = (await market._bybit("/v5/market/kline", {"category": "linear", "symbol": symbol, "interval": bybit_tf, "limit": 1000,
                                                                "start": max(0, end_ms - 1000 * TF_MS.get(tf, 900_000)), "end": end_ms - 1}))["list"]
        except RuntimeError:
            rows = None
    if rows is None:
        rows = await market._bitget("/api/v2/mix/market/history-candles", {"symbol": symbol, "granularity": bitget_tf, "limit": 200,
                                                                         "productType": "USDT-FUTURES", "endTime": end_ms})
    return sorted([int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5])] for k in rows if int(k[0]) < end_ms)


async def _page(client, market, source, symbol, tf, end_ms) -> list:
    """One page older than end_ms, throttled, retrying rate limits / hiccups with backoff (5 tries)."""
    for k in range(5):
        try:
            await asyncio.sleep(0.15 if source == "crypto" and market.provider != "bybit" else 0.05)
            return await (_duka_page(client, symbol, tf, end_ms) if source == "duka" else _crypto_page(market, symbol, tf, end_ms))
        except Exception as e:
            if k == 4:
                raise
            logger.warning(f"historial {symbol} {tf}: {e} · reintento {k + 1}")
            await asyncio.sleep(2 * (k + 1))


def _raw_db():
    from deps import db  # one cache shared by every bot (not the per-bot prefixed collections)
    return db


async def load(db, source: str, symbol: str, tf: str, market=None, progress=None) -> list:
    """Candles of the last YEARS years (oldest first). `source` = "crypto" (market = MarketData) or "duka". `progress(text)` reports the download.
    Stored by month (saved every 50 pages, so an interrupted download resumes); later runs only fetch what is newer / older than the cache."""
    key = f"{source}:{symbol}:{tf}"
    coll = (db or _raw_db()).hist_candles
    async with _locks.setdefault(key, asyncio.Lock()):
        now = int(time.time() * 1000)
        start = now - YEARS * 365 * 86_400_000
        cached = {}
        async for d in coll.find({"key": key}):
            for r in d["rows"]:
                cached[r[0]] = r
        last, first = (max(cached), min(cached)) if cached else (None, None)
        pending, pages = [], 0

        async def flush():
            nonlocal pending
            if not pending:
                return
            months = {_month(r[0]) for r in pending}
            for r in pending:
                cached[r[0]] = r
            pending = []
            by = {}
            for t, r in cached.items():
                if _month(t) in months and t + TF_MS.get(tf, 0) <= now:  # only closed candles are stored
                    by.setdefault(_month(t), []).append(r)
            for m, rs in by.items():
                await coll.update_one({"_id": f"{key}:{m}"}, {"$set": {"key": key, "rows": sorted(rs)}}, upsert=True)

        async def walk(end, stop):
            nonlocal pending, pages
            while end > stop:
                rows = await _page(client, market, source, symbol, tf, end)
                if not rows:
                    return
                pending += rows
                pages += 1
                end = rows[0][0]
                if progress:
                    progress(f"descargando {symbol} {tf}: {datetime.fromtimestamp(end / 1000, timezone.utc):%Y-%m-%d} ({len(cached) + len(pending):,} velas)")
                if pages % 50 == 0:
                    await flush()

        client = httpx.AsyncClient(timeout=30) if source == "duka" else None
        try:
            await walk(now, last or start)  # newest part (everything on the first run)
            if first and first > start + TF_MS.get(tf, 0) * 2:
                await walk(first, start)  # older part still missing (an earlier run was cut short)
        except Exception as e:  # keep what was downloaded: the next run resumes from there
            logger.warning(f"historial {key}: descarga interrumpida · {e}")
            if not pending and not cached:
                raise
            if progress:
                progress(f"descarga de {symbol} {tf} interrumpida ({str(e)[:60]}) · se usa lo descargado; el próximo backtest la completa")
        finally:
            if client:
                await client.aclose()
        await flush()
        return [cached[t] for t in sorted(cached) if t >= start]


def start_job(fn) -> dict:
    """Runs `fn(progress)` in the background; GET /api/backtest-jobs/{id} returns status, progress and the result."""
    jid = uuid.uuid4().hex[:12]
    job = JOBS[jid] = {"id": jid, "status": "running", "progress": "preparando datos", "result": None, "error": None, "ts": time.time()}

    def progress(text):
        job["progress"] = text

    async def run():
        try:
            job["result"] = await fn(progress)
            job["status"] = "done"
        except Exception as e:
            logger.exception("backtest job")
            job["status"], job["error"] = "error", str(e)[:300]
    task = asyncio.create_task(run())
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
    for k in [k for k, j in JOBS.items() if j["status"] != "running" and time.time() - j["ts"] > 3600]:
        JOBS.pop(k, None)
    return {"job_id": jid, "status": "running"}


def thin_curve(result: dict, n: int = 1500) -> dict:
    curve = result.get("equity_curve") or []
    if len(curve) > n:
        step = len(curve) / n
        result["equity_curve"] = [curve[int(i * step)] for i in range(n)] + [curve[-1]]
    return result
