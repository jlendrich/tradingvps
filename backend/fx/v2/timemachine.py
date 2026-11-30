"""Hotforex V2 · Time Machine (adapted from day-trader-skill/trader-timemachine).

Before any order: (1) 10,000 replays of the rest of the session, each 5m candle drawn at random from the pair's own candles at the same
time of the session (± 2 candles) over the last ~60 days — only from the sessions where the same breakout fired on the same side when there
are at least 8 of them (conditioned pool), every complete session otherwise — and scaled to the current price (stop checked before the target, a candle that
touches both counts as the stop, a gap through the stop counts as −1 R); (2) the same rule re-run on every one of those past sessions.
Strict gate: among the replays that hit one side, the target must come first at least `edge_min` points above break-even (1 / (1 + R)),
the replays' average R (net of spread) must be positive and, with enough real fires, the history must not be a loser either."""
import time
import numpy as np
from datetime import datetime, timezone
from fx.v2 import setups
from fx.v2.sessions import bounds, local_day, BAR_SEC

SEED, WINDOW = 19, 2
MIN_DAYS, MIN_RESOLVED, MIN_HISTORY = 15, 200, 8
BANDS = (5, 25, 50, 75, 95)


def session_days(bars: setups.Bars, sid: str, before_ts: int) -> list:
    """Complete past sessions (≥ 90 % of their 5m candles) before the day of `before_ts`: (day, open, until, flat, i0, i1)."""
    today = local_day(sid, before_ts)
    seen, out = set(), []
    for t in bars.ts[:: 12]:
        d = local_day(sid, int(t))
        if d in seen or d >= today or d.weekday() >= 5:
            continue
        seen.add(d)
        o, u, f = bounds(sid, d)
        i0, i1 = bars.window(o, f)
        if i1 - i0 >= 0.9 * (f - o) / BAR_SEC:
            out.append((d, o, u, f, i0, i1))
    return out


def _ratios(bars: setups.Bars) -> np.ndarray:
    pc = np.r_[bars.o[:1], bars.c[:-1]]
    return np.stack([bars.o / pc, bars.h / pc, bars.l / pc, bars.c / pc], axis=1)


def simulate(bars: setups.Bars, days: list, side: str, entry: float, stop: float, target: float, k0: int, k_end: int,
             replays: int, spread: float, seed: int = SEED) -> dict:
    """Monte Carlo of session offsets k0 … k_end-1 (5m candles since the session open)."""
    rat = _ratios(bars)
    idx = np.concatenate([np.arange(i0, i1) for *_, i0, i1 in days]) if days else np.array([], int)
    off = np.concatenate([(bars.ts[i0:i1] - o) // BAR_SEC for _, o, _, _, i0, i1 in days]) if days else np.array([], int)
    rng = np.random.default_rng(seed)
    long, risk = side == "long", abs(entry - stop)
    rt = abs(target - entry) / risk
    px = np.full(replays, entry)
    status = np.zeros(replays, np.int8)
    bands = []
    for k in range(k0, k_end):
        cand = idx[(off >= k - WINDOW) & (off <= k + WINDOW)]
        if not len(cand):
            continue
        r = rat[rng.choice(cand, replays)]
        hi, lo, cl = px * r[:, 1], px * r[:, 2], px * r[:, 3]
        live = status == 0
        hit_stop = live & ((lo <= stop) if long else (hi >= stop))
        hit_tgt = live & ~hit_stop & ((hi >= target) if long else (lo <= target))
        status[hit_stop], status[hit_tgt] = -1, 1
        px = cl
        bands.append([round(float(v), 6) for v in np.percentile(px, BANDS)])
    d = 1 if long else -1
    r_out = np.where(status == 1, rt, np.where(status == -1, -1.0, d * (px - entry) / risk)) - spread / risk
    n = replays
    t, s = int((status == 1).sum()), int((status == -1).sum())
    green = int(((status == 1) | ((status == 0) & (d * (px - entry) > 0))).sum())
    pct = np.percentile(px, (5, 50, 95))
    return {"replays": n, "steps": len(bands), "target": t, "stop": s, "neither": n - t - s, "p_target": t / n, "p_stop": s / n, "p_neither": (n - t - s) / n,
            "p_green": green / n, "resolved_target": t / (t + s) if t + s else 0.0, "resolved": t + s, "avg_r": float(r_out.mean()),
            "close_p5": float(pct[0]), "close_median": float(pct[1]), "close_p95": float(pct[2]), "bands": bands}


def _real(bars: setups.Bars, i: int, i1: int, side: str, p: dict) -> tuple:
    """Plays one real fire candle by candle after the trigger: ('target' | 'stop' | 'neither', R before costs)."""
    long, risk = side == "long", p["risk"]
    for j in range(i + 1, i1):
        if (bars.l[j] <= p["sl"]) if long else (bars.h[j] >= p["sl"]):
            return "stop", -1.0
        if (bars.h[j] >= p["tp"]) if long else (bars.l[j] <= p["tp"]):
            return "target", abs(p["tp"] - p["entry"]) / risk
    last = float(bars.c[i1 - 1]) if i1 > i + 1 else p["entry"]
    return "neither", (last - p["entry"]) / risk * (1 if long else -1)


def history(bars: setups.Bars, days: list, setup: str, sid: str, side: str, or_bars: int, target_r: float, spread: float, digits: int, trend: bool) -> dict:
    """The same rule (levels, trigger, filters, stop, target, flat-by) on every past session; only fires on the same side count."""
    rows, other = [], 0
    for d, o, u, f, i0, i1 in days:
        res = setups.rule(bars, setup, sid, d, or_bars, target_r, spread, digits, bars.trend_at if trend else None)
        if res["state"] != "triggered":
            continue
        if res["side"] != side:
            other += 1
            continue
        out, r = _real(bars, res["index"], i1, side, res["plan"])
        rows.append({"day": d.isoformat(), "outcome": out, "r": round(r - spread / res["plan"]["risk"], 3)})
    t = sum(x["outcome"] == "target" for x in rows)
    s = sum(x["outcome"] == "stop" for x in rows)
    return {"sessions": len(days), "fired": len(rows), "fired_other_side": other, "target": t, "stop": s, "neither": len(rows) - t - s,
            "avg_r": round(float(np.mean([x["r"] for x in rows])), 3) if rows else None, "resolved_target": t / (t + s) if t + s else None, "rows": rows[-60:], "all_days": rows}


def verdict(mc: dict, hist: dict, target_r: float, edge_min: float, days: int) -> dict:
    be = 1 / (1 + target_r)
    edge = (mc["resolved_target"] - be) * 100
    lean = "objetivo" if edge > 0 else "stop"
    a = abs(edge)
    label = (("Cerca de una moneda al aire" if target_r == 1 else "Cerca del equilibrio") if a < 5
             else f"Se inclina hacia el {lean}" if a < 15 else f"Claramente a favor del {lean}")
    why = None
    if days < MIN_DAYS:
        why = f"solo {days} sesiones completas en el historial (mín. {MIN_DAYS})"
    elif mc["resolved"] < MIN_RESOLVED:
        why = f"solo {mc['resolved']} simulaciones tocaron stop u objetivo (mín. {MIN_RESOLVED})"
    elif edge < edge_min:
        why = f"ventaja {edge:+.1f} puntos sobre el equilibrio ({be:.0%}); se exigen +{edge_min:g}"
    elif mc["avg_r"] <= 0:
        why = f"R medio de las simulaciones {mc['avg_r']:+.3f} (con spread) no es positivo"
    elif hist["fired"] >= MIN_HISTORY and (hist["avg_r"] is None or hist["avg_r"] <= 0):
        why = f"el historial real es perdedor: {hist['fired']} disparos, R medio {hist['avg_r']:+.3f}"
    elif hist["fired"] >= MIN_HISTORY and hist["resolved_target"] is not None and hist["resolved_target"] < be:
        why = f"en el historial real el objetivo llegó primero solo el {hist['resolved_target']:.0%} (equilibrio {be:.0%})"
    return {"pass": why is None, "label": label, "edge_pts": round(edge, 1), "breakeven": round(be, 4), "required": round(be + edge_min / 100, 4), "reason": why}


def run(rows: list, setup: str, sid: str, side: str, plan: dict, entry_ts: int, or_bars: int, target_r: float, spread: float, digits: int,
        trend: bool, edge_min: float, replays: int, seed: int = SEED) -> dict:
    """Full Time Machine for one live trigger: pool, replays, history, verdict. `entry_ts` = close time of the trigger candle."""
    t0 = time.time()
    bars = setups.Bars(rows)
    days = session_days(bars, sid, entry_ts)
    o, _, f = bounds(sid, local_day(sid, entry_ts))
    k0, k_end = (entry_ts - o) // BAR_SEC, (f - o) // BAR_SEC
    hist = history(bars, days, setup, sid, side, or_bars, target_r, spread, digits, trend)
    fired = {x["day"] for x in hist.pop("all_days")}
    cond = [d for d in days if d[0].isoformat() in fired]
    pool = cond if len(cond) >= MIN_HISTORY else days
    mc = simulate(bars, pool, side, plan["entry"], plan["sl"], plan["tp"], k0, k_end, replays, spread, seed)
    v = verdict(mc, hist, target_r, edge_min, len(days))
    return {"mc": mc, "history": hist, "verdict": v, "seed": seed, "pool_days": len(pool), "pool": "conditioned" if pool is cond else "all", "until": datetime.fromtimestamp(f, timezone.utc).isoformat(), "ms": int((time.time() - t0) * 1000)}


def summary(res: dict) -> str:
    mc, h, v = res["mc"], res["history"], res["verdict"]
    hist = (f"Historial: {h['fired']} disparos en {h['sessions']} sesiones · {h['target']} objetivo, {h['stop']} stop, {h['neither']} sin tocar · R medio {h['avg_r']:+.3f}"
            if h["fired"] else f"Historial: la regla no disparó en este lado en {h['sessions']} sesiones")
    pool = "sesiones con la misma ruptura" if res.get("pool") == "conditioned" else "todas las sesiones"
    n = f"{mc['replays']:,}".replace(",", ".")
    return (f"{n} simulaciones sobre {res['pool_days']} {pool} (semilla {res['seed']}): objetivo primero {mc['p_target']:.1%} · stop primero {mc['p_stop']:.1%} · "
            f"sin tocar {mc['p_neither']:.1%} · R medio {mc['avg_r']:+.3f}. {hist}. {v['label']}: objetivo primero {mc['resolved_target']:.1%} "
            f"de los casos resueltos (equilibrio {v['breakeven']:.0%}, ventaja {v['edge_pts']:+.1f} pts).")
