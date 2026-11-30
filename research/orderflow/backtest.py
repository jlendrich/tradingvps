"""Order-flow research · step 2: backtest of 6 order-flow setups on 15m bars built from real Bybit trades (costs: taker 0.055 % + 0.01 % slippage per side)."""
import glob, json, sys
import numpy as np
import pandas as pd

FEAT = "/root/of_feat"
import os
COST = float(os.environ.get("COST", 2 * (0.00055 + 0.0001)))
MAX_HOLD = int(os.environ.get("HOLD", 32))
MIN_RISK = float(os.environ.get("MINRISK", 0.0015))
TF = int(os.environ.get("TF", 900))
OUTF = os.environ.get("OUT", "/app/research/orderflow/results.json")


def load(sym):
    rows, fps, prof = [], [], {}
    for p in sorted(glob.glob(f"{FEAT}/{sym}_*.npz")):
        z = np.load(p)
        rows.append(pd.DataFrame(z["m"], index=z["t"], columns=["o", "h", "l", "c", "buy", "sell", "bigb", "bigs", "qv", "n"]))
        fps.append(pd.DataFrame(z["fp"], index=z["fp_t"], columns=["stb", "sts", "poc"]))
        day = p.rsplit("_", 1)[1][:10]
        lv, v, step = z["vp_lv"], z["vp_v"], float(z["vp_step"])
        o = np.argsort(lv); lv, v = lv[o], v[o]
        i = int(np.argmax(v)); lo = hi = i; tot = v.sum(); acc = v[i]
        while acc < 0.7 * tot:
            up = v[hi + 1] if hi + 1 < len(v) else -1
            dn = v[lo - 1] if lo > 0 else -1
            if up >= dn: hi += 1; acc += up
            else: lo -= 1; acc += dn
        prof[day] = (lv[i] * step, lv[hi] * step, lv[lo] * step)
    m = pd.concat(rows).sort_index(); m = m[~m.index.duplicated()]
    fp = pd.concat(fps).sort_index()
    m["vw"] = (m.h + m.l + m.c) / 3 * (m.buy + m.sell)
    g = m.groupby(m.index // TF * TF)
    b = pd.DataFrame({"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last(), "buy": g.buy.sum(), "sell": g.sell.sum(),
                      "bigb": g.bigb.sum(), "bigs": g.bigs.sum(), "qv": g.qv.sum(), "vw": g.vw.sum()}).join(fp if TF == 900 else fp.groupby(fp.index // TF * TF).agg({"stb": "max", "sts": "max", "poc": "last"}), how="left").fillna({"stb": 0, "sts": 0})
    b["vol"] = b.buy + b.sell
    b["delta"] = b.buy - b.sell
    b["day"] = pd.to_datetime(b.index, unit="s").strftime("%Y-%m-%d")
    b["vwap"] = b.groupby("day").vw.cumsum() / b.groupby("day").vol.cumsum()
    b["cvd"] = b.delta.cumsum()
    b["cvd_d"] = b.groupby("day").delta.cumsum()
    tr = np.maximum(b.h - b.l, np.maximum((b.h - b.c.shift()).abs(), (b.l - b.c.shift()).abs()))
    b["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    b["ema"] = b.c.ewm(span=200, adjust=False).mean()
    days = sorted(prof)
    prev = {d: prof[days[k - 1]] for k, d in enumerate(days) if k}
    hl = b.groupby("day").agg(dh=("h", "max"), dl=("l", "min"))
    pdh = {d: (hl.loc[days[k - 1], "dh"], hl.loc[days[k - 1], "dl"]) for k, d in enumerate(days) if k and days[k - 1] in hl.index}
    b["poc"], b["vah"], b["val"] = zip(*[prev.get(d, (np.nan,) * 3) for d in b.day])
    b["pdh"], b["pdl"] = zip(*[pdh.get(d, (np.nan,) * 2) for d in b.day])
    return b.dropna(subset=["atr"])


def signals(b, trend):
    up, dn = (b.c > b.ema, b.c < b.ema) if trend else (True, True)
    rng = (b.h - b.l).replace(0, np.nan)
    pos = (b.c - b.l) / rng
    big = (b.bigb - b.bigs) / b.qv.replace(0, np.nan)
    lowest, highest = b.l.rolling(32).min(), b.h.rolling(32).max()
    cvd_at_low = b.cvd.rolling(32).apply(lambda x: x[:-4].min(), raw=True)
    cvd_at_high = b.cvd.rolling(32).apply(lambda x: x[:-4].max(), raw=True)
    S = {
        "vwap_reclaim": ((b.c.shift() < b.vwap.shift()) & (b.c > b.vwap) & (b.delta > 0) & (b.cvd_d > b.cvd_d.shift(4)) & up,
                         (b.c.shift() > b.vwap.shift()) & (b.c < b.vwap) & (b.delta < 0) & (b.cvd_d < b.cvd_d.shift(4)) & dn),
        "value_absorption": ((b.l <= b.val) & (b.c > b.val) & (b.delta < 0) & (pos > 0.5) & up,
                             (b.h >= b.vah) & (b.c < b.vah) & (b.delta > 0) & (pos < 0.5) & dn),
        "cvd_divergence": ((b.l <= lowest) & (b.cvd > cvd_at_low) & (b.delta > 0) & up,
                           (b.h >= highest) & (b.cvd < cvd_at_high) & (b.delta < 0) & dn),
        "div_at_value": ((b.l <= lowest) & (b.cvd > cvd_at_low) & (b.delta > 0) & (b.l <= b.val + 0.25 * b.atr) & up,
                         (b.h >= highest) & (b.cvd < cvd_at_high) & (b.delta < 0) & (b.h >= b.vah - 0.25 * b.atr) & dn),
        "stacked_imbalance": ((b.stb >= 3) & (pos > 0.7) & (b.c > b.vwap) & up, (b.sts >= 3) & (pos < 0.3) & (b.c < b.vwap) & dn),
        "big_trades": ((big > 0.25) & (b.delta > 0) & (b.c > b.vwap) & up, (big < -0.25) & (b.delta < 0) & (b.c < b.vwap) & dn),
        "failed_auction": ((b.l < b.pdl) & (b.c > b.pdl) & (b.delta > 0) & up, (b.h > b.pdh) & (b.c < b.pdh) & (b.delta < 0) & dn),
    }
    return {k: (pd.Series(l, index=b.index).fillna(False).values, pd.Series(s, index=b.index).fillna(False).values) for k, (l, s) in S.items()}


def simulate(b, sig_l, sig_s, R):
    o, h, l, c, atr = b.o.values, b.h.values, b.l.values, b.c.values, b.atr.values
    trades, i, n = [], 0, len(b)
    while i < n - 2:
        side = 1 if sig_l[i] else -1 if sig_s[i] else 0
        if not side:
            i += 1; continue
        e = o[i + 1]
        stop = (l[i] - 0.2 * atr[i]) if side == 1 else (h[i] + 0.2 * atr[i])
        risk = (e - stop) * side
        if risk < max(0.3 * atr[i], MIN_RISK * e) or risk > 3 * atr[i]:
            i += 1; continue
        tp = e + side * R * risk
        r = None
        for j in range(i + 1, min(n, i + 1 + MAX_HOLD)):
            if (l[j] <= stop) if side == 1 else (h[j] >= stop):
                r = -1.0; break
            if (h[j] >= tp) if side == 1 else (l[j] <= tp):
                r = R; break
        if r is None:
            r = (c[j] - e) * side / risk
        trades.append((int(b.index[i]), side, r - COST * e / risk))
        i = j + 1
    return trades


def stats(tr):
    if not tr:
        return {"n": 0}
    r = np.array([t[2] for t in tr])
    eq = np.cumsum(r)
    pf = r[r > 0].sum() / max(-r[r < 0].sum(), 1e-9)
    return {"n": len(r), "win": round(float((r > 0).mean()), 3), "avg_r": round(float(r.mean()), 3), "pf": round(float(pf), 2),
            "dd_r": round(float((np.maximum.accumulate(eq) - eq).max()), 2), "total_r": round(float(eq[-1]), 1)}


if __name__ == "__main__":
    out = []
    for sym in ["BTCUSDT", "ETHUSDT", "SOLUSDT"]:
        b = load(sym)
        cut = b.index[int(len(b) * 2 / 3)]
        for trend in (True, False):
            sg = signals(b, trend)
            for name, (sl, ss) in sg.items():
                for R in (1.5, 2.0, 3.0):
                    tr = simulate(b, sl, ss, R)
                    out.append({"symbol": sym, "setup": name, "trend": trend, "R": R, "all": stats(tr),
                                "is": stats([t for t in tr if t[0] < cut]), "oos": stats([t for t in tr if t[0] >= cut]),
                                "long": stats([t for t in tr if t[1] == 1]), "short": stats([t for t in tr if t[1] == -1])})
        print(sym, len(b), "bars", flush=True)
    json.dump(out, open(OUTF, "w"), indent=1)
    good = [x for x in out if x["all"]["n"] >= 30 and x["is"].get("avg_r", -1) > 0 and x["oos"].get("avg_r", -1) > 0]
    for x in sorted(good, key=lambda x: -x["all"]["avg_r"]):
        print(x["symbol"], x["setup"], "trend" if x["trend"] else "free", x["R"], x["all"], "IS", x["is"]["avg_r"], "OOS", x["oos"]["avg_r"], x["oos"]["n"])
