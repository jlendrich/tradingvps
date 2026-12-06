"""GET /export-all: every piece of data of one bot as readable JSON (credentials only through the stores' .public(), plus a final secret scrub)."""
import logging
import re
from datetime import datetime, timezone

from bson import ObjectId

import ai_rules
import evolution
import performance
from config import mask
from fx.shadow import shadow_stats as fx_shadow_stats
from shadow import shadow_stats

logger = logging.getLogger(__name__)
DROP = {"password_hash", "token_version"}
SECRET = re.compile(r"(secret|api_key|apikey|token|password|llm_key|private_key)", re.I)
MASKED = ("•", "*")


def clean(v, key: str = ""):
    """BSON-safe and secret-safe copy: ObjectId → str, datetime → ISO, _id → id, credentials dropped / masked."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if k in DROP:
                continue
            out["id" if k == "_id" else k] = clean(x, k)
        return out
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, ObjectId):
        return str(v)
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, bytes):
        return None
    if isinstance(v, str) and key and SECRET.search(key) and not key.endswith(("_set", "_configured")) and v and not v.startswith(MASKED):
        return mask(v)
    return v


async def _find(coll, sort=None, limit: int = 0, q: dict = None) -> list:
    cur = coll.find(q or {})
    if sort:
        cur = cur.sort(*sort)
    return [doc async for doc in (cur.limit(limit) if limit else cur)]


async def _safe(name: str, coro, errors: dict):
    try:
        return await coro
    except Exception as e:  # an optional section that does not apply to this bot never breaks the export
        errors[name] = str(e)[:200]
        logger.info(f"export-all · {name}: {e}")
        return None


def _bot_key(engine) -> str:
    return getattr(engine, "bot_key", None) or getattr(getattr(engine, "profile", None), "key", None) or "bybit"


def _config_public(engine):
    for attr in ("live_store", "store"):
        st = getattr(engine, attr, None)
        if st is not None and hasattr(st, "public"):
            return st.public()
    if _bot_key(engine) == "bybit":
        from deps import store
        return store.public()
    return None


async def export_all(engine, label: str, cur) -> dict:
    db, errors = engine.db, {}
    fx = hasattr(engine, "profile")
    settings = await engine.get_settings()
    health = engine.broker_health() if hasattr(engine, "broker_health") else None
    if hasattr(health, "__await__"):
        health = await health
    news = getattr(engine, "news", None)
    data = {
        "meta_export": {"label": label, "bot_key": _bot_key(engine), "exported_at": datetime.now(timezone.utc).isoformat(), "currency": cur(),
                        "mode": getattr(engine, "mode_label", None), "env": getattr(engine, "env", None), "running": getattr(engine, "running", None),
                        "scanning": getattr(engine, "scanning", None), "last_scan": getattr(engine, "last_scan", None), "broker_health": health},
        "settings": settings.model_dump(),
        "config_public": await _safe("config_public", _async(_config_public, engine), errors),
        "account": {"summary": await _safe("account", engine.account_summary(), errors), "base": await db.account.find_one({"_id": "main"})},
        "positions": {"open": await _find(db.positions, ("opened_at", -1)), "pending_entries": await _find(db.pending_entries),
                      "pending_orders": await _find(db.pending_orders)},
        "trades": await _find(db.trades, ("closed_at", -1), 5000),
        "performance": {"summary": await _safe("performance", performance.performance(db, fx_shadow_stats if fx else shadow_stats), errors),
                        "pair_ranking_30d": await _safe("pair_ranking", _pair_ranking(engine, settings), errors)},
        "signals": await _find(db.signals, ("_id", -1), 1000),
        "shadows": {"open": await _find(db.shadow_positions), "closed": await _find(db.shadow_trades, ("closed_at", -1), 2000)},
        "learned_rules": {"rules": await _safe("learned_rules", ai_rules.list_rules(db), errors), "events": await _safe("learned_events", ai_rules.events(db, limit=200), errors)},
        "evolution": await _safe("evolution", evolution.timeline(engine, limit=200), errors),
        "cash_flows": await _find(db.cash_flows, ("ts", 1)),
        "equity_curve": list(reversed(await _find(db.equity, ("_id", -1), 2000))),
        "logs": list(reversed(await _find(db.logs, ("_id", -1), 1000))),
        "extras": {
            "wf_checks_latest": await db.wf_checks.find_one({"_id": "latest"}),
            "weekly_latest": await db.weekly.find_one({"_id": "latest"}),
            "ai_reviews_last": await db.ai_reviews.find_one({"_id": "last"}),
            "news": news.summary() if news is not None and hasattr(news, "summary") else None,
            "meta_reopt": await db.meta.find_one({"_id": "reopt"}),
            "meta_prune": await db.meta.find_one({"_id": "prune"}),
            "lab": await _find(db.lab, limit=50),
            **({} if fx else {"instrument_specs": await _safe("instrument_specs", _instrument_specs(engine, settings), errors)}),
        },
    }
    if errors:
        data["meta_export"]["sections_not_available"] = errors
    return clean(data)


async def _instrument_specs(engine, settings) -> dict:
    """Crypto bots: PAPER lot of every active pair and where it came from (Bybit public API, its Mongo snapshot or the static table)."""
    import instruments
    from risk import lot_spec
    syms = dict.fromkeys([*settings.symbols, *(settings.ema_test_symbols if settings.ema_test_enabled else []), *await engine.db.positions.distinct("symbol")])
    return {"source": instruments.STATE["source"], "updated_at": instruments.STATE["updated_at"],
            "active_symbols": {s: {k: lot_spec(s)[k] for k in ("qty_step", "min_qty", "min_notional", "source")} for s in syms}}


async def _async(fn, *a):
    return fn(*a)


async def _pair_ranking(engine, settings):
    from fx.symbols import SPECS
    from models import AVAILABLE_SYMBOLS
    return await performance.pair_ranking(engine.db, settings.symbols, 30, list(SPECS) if hasattr(engine, "profile") else AVAILABLE_SYMBOLS)
