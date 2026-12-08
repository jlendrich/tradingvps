"""Restart-safe scan bookkeeping shared by the crypto and FX engines (market-agnostic): candle locks survive a server restart."""
import time
from datetime import datetime, timedelta, timezone

TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}
REHYDRATE_SEC = 2 * 3600
STARTUP_SKIP_SEC = 60


async def rehydrate(engine):
    """signal_keys (any verdict already given on a candle) and funnel_opened (pair traded on a candle) from the last 2 h of signals."""
    since = (datetime.now(timezone.utc) - timedelta(seconds=REHYDRATE_SEC)).isoformat()
    opened = engine.__dict__.setdefault("funnel_opened", {})
    async for s in engine.db.signals.find({"created_at": {"$gte": since}}, {"key": 1, "symbol": 1, "executed": 1, "ai_decision": 1}):
        key = s.get("key") or ""
        if key:
            engine.signal_keys.add(key)
        parts = key.split(":")   # funnel keys: SYMBOL:STRATEGY:candle_ts:decision_ts
        if len(parts) < 3 or not parts[2].isdigit():
            continue
        if s.get("ai_decision") == "BAJA_CONFIANZA" or s.get("executed"):   # same candle locks the in-memory funnel keeps
            engine.signal_keys.add(":".join(parts[:3]))
        if s.get("executed"):
            opened[s["symbol"]] = int(parts[2])


def candle_ts(tf: str, now: float = None) -> int:
    sec = TF_SECONDS.get(tf, 3600)
    return int((time.time() if now is None else now) // sec * sec)


async def skip_startup_scan(engine, tf: str, now: float = None) -> bool:
    """After a restart: no blind scan when the current candle was already scanned and its close is more than 60 s away."""
    now = time.time() if now is None else now
    col = getattr(getattr(engine, "db", None), "scan_state", None)
    if col is None:   # lightweight engines (tests) without the collection: always scan
        return False
    try:
        doc = await col.find_one({"_id": "main"})
    except Exception:
        return False
    left = candle_ts(tf, now) + TF_SECONDS.get(tf, 3600) - now
    return bool(doc) and doc.get("tf") == tf and doc.get("candle_ts") == candle_ts(tf, now) and left > STARTUP_SKIP_SEC


async def mark_scanned(engine, tf: str):
    col = getattr(getattr(engine, "db", None), "scan_state", None)
    if col is None:
        return
    try:
        await col.update_one({"_id": "main"}, {"$set": {"tf": tf, "candle_ts": candle_ts(tf), "at": time.time()}}, upsert=True)
    except Exception:
        pass
