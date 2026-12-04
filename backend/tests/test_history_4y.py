"""4-year backtest history: Mongo month cache, incremental download, resume after an interruption, Dukascopy parsing, background jobs."""
import asyncio
import time

import pytest

import history


class _Cur:
    def __init__(self, docs):
        self.docs = docs

    def __aiter__(self):
        self.it = iter(self.docs)
        return self

    async def __anext__(self):
        try:
            return next(self.it)
        except StopIteration:
            raise StopAsyncIteration


class _Coll:
    def __init__(self):
        self.docs = {}

    def find(self, q):
        return _Cur([d for d in self.docs.values() if d["key"] == q["key"]])

    async def update_one(self, q, u, upsert=False):
        self.docs[q["_id"]] = {"_id": q["_id"], **u["$set"]}


class _DB:
    def __init__(self):
        self.hist_candles = _Coll()


H = 3_600_000


def _fake_pages(monkeypatch, fail_at=None):
    calls = []
    now = int(time.time() * 1000) // H * H
    start = now - history.YEARS * 365 * 86_400_000

    async def page(client, market, source, symbol, tf, end):
        calls.append(end)
        if fail_at is not None and len(calls) == fail_at:
            raise RuntimeError("429 Too Many Requests")
        hi = (end - 1) // H * H
        rows = [[t, 1.0, 1.1, 0.9, 1.0, 1.0] for t in range(max(hi - 999 * H, start - 10 * H), hi + 1, H) if t < end]
        return rows
    monkeypatch.setattr(history, "_page", page)
    return calls, now, start


def test_full_download_then_incremental(monkeypatch):
    db = _DB()
    calls, now, start = _fake_pages(monkeypatch)
    rows = asyncio.run(history.load(db, "duka", "EURUSD", "1h"))
    assert rows[0][0] >= start and rows[-1][0] <= now and len(rows) > 34_000
    assert all(b[0] - a[0] == H for a, b in zip(rows, rows[1:]))
    n_first = len(calls)
    assert n_first >= 35 and db.hist_candles.docs  # stored by month
    calls.clear()
    again = asyncio.run(history.load(db, "duka", "EURUSD", "1h"))
    assert len(calls) <= 2 and len(again) >= len(rows) - 1  # only the newest part is re-downloaded


def test_interrupted_download_keeps_data_and_resumes(monkeypatch):
    db = _DB()
    calls, now, start = _fake_pages(monkeypatch, fail_at=4)
    msgs = []
    rows = asyncio.run(history.load(db, "crypto", "BTCUSDT", "1h", None, msgs.append))
    assert 2_000 < len(rows) < 4_000 and "interrumpida" in msgs[-1]
    _fake_pages(monkeypatch)
    rows = asyncio.run(history.load(db, "crypto", "BTCUSDT", "1h"))
    assert rows[0][0] < start + 2 * H and len(rows) > 34_000


def test_duka_page_parsing(monkeypatch):
    class R:
        text = "_cb([[1700003600000,1.1,1.2,1.0,1.15,10.5],[1700000000000,1.0,1.1,0.9,1.05,3.0]]);"

        def raise_for_status(self):
            pass

    class C:
        async def get(self, url, params=None, headers=None):
            assert params["instrument"] == "XAU/USD" and params["interval"] == "5MIN" and params["time_direction"] == "P"
            return R()
    rows = asyncio.run(history._duka_page(C(), "XAUUSD", "5m", 1700007200000))
    assert rows == [[1700000000000, 1.0, 1.1, 0.9, 1.05, 3.0], [1700003600000, 1.1, 1.2, 1.0, 1.15, 10.5]]


def test_job_runner_and_thin_curve():
    async def main():
        async def fn(progress):
            progress("descargando")
            await asyncio.sleep(0.05)
            return history.thin_curve({"equity_curve": [{"i": i} for i in range(10_000)]}, 100)
        j = history.start_job(fn)
        await asyncio.sleep(0.01)
        assert history.JOBS[j["job_id"]]["status"] == "running"
        await asyncio.sleep(0.1)
        done = history.JOBS[j["job_id"]]
        assert done["status"] == "done" and len(done["result"]["equity_curve"]) == 101

        async def bad(progress):
            raise ValueError("sin datos")
        b = history.start_job(bad)
        await asyncio.sleep(0.05)
        assert history.JOBS[b["job_id"]]["status"] == "error" and "sin datos" in history.JOBS[b["job_id"]]["error"]
    asyncio.run(main())
