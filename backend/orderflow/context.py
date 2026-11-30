"""Order Flow bot · context next to every signal: Deribit gamma exposure, CFTC institutions (COT · TFF), red news calendar and order-book walls."""
import math, time, logging
from datetime import datetime, timezone, timedelta
import httpx
import trade_guard

logger = logging.getLogger("orderflow")
DERIBIT = "https://www.deribit.com/api/v2/public/get_book_summary_by_currency"
CFTC = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
COT_MARKET = {"ETHUSDT": "ETHER CASH SETTLED - CHICAGO MERCANTILE EXCHANGE", "SOLUSDT": "SOL - CHICAGO MERCANTILE EXCHANGE"}
GAMMA_CCY = {"ETHUSDT": ("ETH", "ETH-"), "SOLUSDT": ("USDC", "SOL_USDC-")}
_cache = {}


async def _cached(key: str, ttl: int, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        val = await fn()
    except Exception as e:
        logger.warning(f"orderflow context {key}: {e}")
        val = hit[1] if hit else {"error": str(e)[:160]}
    _cache[key] = (time.time(), val)
    return val


def _gamma(S, K, T, iv):
    if T <= 0 or iv <= 0 or S <= 0:
        return 0.0
    d1 = (math.log(S / K) + 0.5 * iv * iv * T) / (iv * math.sqrt(T))
    return math.exp(-0.5 * d1 * d1) / math.sqrt(2 * math.pi) / (S * iv * math.sqrt(T))


async def gamma(sym: str) -> dict:
    """Net dealer gamma (calls +, puts −) per strike for expiries ≤ 45 days, in USD per 1 % move; zero-gamma flip, call wall and put wall."""
    async def fetch():
        ccy, prefix = GAMMA_CCY[sym]
        async with httpx.AsyncClient(timeout=20) as c:
            rows = (await c.get(DERIBIT, params={"currency": ccy, "kind": "option"})).json()["result"]
        now = datetime.now(timezone.utc)
        by, spot, opts = {}, None, []
        for r in rows:
            name = r["instrument_name"]
            if not name.startswith(prefix) or not r.get("open_interest") or not r.get("mark_iv"):
                continue
            _, exp, k, cp = name.split("-")
            expiry = datetime.strptime(exp, "%d%b%y").replace(hour=8, tzinfo=timezone.utc)
            if not now < expiry <= now + timedelta(days=45):
                continue
            S, K = float(r["underlying_price"]), float(k)
            spot = spot or float(r.get("estimated_delivery_price") or S)
            T, iv, sgn = (expiry - now).total_seconds() / 31_557_600, r["mark_iv"] / 100, 1 if cp == "C" else -1
            g = _gamma(S, K, T, iv) * r["open_interest"] * S * S * 0.01
            by[K] = by.get(K, 0.0) + sgn * g
            opts.append((K, T, iv, r["open_interest"], sgn))
        if not by:
            return {"error": "sin opciones con interés abierto en Deribit"}
        strikes = sorted(by)
        total = lambda S: sum(sgn * _gamma(S, K, T, iv) * oi * S * S * 0.01 for K, T, iv, oi, sgn in opts)  # noqa: E731
        grid = [spot * (0.8 + 0.01 * i) for i in range(41)]
        vals = [total(S) for S in grid]
        cross = [grid[i] for i in range(1, len(grid)) if (vals[i - 1] < 0) != (vals[i] < 0)]
        flip = round(min(cross, key=lambda x: abs(x - spot)), 2) if cross else None
        near = [k for k in strikes if spot * 0.8 <= k <= spot * 1.2]
        return {"spot": spot, "net_gex": round(sum(by.values())), "flip": flip, "call_wall": max(near or strikes, key=lambda k: by[k]),
                "put_wall": min(near or strikes, key=lambda k: by[k]), "regime": "positiva (frena los movimientos)" if sum(by.values()) > 0 else "negativa (acelera los movimientos)",
                "strikes": [{"strike": k, "gex": round(by[k])} for k in near], "source": "Deribit", "at": now.isoformat()}
    return await _cached(f"gamma:{sym}", 600, fetch)


async def cot(sym: str) -> dict:
    """CFTC Traders in Financial Futures (CME): net contracts of dealers, asset managers and leveraged funds, last 8 weeks."""
    async def fetch():
        q = {"$where": f"market_and_exchange_names='{COT_MARKET[sym]}'", "$order": "report_date_as_yyyy_mm_dd DESC", "$limit": "8",
             "$select": "report_date_as_yyyy_mm_dd,open_interest_all,dealer_positions_long_all,dealer_positions_short_all,asset_mgr_positions_long,"
                        "asset_mgr_positions_short,lev_money_positions_long,lev_money_positions_short"}
        async with httpx.AsyncClient(timeout=20) as c:
            rows = (await c.get(CFTC, params=q)).json()
        n = lambda r, a, b: int(float(r.get(a, 0))) - int(float(r.get(b, 0)))  # noqa: E731
        weeks = [{"date": r["report_date_as_yyyy_mm_dd"][:10], "oi": int(float(r["open_interest_all"])), "dealers": n(r, "dealer_positions_long_all", "dealer_positions_short_all"),
                  "asset_managers": n(r, "asset_mgr_positions_long", "asset_mgr_positions_short"), "leveraged": n(r, "lev_money_positions_long", "lev_money_positions_short")} for r in rows]
        if not weeks:
            return {"error": "sin informe COT"}
        w0, w1 = weeks[0], weeks[1] if len(weeks) > 1 else weeks[0]
        return {"market": COT_MARKET[sym], "latest": w0, "change": {k: w0[k] - w1[k] for k in ("dealers", "asset_managers", "leveraged")}, "weeks": weeks, "source": "CFTC"}
    return await _cached(f"cot:{sym}", 6 * 3600, fetch)


def calendar(sym: str) -> dict:
    st = trade_guard.status("crypto", [sym])
    now = datetime.now(timezone.utc)
    up = [{k: e.get(k) for k in ("title", "country", "time", "state", "ny_time")} for e in st["events"]
          if e["state"] != "PASADO" and sym in e["affected"] and datetime.fromisoformat(e["time"]) <= now + timedelta(hours=48)]
    return {"blocked": st["blocked"].get(sym), "upcoming": up[:8], "before_min": st["before_min"], "after_min": st["after_min"]}


def walls(state) -> dict:
    """Biggest resting bid / ask clusters (USD) within ±3 % of the last order-book sample, and the ±1 % bid/ask balance."""
    if not state.heat:
        return {"error": "sin libro de órdenes todavía"}
    s = state.heat[-1]
    mid, cells = s["mid"], s["cells"]
    bids = sorted([c for c in cells if c[0] <= mid and c[1]], key=lambda c: -c[1])[:3]
    asks = sorted([c for c in cells if c[0] >= mid and c[2]], key=lambda c: -c[2])[:3]
    nb = sum(c[1] for c in cells if mid * 0.99 <= c[0] <= mid)
    na = sum(c[2] for c in cells if mid <= c[0] <= mid * 1.01)
    return {"mid": mid, "bid_walls": [{"price": c[0], "usd": c[1]} for c in bids], "ask_walls": [{"price": c[0], "usd": c[2]} for c in asks],
            "balance_1pct": round(nb / (nb + na), 3) if nb + na else None, "at": s["t"]}


async def full(sym: str, state) -> dict:
    return {"gamma": await gamma(sym), "cot": await cot(sym), "calendar": calendar(sym), "book": walls(state)}
