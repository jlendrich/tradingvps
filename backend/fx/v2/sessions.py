"""Hotforex V2 · trading sessions (local exchange hours, DST-aware): opening range, entry window and flat-by time of each one.
Asia → London → New York cover the trading day; the 16:30–09:00 gap (NY close, 17:00 rollover, thin Sydney) is left out on purpose."""
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from fx.symbols import currencies

BAR_SEC = 300
SESSIONS = {
    "asia": {"name": "Asia (Tokio)", "tz": "Asia/Tokyo", "open": (9, 0), "until": (12, 0), "flat": (15, 0), "currencies": {"JPY", "AUD", "NZD", "XAU"}},
    "london": {"name": "Londres", "tz": "Europe/London", "open": (8, 0), "until": (11, 30), "flat": (16, 0), "currencies": {"EUR", "GBP", "CHF", "XAU", "XAG"}},
    "newyork": {"name": "Nueva York", "tz": "America/New_York", "open": (9, 30), "until": (12, 30), "flat": (16, 30), "currencies": {"USD", "CAD", "XAU", "XAG"}},
}
SESSION_IDS = list(SESSIONS)


def bounds(sid: str, day) -> tuple:
    """(open, entries until, flat by) as unix seconds for the session-local calendar day `day`."""
    s, tz = SESSIONS[sid], ZoneInfo(SESSIONS[sid]["tz"])
    mk = lambda hm: int(datetime(day.year, day.month, day.day, *hm, tzinfo=tz).timestamp())  # noqa: E731
    return mk(s["open"]), mk(s["until"]), mk(s["flat"])


def local_day(sid: str, ts: float):
    return datetime.fromtimestamp(ts, ZoneInfo(SESSIONS[sid]["tz"])).date()


def current(sid: str, now: float) -> tuple | None:
    """Bounds of today's session while it runs (open ≤ now < flat, Monday–Friday local), else None."""
    day = local_day(sid, now)
    if day.weekday() >= 5:
        return None
    b = bounds(sid, day)
    return b if b[0] <= now < b[2] else None


def active(now: float, allowed=None) -> list:
    return [(sid, b) for sid in SESSION_IDS if (not allowed or sid in allowed) and (b := current(sid, now))]


def pairs_for(sid: str, symbols: list) -> list:
    cur = SESSIONS[sid]["currencies"]
    return [s for s in symbols if set(currencies(s)) & cur]


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def schedule(now: float = None) -> list:
    """Today's (or the next weekday's) sessions in UTC, for the panel."""
    now = now or datetime.now(timezone.utc).timestamp()
    out = []
    for sid, s in SESSIONS.items():
        day = local_day(sid, now)
        while day.weekday() >= 5 or bounds(sid, day)[2] <= now:
            day += timedelta(days=1)
        o, u, f = bounds(sid, day)
        out.append({"id": sid, "name": s["name"], "open": iso(o), "until": iso(u), "flat": iso(f), "active": o <= now < f,
                    "currencies": sorted(s["currencies"]), "local": f"{s['open'][0]:02d}:{s['open'][1]:02d}–{s['flat'][0]:02d}:{s['flat'][1]:02d} {s['tz'].split('/')[-1].replace('_', ' ')}"})
    return out
