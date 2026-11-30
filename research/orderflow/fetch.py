"""Order-flow research · step 1: Bybit public trade archives → compact features per day (1m bars + 15m footprint imbalances + daily volume profile)."""
import sys, os, gzip, io, json, subprocess
from concurrent.futures import ProcessPoolExecutor
from datetime import date, timedelta
import numpy as np
import pandas as pd

OUT = "/root/of_feat"
BIG = {"BTCUSDT": 100_000, "ETHUSDT": 50_000, "SOLUSDT": 25_000}
IMB, STACK = 3.0, 3


def footprint_15m(df):
    """Per 15m bar: max run of stacked diagonal buy / sell imbalances (ask vol at p vs bid vol at p-1 tick, ratio ≥ 3)."""
    out = {}
    for b, g in df.groupby("b15"):
        tick = max(g["price"].iloc[0] * 0.0002, 1e-9)
        lv = (g["price"] / tick).round().astype(np.int64)
        buy = g["size"].where(g["buy"], 0).groupby(lv).sum()
        sell = g["size"].where(~g["buy"], 0).groupby(lv).sum()
        idx = np.arange(lv.min(), lv.max() + 1)
        a, s = buy.reindex(idx, fill_value=0).values, sell.reindex(idx, fill_value=0).values
        bi = (a[1:] >= IMB * np.maximum(s[:-1], 1e-12)) & (a[1:] > 0)
        si = (s[:-1] >= IMB * np.maximum(a[1:], 1e-12)) & (s[:-1] > 0)
        run = lambda m: max((len(x) for x in "".join("1" if v else "0" for v in m).split("0")), default=0)  # noqa: E731
        poc = (idx[np.argmax(a + s)]) * tick
        out[int(b)] = (run(bi), run(si), float(poc))
    return out


def one(args):
    sym, d = args
    path = f"{OUT}/{sym}_{d}.npz"
    if os.path.exists(path):
        return path
    url = f"https://public.bybit.com/trading/{sym}/{sym}{d}.csv.gz"
    raw = subprocess.run(["curl", "-s", "-m", "300", url], capture_output=True).stdout
    if len(raw) < 1000:
        return None
    df = pd.read_csv(io.BytesIO(gzip.decompress(raw)), usecols=["timestamp", "side", "size", "price", "foreignNotional"])
    df["buy"] = df["side"] == "Buy"
    df["t"] = (df["timestamp"] // 60 * 60).astype(np.int64)
    df["b15"] = df["t"] // 900 * 900
    big = df["foreignNotional"] >= BIG[sym]
    g = df.groupby("t")
    m = pd.DataFrame({"o": g["price"].first(), "h": g["price"].max(), "l": g["price"].min(), "c": g["price"].last(),
                      "buy": df["size"].where(df["buy"], 0).groupby(df["t"]).sum(), "sell": df["size"].where(~df["buy"], 0).groupby(df["t"]).sum(),
                      "bigb": df["foreignNotional"].where(big & df["buy"], 0).groupby(df["t"]).sum(),
                      "bigs": df["foreignNotional"].where(big & ~df["buy"], 0).groupby(df["t"]).sum(),
                      "qv": df["foreignNotional"].groupby(df["t"]).sum(), "n": g.size()})
    fp = footprint_15m(df)
    step = df["price"].iloc[0] * 0.0005
    vp = df["size"].groupby((df["price"] / step).round().astype(np.int64)).sum()
    np.savez_compressed(path, t=m.index.values, m=m.values, fp_t=np.array(list(fp)), fp=np.array(list(fp.values())), vp_lv=vp.index.values, vp_v=vp.values, vp_step=step)
    return path


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 60
    end = date(2026, 11, 28)
    jobs = [(s, (end - timedelta(days=k)).isoformat()) for s in BIG for k in range(1, days + 1)]
    with ProcessPoolExecutor(8) as ex:
        for p in ex.map(one, jobs):
            print(p, flush=True)
    print("DONE", flush=True)
