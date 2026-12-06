"""Bybit USDT-perpetual lot specs for PAPER sizing: public V5 API → MongoDB snapshot → static table (risk.LOT_SIZES). No API keys."""
import asyncio
import logging
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN

import httpx

logger = logging.getLogger(__name__)
META_ID = "bybit_instruments_linear"
PUBLIC_URLS = ("https://api.bybit.com", "https://api.bytick.com")
LIVE, CACHE, STATIC = "bybit_v5_public", "mongo_cache", "static_fallback"
REFRESH_SEC = 12 * 3600
TIMEOUT = 8
DEFAULT_MIN_NOTIONAL = 5.0

SPECS: dict = {}  # symbol → {qty_step, min_qty, max_qty, min_notional, tick_size, source}; only the symbols the bots can trade
STATE = {"source": STATIC, "updated_at": None}


def floor_step(value: float, step: float) -> float:
    """`value` rounded DOWN to an exact multiple of `step` (Decimal: no float residue), as the REAL orders do."""
    st = Decimal(str(step))
    if st <= 0:
        return float(value)
    return float((Decimal(str(value)) / st).to_integral_value(rounding=ROUND_DOWN) * st)


def _num(v, default=None):
    try:
        f = float(v)
        return f if f > 0 else default
    except (TypeError, ValueError):
        return default


def parse(rows: list, wanted: set) -> dict:
    """Rows of /v5/market/instruments-info → specs of the wanted symbols only (the other ~600 contracts are dropped)."""
    out = {}
    for r in rows or []:
        sym = r.get("symbol")
        lot = r.get("lotSizeFilter") or {}
        step, min_qty = _num(lot.get("qtyStep")), _num(lot.get("minOrderQty"))
        if sym not in wanted or not step or not min_qty:
            continue
        out[sym] = {"qty_step": step, "min_qty": min_qty, "max_qty": _num(lot.get("maxOrderQty")),
                    "min_notional": _num(lot.get("minNotionalValue"), DEFAULT_MIN_NOTIONAL), "tick_size": _num((r.get("priceFilter") or {}).get("tickSize"))}
    return out


async def fetch_public(wanted: set, base_urls) -> dict:
    """First base URL that answers retCode 0 with at least one wanted symbol; {} when none does."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        for base in base_urls:
            try:
                specs, cursor = {}, ""
                for _ in range(10):  # pages of 1000
                    r = await client.get(f"{base.rstrip('/')}/v5/market/instruments-info", params={"category": "linear", "limit": 1000, **({"cursor": cursor} if cursor else {})})
                    r.raise_for_status()
                    data = r.json()
                    if data.get("retCode") != 0:
                        raise ValueError(f"retCode {data.get('retCode')}: {data.get('retMsg')}")
                    res = data.get("result") or {}
                    specs.update(parse(res.get("list"), wanted))
                    cursor = res.get("nextPageCursor") or ""
                    if not cursor:
                        break
                if specs:
                    return specs
            except Exception as e:
                logger.debug(f"instrumentos Bybit · {base}: {str(e)[:120]}")
    return {}


async def wanted_symbols(db) -> set:
    """AVAILABLE_SYMBOLS plus every pair active (or with an open position) in a crypto bot."""
    from models import AVAILABLE_SYMBOLS
    out = set(AVAILABLE_SYMBOLS)
    for pre in ("", "lab_", "lab4h_", "cripto2_"):
        s = await db[f"{pre}settings"].find_one({"_id": "main"}, {"symbols": 1, "ema_test_symbols": 1}) or {}
        out |= set(s.get("symbols") or []) | set(s.get("ema_test_symbols") or [])
        out |= set(await db[f"{pre}positions"].distinct("symbol"))
    return out


async def refresh(db, base_url: str = "", static: dict = None) -> dict:
    """Loads the specs (public API → Mongo snapshot → static table) and logs ONE line with how many symbols came from each level. Never raises."""
    try:
        wanted = await wanted_symbols(db)
        urls = list(dict.fromkeys([u for u in (base_url, *PUBLIC_URLS) if u]))
        try:
            live = await asyncio.wait_for(fetch_public(wanted, urls), TIMEOUT * len(urls) + 2)
        except Exception:
            live = {}
        if live:
            now = datetime.now(timezone.utc).isoformat()
            SPECS.update({s: {**v, "source": LIVE} for s, v in live.items()})
            STATE.update(source=LIVE, updated_at=now)
            await db.meta.update_one({"_id": META_ID}, {"$set": {"specs": live, "source": LIVE, "updated_at": now}}, upsert=True)
        elif not SPECS:  # nothing in memory yet (start-up without access to Bybit): last snapshot saved
            doc = await db.meta.find_one({"_id": META_ID}) or {}
            cached = {s: v for s, v in (doc.get("specs") or {}).items() if _num(v.get("qty_step")) and _num(v.get("min_qty"))}
            if cached:
                SPECS.update({s: {**v, "source": CACHE} for s, v in cached.items()})
                STATE.update(source=CACHE, updated_at=doc.get("updated_at"))
        n = {k: sum(1 for s in wanted if (SPECS.get(s) or {}).get("source") == k) for k in (LIVE, CACHE)}
        logger.info(f"Lotes Bybit (paper) · {len(wanted)} símbolos · {LIVE}: {n[LIVE]} · {CACHE}: {n[CACHE]} · {STATIC}: {len(wanted) - n[LIVE] - n[CACHE]}"
                    + (f" (sin tabla estática: {len([s for s in wanted if s not in SPECS and s not in static])})" if static is not None else ""))
    except Exception as e:
        logger.warning(f"Lotes Bybit (paper): no se pudieron cargar · {str(e)[:160]}")
    return STATE


async def refresh_loop(db, base_url_fn, static: dict = None):
    while True:
        await asyncio.sleep(REFRESH_SEC)
        await refresh(db, base_url_fn(), static)
