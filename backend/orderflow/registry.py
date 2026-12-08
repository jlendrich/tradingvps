"""Order Flow bot · validated setups and the weekly walk-forward on Bybit's public trade archives (last 90 days)."""
import gzip, io, os, glob, asyncio, logging
from datetime import date, timedelta, datetime, timezone
import httpx
import numpy as np
import pandas as pd
from orderflow import core

logger = logging.getLogger("orderflow")
CACHE = "/tmp/of_cache"
DAYS, OOS_DAYS, MIN_N = 90, 30, 30
# The 4 combos that were positive in-sample AND out-of-sample after costs in the 90-day study (research/orderflow/REPORT.md).
VALIDATED = [
    {"id": "ETH_vwap_reclaim", "symbol": "ETHUSDT", "setup": "vwap_reclaim", "R": 3.0, "min_risk": 0.006, "hold": 64, "maker": True},
    {"id": "SOL_vwap_reclaim", "symbol": "SOLUSDT", "setup": "vwap_reclaim", "R": 3.0, "min_risk": 0.006, "hold": 64, "maker": True},
    {"id": "SOL_div_at_value", "symbol": "SOLUSDT", "setup": "div_at_value", "R": 3.0, "min_risk": 0.004, "hold": 48, "maker": True},
    {"id": "SOL_cvd_divergence", "symbol": "SOLUSDT", "setup": "cvd_divergence", "R": 3.0, "min_risk": 0.004, "hold": 48, "maker": True},
]
STUDY = {  # 2026-08-30 → 2026-11-27 (all / in-sample / out-of-sample avg R after costs)
    "ETH_vwap_reclaim": {"n": 73, "avg_r": 0.249, "pf": 1.39, "dd_r": 7.3, "is": 0.165, "oos": 0.339},
    "SOL_vwap_reclaim": {"n": 94, "avg_r": 0.2, "pf": 1.29, "dd_r": 16.8, "is": 0.128, "oos": 0.322},
    "SOL_div_at_value": {"n": 70, "avg_r": 0.307, "pf": 1.44, "dd_r": 9.7, "is": 0.524, "oos": 0.064},
    "SOL_cvd_divergence": {"n": 93, "avg_r": 0.113, "pf": 1.15, "dd_r": 13.5, "is": 0.113, "oos": 0.112},
}
SETUP_NAMES = {"vwap_reclaim": "Recupera / pierde el VWAP con delta y CVD", "cvd_divergence": "Divergencia de CVD en extremo de 8 h",
               "div_at_value": "Divergencia de CVD en el borde del área de valor de ayer"}


def day_features(sym: str, raw: bytes) -> dict:
    """One day of trades → 1m bars, 15m footprint and the day's volume profile (same buckets as the live collector)."""
    df = pd.read_csv(io.BytesIO(gzip.decompress(raw)), usecols=["timestamp", "side", "size", "price", "foreignNotional"])
    df["buy"] = df["side"] == "Buy"
    df["t"] = (df["timestamp"] // 60 * 60).astype(np.int64)
    big = df["foreignNotional"] >= core.BIG[sym]
    g = df.groupby("t")
    m = pd.DataFrame({"o": g.price.first(), "h": g.price.max(), "l": g.price.min(), "c": g.price.last(),
                      "buy": df["size"].where(df.buy, 0).groupby(df.t).sum(), "sell": df["size"].where(~df.buy, 0).groupby(df.t).sum(),
                      "bigb": df.foreignNotional.where(big & df.buy, 0).groupby(df.t).sum(), "bigs": df.foreignNotional.where(big & ~df.buy, 0).groupby(df.t).sum(),
                      "qv": df.foreignNotional.groupby(df.t).sum(), "n": g.size()})
    fp = {}
    for b15, x in df.groupby(df.t // core.TF * core.TF):
        tick = x.price.iloc[0] * 0.0002
        lv = (x.price / tick).round().astype(np.int64)
        agg = pd.DataFrame({"b": x["size"].where(x.buy, 0), "s": x["size"].where(~x.buy, 0), "lv": lv}).groupby("lv")[["b", "s"]].sum()
        lev = {int(k): (float(bv), float(sv)) for k, bv, sv in zip(agg.index, agg.b, agg.s)}
        stb, sts, _ = core.stacked(lev)
        fp[int(b15)] = (stb, sts)
    step = df.price.iloc[0] * 0.0005
    hist = df["size"].groupby((df.price / step).round().astype(np.int64)).sum().to_dict()
    return {"m": m, "fp": pd.DataFrame(fp.values(), index=list(fp), columns=["stb", "sts"]), "profile": core.value_area(hist, step)}


async def _download(client: httpx.AsyncClient, sym: str, d: str) -> dict | None:
    path = f"{CACHE}/{sym}_{d}.pkl"
    if os.path.exists(path):
        return pd.read_pickle(path)
    r = await client.get(f"https://public.bybit.com/trading/{sym}/{sym}{d}.csv.gz", timeout=300)
    if r.status_code != 200:
        return None
    out = await asyncio.to_thread(day_features, sym, r.content)
    pd.to_pickle(out, path)
    return out


async def history(sym: str, days: int = DAYS) -> tuple:
    """(1m bars, 15m footprint, {day: profile}) of the last `days` complete UTC days."""
    os.makedirs(CACHE, exist_ok=True)
    end = datetime.now(timezone.utc).date()
    want = [(end - timedelta(days=k)).isoformat() for k in range(1, days + 1)]
    sem = asyncio.Semaphore(4)
    async with httpx.AsyncClient() as client:
        async def one(d):
            async with sem:
                try:
                    return d, await _download(client, sym, d)
                except Exception as e:
                    logger.warning(f"orderflow archive {sym} {d}: {e}")
                    return d, None
        got = [x for x in await asyncio.gather(*(one(d) for d in want)) if x[1]]
    oldest = (end - timedelta(days=DAYS)).isoformat()
    for p in glob.glob(f"{CACHE}/{sym}_*.pkl"):
        if p.rsplit("_", 1)[1][:10] < oldest:   # only days that fell out of the 90-day window
            os.remove(p)
    m = pd.concat([x["m"] for _, x in got]) if got else pd.DataFrame(columns=core.M1_COLS)
    fp = pd.concat([x["fp"] for _, x in got]) if got else pd.DataFrame(columns=["stb", "sts"])
    return m, fp, {d: x["profile"] for d, x in got}


async def walk_forward() -> list:
    """Re-test every validated combo on the last 90 days: enabled only if positive over the whole window AND over the last 30 days."""
    out, cache = [], {}
    for v in VALIDATED:
        if v["symbol"] not in cache:
            m, fp, prof = await history(v["symbol"])
            cache[v["symbol"]] = await asyncio.to_thread(core.build, m, fp, prof) if len(m) else None
        b = cache[v["symbol"]]
        if b is None or len(b) < 500:
            out.append({**v, "enabled": False, "reason": "sin historial suficiente", "all": {"n": 0}, "oos": {"n": 0}})
            continue
        sl, ss = (await asyncio.to_thread(core.signals, b))[v["setup"]]   # CPU-heavy: never on the event loop
        tr = await asyncio.to_thread(core.simulate, b, sl, ss, v["R"], v["min_risk"], v["hold"], v["maker"])
        cut = b.index[-1] - OOS_DAYS * 86400
        a, o = core.stats(tr), core.stats([t for t in tr if t[0] >= cut])
        ok = a["n"] >= MIN_N and (a["avg_r"] or 0) > 0 and (o["avg_r"] or 0) > 0
        why = None if ok else (f"solo {a['n']} operaciones (mín. {MIN_N})" if a["n"] < MIN_N else
                               f"R medio {a['avg_r']:+.3f} en 90 días" if (a["avg_r"] or 0) <= 0 else f"R medio {o['avg_r'] or 0:+.3f} en los últimos 30 días")
        out.append({**v, "enabled": ok, "reason": why, "all": a, "oos": o, "days": len(set(b.day)), "until": b.day.iloc[-1]})
    return out
