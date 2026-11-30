"""Iter131 — Hotforex V2 Time Machine on real Yahoo 5m/60d data: reproducible (seed 19), sane outputs, history uses same rule."""
import asyncio
import time
import pytest
import httpx
from fx.v2 import setups, sessions, timemachine as tm
from fx.market import _normalize


def _rows(ticker="JPY=X"):
    r = httpx.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}", params={"interval": "5m", "range": "60d"},
                  headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
    if r.status_code != 200:
        pytest.skip(f"yahoo {r.status_code}")
    res = r.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    rows = [[t * 1000, o, h, l, c, v or 0] for t, o, h, l, c, v in zip(res["timestamp"], q["open"], q["high"], q["low"], q["close"], q["volume"]) if None not in (o, h, l, c)]
    return rows


@pytest.fixture(scope="module")
def rows():
    return _rows()


def test_real_run_reproducible(rows):
    bars = setups.Bars(rows)
    last = int(bars.ts[-1])
    # pick the most recent past asia-session trigger in the data and replay it
    days = tm.session_days(bars, "asia", last)
    assert len(days) >= 15, len(days)
    found = None
    for d, o, u, f, i0, i1 in reversed(days):
        r = setups.rule(bars, "orb", "asia", d, 3, 1.5, 0.012, 3, bars.trend_at)
        if r["state"] == "triggered":
            found = (d, r)
            break
    assert found, "no trigger in 60 days of asia sessions"
    d, r = found
    entry_ts = r["bar_ts"] + 300
    sub = [x for x in rows if x[0] // 1000 < entry_ts]   # data up to the trigger
    t0 = time.time()
    a = tm.run(sub, "orb", "asia", r["side"], r["plan"], entry_ts, 3, 1.5, 0.012, 3, True, 10, 10000)
    dt = time.time() - t0
    b = tm.run(sub, "orb", "asia", r["side"], r["plan"], entry_ts, 3, 1.5, 0.012, 3, True, 10, 10000)
    print("day", d, r["side"], "verdict", a["verdict"], "pool", a["pool"], a["pool_days"], "hist", {k: a["history"][k] for k in ("sessions", "fired", "target", "stop", "avg_r")}, f"{dt:.2f}s")
    print(tm.summary(a))
    assert a["mc"] == b["mc"] and a["verdict"] == b["verdict"]
    mc = a["mc"]
    assert mc["replays"] == 10000 and mc["target"] + mc["stop"] + mc["neither"] == 10000
    assert all(len(x) == 5 and x == sorted(x) for x in mc["bands"])
    assert a["history"]["sessions"] == len(tm.session_days(setups.Bars(sub), "asia", entry_ts))
    assert d.isoformat() not in {x["day"] for x in a["history"]["rows"]}   # no look-ahead: trigger day excluded
    assert dt < 20
