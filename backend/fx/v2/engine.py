"""Hotforex V2 engine: same MetaTrader bridge, sizing, paper/REAL plumbing and position monitor as the FX engine, with its own entry pipeline
(no AI): session scanner → closed-candle entry trigger → exit plan → Time Machine → day-trading risk limits → order, flat by the session's end.
Positions carry no breakeven / trailing / partial close so the trade that runs is exactly the one the Time Machine simulated."""
import time
import asyncio
from datetime import datetime, timezone
from bson import ObjectId
from models import Signal, now_iso
from fx import funnel
from fx.engine import FxEngine
from fx.engine_core import logger
from fx.market import market_open, market_status, _normalize
from fx.symbols import SPECS, pips, fmt_price
from fx.v2 import sessions, setups, timemachine as tm

POOL_TTL_SEC = 1800
NO_MGMT = {"trailing_enabled": False, "breakeven_enabled": False, "partial_tp_enabled": False, "ema_test_partial_enabled": False}
V2_DEFAULTS = {"timeframe": "5m", "max_positions": 3, "partial_tp_enabled": False, "trailing_enabled": False, "breakeven_enabled": False, "rules_auto_learn": False}
DECISION_TXT = {"APROBADA": "aprobada por la Máquina del tiempo", "PASS": "descartada por la Máquina del tiempo", "BLOQUEADA": "bloqueada por riesgo", "TARDIA": "descartada · entrada tardía"}


class FxV2Engine(FxEngine):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.v2 = {"pairs": [], "updated_at": None}
        self._pools = {}

    async def init(self):
        fresh = not await self.db.settings.find_one({"_id": "main"})
        if fresh:
            from fx.models import FxSettings
            await self.db.settings.insert_one({"_id": "main", **FxSettings(**V2_DEFAULTS).model_dump()})
        await super().init()

    async def _scan_loop(self):
        """Every 5m candle close + 5 s (the trigger is a CLOSED candle)."""
        await asyncio.sleep(3)
        while True:
            settings = await self.get_settings()
            try:
                await self.scan_once(settings)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception("v2 scan error")
                await self.log("ERROR", f"Error en escaneo V2: {e}")
            now = time.time()
            self.next_scan_ts = now - now % 300 + 300 + funnel.TRIGGER_DELAY_SEC
            try:
                await asyncio.wait_for(self.scan_event.wait(), timeout=max(0.5, self.next_scan_ts - time.time()))
            except asyncio.TimeoutError:
                pass
            self.scan_event.clear()

    async def scan_once(self, settings):
        if not market_open():
            if not self._closed_logged:
                self._closed_logged = True
                await self.log("SCAN", f"Mercado forex cerrado · sin análisis hasta {market_status()['next_change'][:16].replace('T', ' ')} UTC")
            self.v2 = {"pairs": [], "updated_at": now_iso()}
            return
        self._closed_logged = False
        self.scanning = True
        try:
            await self.v2_cycle(settings)
            self.last_scan = now_iso()
        finally:
            self.scanning = False

    # ---------- pipeline ----------
    async def v2_cycle(self, settings, now: float = None):
        now = now or time.time()
        act = sessions.active(now, settings.v2_sessions)
        st = await self.funnel_state(settings) if self.running and act else None
        rows = []
        for sid, b in act:
            day = sessions.local_day(sid, now)
            for sym in sessions.pairs_for(sid, settings.symbols):
                try:
                    rows += await self._v2_pair(sym, sid, day, b, settings, now, st)
                except Exception as e:
                    logger.warning(f"v2 {sym} {sid}: {e}")
                    rows.append({"symbol": sym, "session": sid, "setup": "orb", "state": "error", "text": str(e)[:160]})
        self.v2 = {"pairs": rows, "updated_at": now_iso()}

    def _spread(self, sym: str) -> float:
        t = self.funnel_ticker(sym)
        return (t.get("spread") if t.get("source") == "broker" else None) or self.costs.spread(sym)

    async def _v2_pair(self, sym: str, sid: str, day, b: tuple, settings, now: float, st: dict) -> list:
        o, until, flat = b
        or_bars = settings.v2_or_minutes // 5
        names = ["orb"] + (["asia_range"] if sid == "london" and settings.v2_asia_range else [])
        if now < o + or_bars * 300 and names == ["orb"]:
            return [{"symbol": sym, "session": sid, "setup": "orb", "state": "forming", "text": f"rango de apertura en formación hasta {sessions.iso(o + or_bars * 300)[11:16]} UTC"}]
        df, _ = await self.funnel_frame(sym, "5m", 300)
        i = funnel.closed_index(df, "5m", now)
        bars = setups.Bars(df[["ts", "open", "high", "low", "close", "volume"]].values[: i + 1].tolist())
        spread, digits = self._spread(sym), SPECS[sym]["digits"]
        trend_at = (await self._v2_bars(sym)).trend_at if settings.v2_trend_filter else None   # same 1H EMA50 as the Time Machine history
        price = self.funnel_price(sym, float(bars.c[-1]))
        out = []
        for name in names:
            res = setups.rule(bars, name, sid, day, or_bars, settings.v2_target_r, spread, digits, trend_at)
            row = {"symbol": sym, "session": sid, "setup": name, "state": res["state"], "hi": res.get("hi"), "lo": res.get("lo"), "side": res.get("side"),
                   "reason": res.get("reason"), "price": price}
            key = f"v2:{sym}:{sid}:{name}:{day.isoformat()}"
            if res["state"] == "waiting":
                row["dist_pips"] = round(pips(sym, min(abs(res["hi"] - price), abs(price - res["lo"]))), 1)
                if now >= until:
                    row["state"] = "expired"
            elif res["state"] in ("triggered", "blocked"):
                row["bar_time"] = sessions.iso(res["bar_ts"] + 300)
                if key in self.signal_keys:
                    row["state"] = "done"
                elif res["bar_ts"] + 300 < int(bars.ts[-1]):
                    row["state"] = "missed"
                    self.signal_keys.add(key)
                elif self.running:
                    row["state"] = await self._v2_evaluate(sym, sid, name, res, settings, st, b, key, float(df["atr"].iloc[i]), price, spread, digits, or_bars)
            out.append(row)
        return out

    async def _v2_trades_today(self) -> int:
        start = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00")
        q = {"strategy": {"$regex": "^v2_"}, "opened_at": {"$gte": start}}
        return await self.db.trades.count_documents(q) + await self.db.positions.count_documents(q)

    async def _v2_pool(self, sym: str) -> list:
        hit, now = self._pools.get(sym), time.time()
        hour = now - now % 3600 + 300   # refetch once the last hour has closed (+5 min), so the 1H EMA50 is current
        if hit and now - hit[0] < POOL_TTL_SEC and not (hit[0] < hour <= now):
            return hit[1]
        try:
            res = await self.market._chart(SPECS[sym]["yahoo"], {"interval": "5m", "range": "60d", "includePrePost": "false"})
            rows = _normalize(self.market._rows(res), 300)
        except Exception as e:
            if not self.broker:
                raise
            logger.warning(f"v2 pool {sym} Yahoo: {e} → velas del bróker")
            rows = await self.broker.candles(sym, "5m", None, 17000, cache_sec=600)
        self._pools[sym] = (time.time(), rows)
        return rows

    async def _v2_bars(self, sym: str) -> setups.Bars:
        rows = await self._v2_pool(sym)
        hit = self.__dict__.setdefault("_pool_bars", {}).get(sym)
        if not hit or hit[0] is not rows:
            hit = self._pool_bars[sym] = (rows, setups.Bars(rows))
        return hit[1]

    async def _v2_evaluate(self, sym, sid, name, res, settings, st, b, key, atr, price, spread, digits, or_bars) -> str:
        self.signal_keys.add(key)
        side, p = res["side"], res.get("plan")
        o, until, flat = b
        day_key = f"v2trade:{sym}:{sid}:{key.rsplit(':', 1)[1]}"
        decision, why, tmres = "BLOQUEADA", res.get("reason"), None
        if res["state"] == "blocked":
            decision = "TARDIA" if why and why.startswith("entrada tardía") else "BLOQUEADA"
        elif (late := setups.chase_block(side, price, res["hi"], res["lo"])):
            decision, why = "TARDIA", f"precio actual · {late}"
        elif day_key in self.signal_keys or await self.db.signals.find_one({"key": {"$regex": f"^v2:{sym}:{sid}:[a-z_]+:{key.rsplit(':', 1)[1]}$"}, "executed": True}, {"_id": 1}):
            why = "el par ya operó en esta sesión (una operación por par y sesión)"
        elif (n := await self._v2_trades_today()) >= settings.v2_max_trades_day:
            why = f"máximo de operaciones del día alcanzado ({n}/{settings.v2_max_trades_day})"
        elif st and st["block"]:
            why = st["block"]
        else:
            rows = await self._v2_pool(sym)
            tmres = await asyncio.to_thread(tm.run, rows, name, sid, side, p, res["bar_ts"] + 300, or_bars, settings.v2_target_r, spread, digits,
                                            settings.v2_trend_filter, settings.v2_edge_min, settings.v2_replays)
            v = tmres["verdict"]
            decision, why = ("APROBADA", None) if v["pass"] else ("PASS", v["reason"])
        mc = (tmres or {}).get("mc") or {}
        v = (tmres or {}).get("verdict") or {}
        f = lambda x: fmt_price(sym, x)  # noqa: E731
        sig = Signal(symbol=sym, side=side, strategy=setups.STRATEGY[name], timeframe="5m", price=p["entry"] if p else res["close"], sl=p["sl"] if p else 0.0, tp=p["tp"] if p else 0.0,
                     score=int(round(v.get("edge_pts", 0))), reasons=[sessions.SESSIONS[sid]["name"], setups.SETUPS[name], f"rango {f(res['lo'])}–{f(res['hi'])}"] + ([f"R {settings.v2_target_r:g}"] if p else []),
                     indicators={"range_high": res["hi"], "range_low": res["lo"], "risk_pips": round(pips(sym, p["risk"]), 1) if p else None, "spread_pips": round(pips(sym, spread), 2)},
                     ai_decision=decision, ai_confidence=int(round(mc.get("resolved_target", 0) * 100)), ai_min_confidence=int(round(v["required"] * 100)) if v else None,
                     ai_stage=2 if tmres else 0, ai_model="Máquina del tiempo" if tmres else "Reglas V2", ai_ms=(tmres or {}).get("ms"),
                     ai_reasoning=tm.summary(tmres) if tmres else "", note=why or "", key=key,
                     context={"v2": {"session": sid, "setup": name, "flat_by": sessions.iso(flat), "verdict": v, "pool_days": (tmres or {}).get("pool_days"),
                                     "history": {k: (tmres or {}).get("history", {}).get(k) for k in ("sessions", "fired", "target", "stop", "neither", "avg_r")}}})
        signal_id = str((await self.db.signals.insert_one(sig.to_mongo())).inserted_id)
        if tmres:
            await self._v2_save_run(signal_id, sym, sid, name, side, p, decision, why, tmres)
        state = "rejected"
        if decision == "APROBADA":
            block, code, _ = await self._blocks(sym, settings, st["acc"], side)
            if block:
                why = block
                await self.db.signals.update_one({"_id": ObjectId(signal_id)}, {"$set": {"ai_decision": "BLOQUEADA", "note": block}})
            else:
                pos, reason = await self.open_position(sym, {"side": side, "price": p["entry"], "sl": p["sl"], "tp": p["tp"], "atr": atr, "strategy": setups.STRATEGY[name],
                                                             "rr_target": settings.v2_target_r}, settings, signal_id, expires_at=sessions.iso(flat))
                if pos:
                    await self.db.positions.update_one({"_id": ObjectId(pos.id)}, {"$set": {"rules": NO_MGMT}})
                    await self.db.signals.update_one({"_id": ObjectId(signal_id)}, {"$set": {"executed": True}})
                    self.signal_keys.add(day_key)
                    state = "executed"
                else:
                    why = reason
                    await self.db.signals.update_one({"_id": ObjectId(signal_id)}, {"$set": {"ai_decision": "BLOQUEADA", "note": reason or ""}})
        head = f"{sym} {side.upper()} · {setups.SETUPS[name]} ({sessions.SESSIONS[sid]['name']})"
        if tmres:
            await self.log("AI_EVAL", f"{head} · {v['label']} · objetivo primero {mc['resolved_target']:.1%} (exigido {v['required']:.0%}) · {state if state == 'executed' else DECISION_TXT.get(decision, decision)}"
                           + (f" · {why}" if why else ""))
        else:
            await self.log("RISK", f"{head} · {DECISION_TXT.get(decision, decision)} · {why}")
        return state

    async def _v2_save_run(self, signal_id, sym, sid, name, side, p, decision, why, res):
        await self.db.timemachine.insert_one({"signal_id": signal_id, "symbol": sym, "session": sid, "setup": name, "side": side, "plan": {k: p[k] for k in ("entry", "sl", "tp")},
                                              "decision": decision, "reason": why, "created_at": now_iso(), **res})
