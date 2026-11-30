"""Order Flow bot · live feed: every trade (Bybit public websocket, Bitget as fallback) aggregated into 1m bars with buy/sell volume,
big trades, the 15m footprint and the day's volume profile; plus the 200-level order book sampled every 30 s for the liquidity heatmap."""
import asyncio, json, time, logging
from collections import deque
import httpx
import pandas as pd
import websockets
from orderflow import core

logger = logging.getLogger("orderflow")
BYBIT_WS = "wss://stream.bybit.com/v5/public/linear"
BITGET_WS = "wss://ws.bitget.com/v2/ws/public"
HEAT_EVERY, HEAT_KEEP, HEAT_SPAN = 30, 240, 0.03


class Book:
    def __init__(self):
        self.bids, self.asks = {}, {}

    def apply(self, data: dict, snapshot: bool):
        if snapshot:
            self.bids, self.asks = {}, {}
        for side, key in ((self.bids, "b"), (self.asks, "a")):
            for p, s in data.get(key, []):
                p, s = float(p), float(s)
                if s == 0:
                    side.pop(p, None)
                else:
                    side[p] = s

    def mid(self):
        return (max(self.bids) + min(self.asks)) / 2 if self.bids and self.asks else None


class SymbolState:
    def __init__(self, sym: str):
        self.sym = sym
        self.m1 = {}            # minute → [o,h,l,c,buy,sell,bigb,bigs,qv,n]
        self.exact = set()      # minutes built from live trades (not REST candles)
        self.levels = {}        # 15m bar → {tick: [buy, sell]}
        self.ticks = {}         # 15m bar → tick size
        self.fp = {}            # 15m bar → (stacked buy, stacked sell)
        self.hist = {}          # day → {level: volume}
        self.steps = {}         # day → profile bucket
        self.profiles = {}      # day → (poc, vah, val)
        self.book = Book()
        self.heat = deque(maxlen=HEAT_KEEP)
        self.tape = deque(maxlen=60)
        self.last = None
        self.hi = self.lo = None   # extremes since the engine's last fill check

    def add(self, ts: float, price: float, size: float, buy: bool):
        mnt = int(ts // 60 * 60)
        q = price * size
        b = self.m1.get(mnt)
        if b is None:
            b = self.m1[mnt] = [price, price, price, price, 0.0, 0.0, 0.0, 0.0, 0.0, 0]
            self.exact.add(mnt)
        b[1], b[2], b[3] = max(b[1], price), min(b[2], price), price
        b[4 if buy else 5] += size
        if q >= core.BIG[self.sym]:
            b[6 if buy else 7] += q
            self.tape.appendleft({"t": ts, "price": price, "size": size, "usd": round(q), "side": "buy" if buy else "sell"})
        b[8] += q
        b[9] += 1
        b15 = mnt // core.TF * core.TF
        if b15 in self.fp:   # late trade of an already closed footprint
            b15 = None
        if b15 is not None:
            tick = self.ticks.setdefault(b15, price * 0.0002)
            lv = self.levels.setdefault(b15, {}).setdefault(round(price / tick), [0.0, 0.0])
            lv[0 if buy else 1] += size
        day = time.strftime("%Y-%m-%d", time.gmtime(ts))
        step = self.steps.setdefault(day, price * 0.0005)
        h = self.hist.setdefault(day, {})
        k = round(price / step)
        h[k] = h.get(k, 0.0) + size
        self.last = price
        self.hi = price if self.hi is None else max(self.hi, price)
        self.lo = price if self.lo is None else min(self.lo, price)

    def close_footprints(self, now: float):
        for b15 in [k for k in self.levels if k + core.TF <= now]:
            stb, sts, _ = core.stacked(self.levels.pop(b15))
            self.fp[b15] = (stb, sts)
            self.ticks.pop(b15, None)

    def snapshot_heat(self, now: float):
        mid = self.book.mid()
        if not mid:
            return
        step = mid * 0.001
        lo, hi = mid * (1 - HEAT_SPAN), mid * (1 + HEAT_SPAN)
        agg = {}
        for side, book in ((0, self.book.bids), (1, self.book.asks)):
            for p, s in book.items():
                if lo <= p <= hi:
                    k = round(p / step) * step
                    cell = agg.setdefault(round(k, 8), [0.0, 0.0])
                    cell[side] += s * p
        self.heat.append({"t": int(now), "mid": mid, "cells": [[k, round(b), round(a)] for k, (b, a) in sorted(agg.items())]})

    def frame(self, upto: float) -> pd.DataFrame:
        """15m order-flow bars (closed minutes only) with VWAP, CVD, ATR, footprint and yesterday's profile."""
        rows = {k: v for k, v in self.m1.items() if k + 60 <= upto}
        m = pd.DataFrame.from_dict(rows, orient="index", columns=core.M1_COLS)
        fp = pd.DataFrame.from_dict(self.fp, orient="index", columns=["stb", "sts"]) if self.fp else pd.DataFrame(columns=["stb", "sts"])
        prof = dict(self.profiles)
        for d, h in self.hist.items():
            if d not in prof and h:
                prof[d] = core.value_area(h, self.steps[d])
        return core.build(m, fp, prof)

    def exact_share(self, start: float, end: float) -> float:
        mins = range(int(start), int(end), 60)
        return sum(1 for t in mins if t in self.exact) / max(1, len(mins))

    def prune(self, now: float, keep_days: int = 3):
        cut = now - keep_days * 86400
        for d in (self.m1, self.fp):
            for k in [k for k in d if k < cut]:
                d.pop(k)
        self.exact = {t for t in self.exact if t >= cut}
        for d in sorted(self.hist)[:-2]:
            self.profiles[d] = self.profiles.get(d) or core.value_area(self.hist.pop(d), self.steps.pop(d))
        for d in sorted(self.profiles)[:-keep_days]:
            self.profiles.pop(d)


class Feed:
    def __init__(self, symbols: list):
        self.state = {s: SymbolState(s) for s in symbols}
        self.source, self.connected, self.error, self.last_msg = None, False, None, None
        self._tasks = []

    def start(self):
        self._tasks = [asyncio.create_task(self._run()), asyncio.create_task(self._heat_loop())]

    async def stop(self):
        for t in self._tasks:
            t.cancel()

    async def _run(self):
        fails = 0
        while True:
            use_bitget = fails >= 3 and fails % 6 < 3
            try:
                await (self._bitget() if use_bitget else self._bybit())
                fails = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                fails += 1
                self.connected, self.error = False, f"{'Bitget' if use_bitget else 'Bybit'}: {str(e)[:140]}"
                logger.warning(f"orderflow feed {self.error}")
                await asyncio.sleep(min(30, 2 * fails))

    async def _bybit(self):
        async with websockets.connect(BYBIT_WS, open_timeout=10, ping_interval=None, max_size=2 ** 23) as ws:
            args = [f"publicTrade.{s}" for s in self.state] + [f"orderbook.200.{s}" for s in self.state]
            await ws.send(json.dumps({"op": "subscribe", "args": args}))
            self.source, self.connected, self.error = "Bybit", True, None
            ping = time.time()
            while True:
                if time.time() - ping > 20:
                    await ws.send('{"op":"ping"}')
                    ping = time.time()
                msg = json.loads(await asyncio.wait_for(ws.recv(), 30))
                topic = msg.get("topic", "")
                self.last_msg = time.time()
                if topic.startswith("publicTrade."):
                    st = self.state[topic.split(".", 1)[1]]
                    for t in msg["data"]:
                        st.add(t["T"] / 1000, float(t["p"]), float(t["v"]), t["S"] == "Buy")
                elif topic.startswith("orderbook."):
                    self.state[topic.split(".")[2]].book.apply(msg["data"], msg.get("type") == "snapshot")

    async def _bitget(self):
        async with websockets.connect(BITGET_WS, open_timeout=10, ping_interval=None, max_size=2 ** 23) as ws:
            await ws.send(json.dumps({"op": "subscribe", "args": [{"instType": "USDT-FUTURES", "channel": "trade", "instId": s} for s in self.state]}))
            self.source, self.connected, self.error = "Bitget", True, None
            ping = time.time()
            while True:
                if time.time() - ping > 25:
                    await ws.send("ping")
                    ping = time.time()
                raw = await asyncio.wait_for(ws.recv(), 40)
                if raw == "pong":
                    continue
                msg = json.loads(raw)
                self.last_msg = time.time()
                if msg.get("action") in ("update", "snapshot") and msg["arg"]["channel"] == "trade":
                    st = self.state[msg["arg"]["instId"]]
                    for t in reversed(msg["data"]) if msg["action"] == "update" else []:
                        st.add(int(t["ts"]) / 1000, float(t["price"]), float(t["size"]), t["side"] == "buy")

    async def _heat_loop(self):
        async with httpx.AsyncClient(timeout=10) as client:
            while True:
                await asyncio.sleep(HEAT_EVERY)
                now = time.time()
                for s, st in self.state.items():
                    if self.source == "Bitget" or not st.book.bids:
                        try:
                            r = await client.get("https://api.bitget.com/api/v2/mix/market/merge-depth", params={"symbol": s, "productType": "usdt-futures", "limit": "max"})
                            d = r.json()["data"]
                            st.book.apply({"b": d["bids"], "a": d["asks"]}, True)
                        except Exception as e:
                            logger.debug(f"orderflow depth {s}: {e}")
                    st.snapshot_heat(now)
                    st.close_footprints(now)

    async def backfill(self, sym: str, since: float):
        """Today's minutes before the feed started, from Bitget 1m candles (volume split 50/50: no delta) so VWAP is right from the first bar."""
        st = self.state[sym]
        now = time.time()
        async with httpx.AsyncClient(timeout=15) as client:
            start = since
            while start < now - 60:
                end = min(now, start + 999 * 60)
                r = await client.get("https://api.bitget.com/api/v2/mix/market/candles",
                                     params={"symbol": sym, "productType": "usdt-futures", "granularity": "1m", "limit": "1000",
                                             "startTime": str(int(start * 1000)), "endTime": str(int(end * 1000))})
                for row in r.json().get("data", []):
                    t = int(row[0]) // 1000
                    if t in st.m1 or t < since:
                        continue
                    o, h, lo, c, v = (float(x) for x in row[1:6])
                    st.m1[t] = [o, h, lo, c, v / 2, v / 2, 0.0, 0.0, v * c, 0]
                    day = time.strftime("%Y-%m-%d", time.gmtime(t))
                    if day not in st.profiles:   # approximate profile (typical price) only for days without Bybit's archive
                        step = st.steps.setdefault(day, c * 0.0005)
                        hh = st.hist.setdefault(day, {})
                        k = round((h + lo + c) / 3 / step)
                        hh[k] = hh.get(k, 0.0) + v
                start = end
