"""Order Flow bot · core maths shared by the live bot and the weekly walk-forward (same code as research/orderflow/backtest.py).
15m bars from real trades: buy / sell volume, delta, daily VWAP, CVD, big trades, footprint stacked imbalances, yesterday's volume profile
(POC / VAH / VAL 70 %) and the setups that survived the 90-day backtest after costs."""
import numpy as np
import pandas as pd

TF = 900
IMB = 3.0
BIG = {"BTCUSDT": 100_000, "ETHUSDT": 50_000, "SOLUSDT": 25_000}
TAKER, MAKER, SLIP = 0.00055, 0.0002, 0.0001
M1_COLS = ["o", "h", "l", "c", "buy", "sell", "bigb", "bigs", "qv", "n"]


def stacked(levels: dict) -> tuple:
    """levels {tick index: [buy, sell]} of one 15m bar → (max run of stacked diagonal buy imbalances, sell imbalances, POC tick)."""
    if not levels:
        return 0, 0, None
    lo, hi = min(levels), max(levels)
    idx = np.arange(lo, hi + 1)
    a = np.array([levels.get(i, (0, 0))[0] for i in idx], float)
    s = np.array([levels.get(i, (0, 0))[1] for i in idx], float)
    bi = (a[1:] >= IMB * np.maximum(s[:-1], 1e-12)) & (a[1:] > 0)
    si = (s[:-1] >= IMB * np.maximum(a[1:], 1e-12)) & (s[:-1] > 0)

    def run(m):
        best = cur = 0
        for v in m:
            cur = cur + 1 if v else 0
            best = max(best, cur)
        return best
    return run(bi), run(si), int(idx[np.argmax(a + s)])


def value_area(hist: dict, step: float) -> tuple:
    """hist {level: volume} → (POC, VAH, VAL) at 70 % of the volume."""
    lv = np.array(sorted(hist))
    v = np.array([hist[k] for k in lv], float)
    i = int(np.argmax(v))
    lo = hi = i
    acc, tot = v[i], v.sum()
    while acc < 0.7 * tot:
        up = v[hi + 1] if hi + 1 < len(v) else -1
        dn = v[lo - 1] if lo > 0 else -1
        if up >= dn:
            hi += 1
            acc += up
        else:
            lo -= 1
            acc += dn
    return lv[i] * step, lv[hi] * step, lv[lo] * step


def build(m: pd.DataFrame, fp: pd.DataFrame, prof: dict) -> pd.DataFrame:
    """m: 1m bars (index unix s, M1_COLS) · fp: 15m footprint (index unix s, stb/sts) · prof: {YYYY-MM-DD: (poc, vah, val)} of each day."""
    m = m.sort_index()
    m = m[~m.index.duplicated()]
    vw = (m.h + m.l + m.c) / 3 * (m.buy + m.sell)
    g = m.assign(vw=vw).groupby(m.index // TF * TF)
    b = pd.DataFrame({"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last(), "buy": g.buy.sum(), "sell": g.sell.sum(),
                      "bigb": g.bigb.sum(), "bigs": g.bigs.sum(), "qv": g.qv.sum(), "vw": g.vw.sum()})
    b = b.join(fp[["stb", "sts"]], how="left").fillna({"stb": 0, "sts": 0})
    b["vol"] = b.buy + b.sell
    b["delta"] = b.buy - b.sell
    b["day"] = pd.to_datetime(b.index, unit="s").strftime("%Y-%m-%d")
    b["vwap"] = b.groupby("day").vw.cumsum() / b.groupby("day").vol.cumsum().replace(0, np.nan)
    b["cvd"] = b.delta.cumsum()
    b["cvd_d"] = b.groupby("day").delta.cumsum()
    tr = np.maximum(b.h - b.l, np.maximum((b.h - b.c.shift()).abs(), (b.l - b.c.shift()).abs()))
    b["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    b["ema"] = b.c.ewm(span=200, adjust=False).mean()
    days = sorted(set(b.day) | set(prof))
    prev = {d: prof.get(days[k - 1]) for k, d in enumerate(days) if k}
    hl = b.groupby("day").agg(dh=("h", "max"), dl=("l", "min"))
    pdh = {d: (hl.loc[days[k - 1], "dh"], hl.loc[days[k - 1], "dl"]) for k, d in enumerate(days) if k and days[k - 1] in hl.index}
    nan3 = (np.nan,) * 3
    b["poc"], b["vah"], b["val"] = zip(*[prev.get(d) or nan3 for d in b.day])
    b["pdh"], b["pdl"] = zip(*[pdh.get(d, (np.nan,) * 2) for d in b.day])
    return b


def signals(b: pd.DataFrame) -> dict:
    """{setup: (long mask, short mask)} — the order-flow setups (no trend filter: the backtest winners trade both ways)."""
    rng = (b.h - b.l).replace(0, np.nan)
    pos = (b.c - b.l) / rng
    lowest, highest = b.l.rolling(32).min(), b.h.rolling(32).max()
    cvd_low = b.cvd.rolling(32).apply(lambda x: x[:-4].min(), raw=True)
    cvd_high = b.cvd.rolling(32).apply(lambda x: x[:-4].max(), raw=True)
    big = (b.bigb - b.bigs) / b.qv.replace(0, np.nan)
    S = {
        "vwap_reclaim": ((b.c.shift() < b.vwap.shift()) & (b.c > b.vwap) & (b.delta > 0) & (b.cvd_d > b.cvd_d.shift(4)),
                         (b.c.shift() > b.vwap.shift()) & (b.c < b.vwap) & (b.delta < 0) & (b.cvd_d < b.cvd_d.shift(4))),
        "cvd_divergence": ((b.l <= lowest) & (b.cvd > cvd_low) & (b.delta > 0), (b.h >= highest) & (b.cvd < cvd_high) & (b.delta < 0)),
        "div_at_value": ((b.l <= lowest) & (b.cvd > cvd_low) & (b.delta > 0) & (b.l <= b.val + 0.25 * b.atr),
                         (b.h >= highest) & (b.cvd < cvd_high) & (b.delta < 0) & (b.h >= b.vah - 0.25 * b.atr)),
        "value_absorption": ((b.l <= b.val) & (b.c > b.val) & (b.delta < 0) & (pos > 0.5), (b.h >= b.vah) & (b.c < b.vah) & (b.delta > 0) & (pos < 0.5)),
        "stacked_imbalance": ((b.stb >= 3) & (pos > 0.7) & (b.c > b.vwap), (b.sts >= 3) & (pos < 0.3) & (b.c < b.vwap)),
        "big_trades": ((big > 0.25) & (b.delta > 0) & (b.c > b.vwap), (big < -0.25) & (b.delta < 0) & (b.c < b.vwap)),
        "failed_auction": ((b.l < b.pdl) & (b.c > b.pdl) & (b.delta > 0), (b.h > b.pdh) & (b.c < b.pdh) & (b.delta < 0)),
    }
    return {k: (pd.Series(lg, index=b.index).fillna(False).astype(bool).values, pd.Series(sh, index=b.index).fillna(False).astype(bool).values)
            for k, (lg, sh) in S.items()}


def plan(side: int, entry: float, bar_h: float, bar_l: float, atr: float, R: float, min_risk: float) -> dict | None:
    """Stop 0.2 ATR beyond the signal candle, target R × risk; None when the stop is tighter than `min_risk` (costs) or wider than 3 ATR."""
    stop = bar_l - 0.2 * atr if side == 1 else bar_h + 0.2 * atr
    risk = (entry - stop) * side
    if risk < max(0.3 * atr, min_risk * entry) or risk > 3 * atr:
        return None
    return {"entry": entry, "sl": stop, "tp": entry + side * R * risk, "risk": risk}


def cost_r(entry: float, risk: float, outcome: str, maker_entry: bool) -> float:
    fee_in = MAKER if maker_entry else TAKER + SLIP
    fee_out = MAKER if outcome == "target" and maker_entry else TAKER + SLIP
    return (fee_in + fee_out) * entry / risk


def simulate(b: pd.DataFrame, sl: np.ndarray, ss: np.ndarray, R: float, min_risk: float, hold: int, maker: bool) -> list:
    """Entry at the next candle's open (≈ the limit at the signal close), stop before target on the same candle, exit at `hold` candles."""
    o, h, lo, c, atr = b.o.values, b.h.values, b.l.values, b.c.values, b.atr.values
    out, i, n = [], 0, len(b)
    while i < n - 2:
        side = 1 if sl[i] else -1 if ss[i] else 0
        p = plan(side, o[i + 1], h[i], lo[i], atr[i], R, min_risk) if side else None
        if not p:
            i += 1
            continue
        r, res, j = None, "time", i + 1
        for j in range(i + 1, min(n, i + 1 + hold)):
            if (lo[j] <= p["sl"]) if side == 1 else (h[j] >= p["sl"]):
                r, res = -1.0, "stop"
                break
            if (h[j] >= p["tp"]) if side == 1 else (lo[j] <= p["tp"]):
                r, res = R, "target"
                break
        if r is None:
            r = (c[j] - p["entry"]) * side / p["risk"]
        out.append((int(b.index[i]), side, r - cost_r(p["entry"], p["risk"], res, maker)))
        i = j + 1
    return out


def stats(tr: list) -> dict:
    if not tr:
        return {"n": 0, "avg_r": None}
    r = np.array([t[2] for t in tr])
    eq = np.cumsum(r)
    return {"n": int(len(r)), "win": round(float((r > 0).mean()), 3), "avg_r": round(float(r.mean()), 3),
            "pf": round(float(r[r > 0].sum() / max(-r[r < 0].sum(), 1e-9)), 2), "dd_r": round(float((np.maximum.accumulate(eq) - eq).max()), 2),
            "total_r": round(float(eq[-1]), 1)}
