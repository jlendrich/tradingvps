"""Order Flow bot · paper engine: 15m order-flow signals of the validated combos → context → AI judge → maker limit order at the signal close
(valid 2 candles) → fixed stop / 3R target / time exit. Weekly walk-forward switches combos on and off."""
import asyncio, time, logging
from datetime import datetime, timezone
from bson import ObjectId
import numpy as np
from orderflow import core, registry, context, judge
from orderflow.feed import Feed
from orderflow.live import OfLive, SUB_KEYS, has_keys

logger = logging.getLogger("orderflow")
SYMBOLS = sorted({c["symbol"] for c in registry.VALIDATED})
DEFAULTS = {"_id": "main", "running": False, "mode": "paper", "risk_pct": 1.0, "min_confidence": 55, "max_positions": 2, "leverage_cap": 5.0, "order_ttl_bars": 2,
            "live_env": "mainnet", "live_base_url": ""}
INITIAL = 10_000.0
WARM_SHARE = 0.9
READY = {"trades": 30, "avg_r": 0.0, "pf": 1.2, "dd_r": 10.0, "days": 14}
GRACE = 20
PAPER_Q = {"archived": {"$ne": True}, "live": {"$ne": True}}
DONE = ("Cancelled", "Rejected", "Deactivated", "PartiallyFilledCanceled")


def side_str(d: int) -> str:
    return "long" if d == 1 else "short"


def iso(ts=None) -> str:
    return datetime.fromtimestamp(ts or time.time(), timezone.utc).isoformat()


def clean(d: dict) -> dict:
    d = dict(d)
    if "_id" in d:
        d["id"] = str(d.pop("_id"))
    return d


class OrderFlowBot:
    def __init__(self, db):
        self.db = db
        self.feed = Feed(SYMBOLS)
        self.tasks, self.last_eval, self.revalidating, self.boot = [], None, False, {}
        self.live, self.live_error, self.next_pos_sync = OfLive(), None, 0.0

    # ---------- lifecycle ----------
    async def init(self):
        if not await self.db.of_settings.find_one({"_id": "main"}):
            await self.db.of_settings.insert_one(dict(DEFAULTS))
        if not await self.db.of_account.find_one({"_id": "main"}):
            await self.db.of_account.insert_one({"_id": "main", "initial": INITIAL, "balance": INITIAL, "peak": INITIAL, "created_at": iso()})
        if not await self.db.of_registry.find_one({"_id": "main"}):
            combos = [{**c, "enabled": True, "all": registry.STUDY[c["id"]], "oos": {"avg_r": registry.STUDY[c["id"]]["oos"]}, "reason": None} for c in registry.VALIDATED]
            await self.db.of_registry.insert_one({"_id": "main", "combos": combos, "validated_at": "2026-11-28T00:00:00+00:00", "source": "estudio inicial (90 días hasta 2026-11-27)"})
        self.feed.start()
        self.tasks = [asyncio.create_task(self._bootstrap()), asyncio.create_task(self._loop())]

    async def shutdown(self):
        for t in self.tasks:
            t.cancel()
        await self.feed.stop()

    async def settings(self) -> dict:
        return await self.db.of_settings.find_one({"_id": "main"})

    async def log(self, kind: str, msg: str):
        await self.db.of_logs.insert_one({"kind": kind, "msg": msg, "at": iso()})

    async def _bootstrap(self):
        """Yesterday and the day before from Bybit's public archive (exact order flow + profiles), today's earlier minutes from Bitget candles."""
        for sym in SYMBOLS:
            st = self.feed.state[sym]
            try:
                m, fp, prof = await registry.history(sym, 2)
                for t, row in m.iterrows():
                    st.m1.setdefault(int(t), [float(x) for x in row.values])
                    st.exact.add(int(t))
                for t, row in fp.iterrows():
                    st.fp.setdefault(int(t), (int(row.stb), int(row.sts)))
                st.profiles.update(prof)
                day0 = time.time() // 86400 * 86400 - 2 * 86400
                await self.feed.backfill(sym, (int(m.index.max()) + 60) if len(m) else day0)   # live minutes already streaming are kept
                self.boot[sym] = {"ok": True, "days": len(prof), "at": iso()}
            except Exception as e:
                logger.warning(f"orderflow bootstrap {sym}: {e}")
                self.boot[sym] = {"ok": False, "error": str(e)[:160], "at": iso()}

    async def _loop(self):
        next_eval = time.time() // core.TF * core.TF + core.TF + 10
        while True:
            try:
                await self.manage()
                now = time.time()
                if now >= next_eval:
                    next_eval = now // core.TF * core.TF + core.TF + 10
                    for st in self.feed.state.values():
                        st.close_footprints(now)
                        st.prune(now)
                    if (await self.settings())["running"]:
                        await self.evaluate(now)
                    if (await self.settings())["running"]:   # stopped bot: no heavy walk-forward in the background
                        await self._maybe_revalidate(now)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception("orderflow loop")
                await self.log("ERROR", f"Error del motor: {e}")
            await asyncio.sleep(2)

    # ---------- signals ----------
    async def evaluate(self, now: float):
        self.last_eval = iso(now)
        bar = int(now // core.TF * core.TF - core.TF)
        reg = await self.db.of_registry.find_one({"_id": "main"})
        s = await self.settings()
        for combo in [c for c in reg["combos"] if c["enabled"]]:
            st = self.feed.state[combo["symbol"]]
            b = st.frame(bar + core.TF)
            if len(b) < 40 or int(b.index[-1]) != bar:
                continue
            sl, ss = core.signals(b)[combo["setup"]]
            side = 1 if sl[-1] else -1 if ss[-1] else 0
            if side:
                await self._signal(combo, side, b, st, s, bar)

    async def _signal(self, combo, side, b, st, s, bar):
        r = b.iloc[-1]
        p = core.plan(side, float(r.c), float(r.h), float(r.l), float(r.atr), combo["R"], combo["min_risk"])
        sig = {"symbol": combo["symbol"], "side": side, "combo_id": combo["id"], "setup": combo["setup"], "setup_name": registry.SETUP_NAMES[combo["setup"]],
               "bar": bar, "created_at": iso(), "price": float(r.c), "executed": False}
        why = None
        if not p:
            why = "stop fuera de rango (más ajustado que el mínimo por costes o más de 3 ATR)"
        elif st.exact_share(bar - 32 * core.TF, bar + core.TF) < WARM_SHARE:
            why = "calentando: menos del 90 % de las últimas 8 h tiene order flow real"
        elif await self.db.of_positions.find_one({"symbol": combo["symbol"], "status": "open"}) or await self.db.of_orders.find_one({"symbol": combo["symbol"], "status": "open"}):
            why = "ya hay una posición u orden en este par"
        elif await self.db.of_positions.count_documents({"status": "open"}) + await self.db.of_orders.count_documents({"status": "open"}) >= s["max_positions"]:
            why = f"máximo de posiciones ({s['max_positions']})"
        elif (blk := context.calendar(combo["symbol"])["blocked"]):
            why = f"evento rojo: {blk}"
        if p:
            sig.update(entry=p["entry"], sl=p["sl"], tp=p["tp"], risk=p["risk"])
        ctx = await context.full(combo["symbol"], st)
        sig["context"] = ctx
        if why:
            sig.update(decision="BLOQUEADA", note=why)
        else:
            j = await judge.judge(sig, b, ctx, {**combo, "stats": combo.get("all")})
            want = "BUY" if side == 1 else "SELL"
            ok = j["decision"] == want and j["confidence"] >= s["min_confidence"]
            sig.update(ai=j, decision="APROBADA" if ok else "PASS",
                       note=None if ok else (j["reasoning"][:200] if j["decision"] == "PASS" else f"confianza {j['confidence']} % < {s['min_confidence']} %"))
        sig_id = str((await self.db.of_signals.insert_one(sig)).inserted_id)
        if sig["decision"] == "APROBADA":
            await self._place(sig, sig_id, combo, s)
        await self.log("SIGNAL", f"{combo['symbol']} {'BUY' if side == 1 else 'SELL'} · {sig['setup_name']} · {sig['decision']}" + (f" · {sig.get('note')}" if sig.get("note") else ""))

    async def _place(self, sig, sig_id, combo, s):
        last = self.feed.state[sig["symbol"]].last
        if last is not None and ((sig["side"] == 1 and last < sig["entry"]) or (sig["side"] == -1 and last > sig["entry"])):
            sig["entry"] = last   # post-only: re-quote at the touch so the order rests as maker instead of crossing the book
            sig["risk"] = abs(last - sig["sl"])
        live = s.get("mode") == "live"
        extra = {}
        try:
            if live:
                br = self.live.get(s)
                equity = (await br.wallet(max_age=0))["equity"]
            else:
                equity = (await self.db.of_account.find_one({"_id": "main"}))["balance"]
            qty = equity * s["risk_pct"] / 100 / sig["risk"]
            qty = min(qty, equity * s["leverage_cap"] / sig["entry"])
            if live:
                res = await br.open_limit(sig["symbol"], side_str(sig["side"]), qty, sig["entry"], sig["sl"], sig["tp"], max(1, int(s["leverage_cap"])))
                qty, extra = res["qty"], {"live": True, "order_id": res["order_id"], "link_id": res["link_id"]}
        except Exception as e:
            note = f"No ejecutada: {str(e)[:160]}"
            await self.db.of_signals.update_one({"_id": ObjectId(sig_id)}, {"$set": {"note": note}})
            await self.log("ERROR", f"{sig['symbol']} orden límite en Bybit no enviada · {e}")
            return
        await self.db.of_orders.insert_one({"symbol": sig["symbol"], "side": sig["side"], "limit": sig["entry"], "sl": sig["sl"], "tp": sig["tp"], "risk": sig["risk"],
                                            "qty": qty, "requoted": sig["entry"] != sig.get("price"), "combo_id": combo["id"], "setup": combo["setup"], "hold": combo["hold"], "R": combo["R"], "signal_id": sig_id,
                                            "created_at": iso(), "expires": time.time() + s["order_ttl_bars"] * core.TF, "status": "open", **extra})
        await self.db.of_signals.update_one({"_id": ObjectId(sig_id)}, {"$set": {"executed": True}})
        if live:
            await self.log("ORDER", f"{sig['symbol']} orden límite post-only enviada a Bybit · {qty} a {sig['entry']:.4f}")

    # ---------- paper fills & exits ----------
    async def manage(self):
        now = time.time()
        for sym, st in self.feed.state.items():
            hi, lo, last = st.hi, st.lo, st.last
            st.hi = st.lo = last
            if last is None:
                continue
            fresh = set()
            async for o in self.db.of_orders.find({"symbol": sym, "status": "open"}):
                if o.get("live"):
                    await self._live_order(o, now)
                    continue
                filled = (lo <= o["limit"]) if o["side"] == 1 else (hi >= o["limit"])
                if filled:
                    await self.db.of_orders.update_one({"_id": o["_id"]}, {"$set": {"status": "filled", "filled_at": iso()}})
                    fresh.add(o["signal_id"])
                    await self.db.of_positions.insert_one({**{k: o[k] for k in ("symbol", "side", "sl", "tp", "risk", "qty", "combo_id", "setup", "hold", "R", "signal_id")},
                                                           "entry": o["limit"], "opened_at": iso(), "opened_ts": now, "fee_in": o["limit"] * o["qty"] * core.MAKER, "status": "open"})
                    await self.log("FILL", f"{sym} orden límite ejecutada a {o['limit']:.4f}")
                elif now >= o["expires"]:
                    await self.db.of_orders.update_one({"_id": o["_id"]}, {"$set": {"status": "expired"}})
                    await self.db.of_signals.update_one({"_id": ObjectId(o["signal_id"])}, {"$set": {"note": "orden límite caducada sin ejecutarse"}})
                    await self.log("CANCEL", f"{sym} orden límite caducada sin ejecutarse")
            async for p in self.db.of_positions.find({"symbol": sym, "status": "open", "live": {"$ne": True}}):
                if p["signal_id"] in fresh:   # just filled: this window's extremes may predate the fill
                    continue
                d = p["side"]
                if (lo <= p["sl"]) if d == 1 else (hi >= p["sl"]):
                    await self.close(p, p["sl"], "stop")
                elif (hi >= p["tp"]) if d == 1 else (lo <= p["tp"]):
                    await self.close(p, p["tp"], "target")
                elif now - p["opened_ts"] >= p["hold"] * core.TF:
                    await self.close(p, last, "time")
        if now >= self.next_pos_sync and await self.db.of_positions.count_documents({"status": "open", "live": True}):
            self.next_pos_sync = now + 5
            await self._live_positions(now)

    async def close(self, p: dict, price: float, reason: str):
        fee_out = price * p["qty"] * (core.MAKER if reason == "target" else core.TAKER + core.SLIP)
        gross = (price - p["entry"]) * p["side"] * p["qty"]
        await self._book(p, price, reason, gross - p["fee_in"] - fee_out, p["fee_in"] + fee_out)

    async def _book(self, p: dict, price: float, reason: str, pnl: float, fees: float):
        r_mult = pnl / (p["risk"] * p["qty"])
        res = await self.db.of_positions.update_one({"_id": p["_id"], "status": "open"}, {"$set": {"status": "closed", "closed_at": iso()}})
        if not res.modified_count:
            return
        doc = {k: v for k, v in p.items() if k not in ("_id", "status")}
        await self.db.of_trades.insert_one({**doc, "exit": price, "reason": reason, "pnl": round(pnl, 2), "fees": round(fees, 2),
                                            "r": round(r_mult, 3), "closed_at": iso()})
        if not p.get("live"):
            acc = await self.db.of_account.find_one({"_id": "main"})
            bal = acc["balance"] + pnl
            await self.db.of_account.update_one({"_id": "main"}, {"$set": {"balance": bal, "peak": max(acc["peak"], bal)}})
        await self.log("CLOSE", f"{p['symbol']}{' (REAL)' if p.get('live') else ''} cerrada por {reason} · {pnl:+.2f} USDT ({r_mult:+.2f} R)")

    # ---------- REAL (Bybit sub-account) ----------
    async def _live_order(self, o: dict, now: float):
        try:
            info = await self.live.get(await self.settings()).client.order(o["symbol"], o["order_id"])
        except Exception as e:
            self.live_error = str(e)[:160]
            return
        self.live_error = None
        st, qty = info.get("status"), info.get("exec_qty") or 0
        if st == "Filled" or (st in DONE and qty):
            await self.db.of_orders.update_one({"_id": o["_id"]}, {"$set": {"status": "filled", "filled_at": iso(), "exec_qty": qty}})
            await self.db.of_positions.insert_one({**{k: o[k] for k in ("symbol", "side", "sl", "tp", "risk", "combo_id", "setup", "hold", "R", "signal_id", "order_id")},
                                                   "qty": qty, "entry": info.get("avg_price") or o["limit"], "opened_at": iso(), "opened_ts": now,
                                                   "fee_in": info.get("fee") or 0.0, "status": "open", "live": True})
            await self.log("FILL", f"{o['symbol']} orden límite ejecutada en Bybit · {qty} a {info.get('avg_price') or o['limit']:.4f}")
        elif st in DONE:
            expired = o.get("cancel_sent")
            await self.db.of_orders.update_one({"_id": o["_id"]}, {"$set": {"status": "expired" if expired else "cancelled"}})
            note = "orden límite caducada sin ejecutarse" if expired else f"Bybit canceló la orden ({st}): post-only habría cruzado el libro o fue rechazada"
            await self.db.of_signals.update_one({"_id": ObjectId(o["signal_id"])}, {"$set": {"note": note}})
            await self.log("CANCEL", f"{o['symbol']} {note}")
        elif now >= o["expires"] and not o.get("cancel_sent"):
            try:
                await self.live.broker.cancel(o["symbol"], o["order_id"])
            except Exception as e:
                logger.warning(f"orderflow cancel {o['symbol']}: {e}")
            await self.db.of_orders.update_one({"_id": o["_id"]}, {"$set": {"cancel_sent": True}})

    async def _live_positions(self, now: float):
        try:
            br = self.live.get(await self.settings())
            ex = {x["symbol"]: x for x in await br.positions(max_age=0)}
        except Exception as e:
            self.live_error = str(e)[:160]
            return
        self.live_error = None
        async for p in self.db.of_positions.find({"status": "open", "live": True}):
            if p["symbol"] in ex:
                if now - p["opened_ts"] >= p["hold"] * core.TF:
                    await self._live_close(p, "time")
            elif now - p["opened_ts"] >= GRACE:
                res = await br.closed_result(p["symbol"], p["opened_at"], side_str(p["side"]), p["qty"])
                price = res["exit"] if res else (self.feed.state[p["symbol"]].last or p["entry"])
                reason = "target" if abs(price - p["tp"]) < abs(price - p["sl"]) else "stop"
                pnl = res["pnl"] if res else (price - p["entry"]) * p["side"] * p["qty"] - p["fee_in"]
                await self._book(p, price, reason, pnl, res["fee"] if res else p["fee_in"])

    async def _live_close(self, p: dict, reason: str):
        fill = await self.live.get(await self.settings()).close(p["symbol"], side_str(p["side"]), p["qty"])
        price = fill["exit"] or self.feed.state[p["symbol"]].last or p["entry"]
        fees = p["fee_in"] + fill["fee"]
        await self._book(p, price, reason, (price - p["entry"]) * p["side"] * p["qty"] - fees, fees)

    async def live_status(self, s: dict) -> dict:
        """Checklist to switch the bot to its Bybit sub-account (hard gates) + live wallet when REAL."""
        busy = await self.db.of_positions.count_documents({"status": "open"}) + await self.db.of_orders.count_documents({"status": "open"})
        checks = [
            {"id": "keys", "label": "Claves API de la subcuenta cargadas", "ok": has_keys()},
            {"id": "verified", "label": "Conexión con Bybit verificada", "ok": bool(s.get("live_verified_at")) and has_keys()},
            {"id": "stopped", "label": "Bot detenido", "ok": not s["running"]},
            {"id": "flat", "label": "Sin posiciones ni órdenes abiertas", "ok": busy == 0},
        ]
        out = {"mode": s.get("mode", "paper"), "env": s.get("live_env", "mainnet"), "base_url": s.get("live_base_url", ""), "keys": list(SUB_KEYS),
               "verified_at": s.get("live_verified_at"), "verified_equity": s.get("live_verified_equity"), "live_since": s.get("live_since"),
               "checks": checks, "can_go_live": all(c["ok"] for c in checks), "can_go_paper": not s["running"] and busy == 0, "error": self.live_error, "wallet": None}
        if out["mode"] == "live":
            try:
                out["wallet"] = await self.live.get(s).wallet()
            except Exception as e:
                out["error"] = str(e)[:160]
        return out

    async def close_manual(self, pid: str):
        p = await self.db.of_positions.find_one({"_id": ObjectId(pid), "status": "open"})
        if not p:
            return False
        if p.get("live"):
            await self._live_close(p, "manual")
        else:
            await self.close(p, self.feed.state[p["symbol"]].last or p["entry"], "manual")
        return True

    async def reset(self, initial: float) -> dict:
        """New paper account: open orders/positions cancelled and the history archived (kept in the DB, hidden from the panel and the readiness checklist)."""
        now = iso()
        await self.db.of_orders.update_many({"status": "open"}, {"$set": {"status": "cancelled", "cancelled_at": now}})
        await self.db.of_positions.update_many({"status": "open"}, {"$set": {"status": "cancelled", "cancelled_at": now}})
        for col in (self.db.of_trades, self.db.of_signals):
            await col.update_many({"archived": {"$ne": True}}, {"$set": {"archived": True, "archived_at": now}})
        await self.db.of_account.update_one({"_id": "main"}, {"$set": {"initial": initial, "balance": initial, "peak": initial, "reset_at": now}})
        await self.log("INFO", f"Cuenta paper reiniciada con {initial:,.2f} USDT")
        return await self.db.of_account.find_one({"_id": "main"})

    # ---------- weekly walk-forward ----------
    async def _maybe_revalidate(self, now: float):
        reg = await self.db.of_registry.find_one({"_id": "main"})
        last = reg.get("validated_at")
        stale = not last or now - datetime.fromisoformat(last).timestamp() > 6.5 * 86400
        if stale and datetime.fromtimestamp(now, timezone.utc).weekday() == 0 and not self.revalidating:
            asyncio.create_task(self.revalidate())

    async def revalidate(self, force: bool = False):
        if self.revalidating and not force:
            return False
        self.revalidating = True
        try:
            combos = await registry.walk_forward()
            prev = {c["id"]: c for c in (await self.db.of_registry.find_one({"_id": "main"}))["combos"]}
            combos = [prev.get(c["id"], c) if c.get("reason") == "sin historial suficiente" else c for c in combos]   # a failed download never switches a combo off
            await self.db.of_registry.update_one({"_id": "main"}, {"$set": {"combos": combos, "validated_at": iso(), "source": "walk-forward 90 días"}})
            on = [c["id"] for c in combos if c["enabled"]]
            await self.log("VALIDATE", f"Walk-forward semanal · activas: {', '.join(on) or 'ninguna'}")
        except Exception as e:
            logger.exception("orderflow revalidate")
            await self.log("ERROR", f"Walk-forward falló: {e}")
        finally:
            self.revalidating = False
        return True

    # ---------- read models ----------
    async def readiness(self) -> dict:
        tr = await self.db.of_trades.find(PAPER_Q, {"r": 1, "closed_at": 1, "opened_at": 1}).sort("closed_at", 1).to_list(5000)
        r = np.array([t["r"] for t in tr]) if tr else np.array([])
        eq = np.cumsum(r) if len(r) else np.array([0.0])
        days = (time.time() - datetime.fromisoformat(tr[0]["opened_at"]).timestamp()) / 86400 if tr else 0
        m = {"trades": len(r), "avg_r": round(float(r.mean()), 3) if len(r) else None, "pf": round(float(r[r > 0].sum() / max(-r[r < 0].sum(), 1e-9)), 2) if len(r) else None,
             "dd_r": round(float((np.maximum.accumulate(eq) - eq).max()), 2), "days": round(days, 1)}
        checks = [
            {"id": "trades", "label": f"Al menos {READY['trades']} operaciones en paper", "ok": m["trades"] >= READY["trades"], "value": m["trades"]},
            {"id": "avg_r", "label": "R medio positivo (con comisiones)", "ok": (m["avg_r"] or 0) > READY["avg_r"], "value": m["avg_r"]},
            {"id": "pf", "label": f"Profit factor ≥ {READY['pf']}", "ok": (m["pf"] or 0) >= READY["pf"], "value": m["pf"]},
            {"id": "dd_r", "label": f"Caída máxima ≤ {READY['dd_r']:g} R", "ok": m["dd_r"] <= READY["dd_r"] and m["trades"] > 0, "value": m["dd_r"]},
            {"id": "days", "label": f"Al menos {READY['days']} días operando", "ok": days >= READY["days"], "value": m["days"]},
            {"id": "keys", "label": "Claves API de la subcuenta Bybit cargadas", "ok": has_keys(), "value": None},
        ]
        return {"metrics": m, "checks": checks, "ready": all(c["ok"] for c in checks), "keys": list(SUB_KEYS)}

    async def state(self) -> dict:
        s = await self.settings()
        acc = await self.db.of_account.find_one({"_id": "main"})
        reg = await self.db.of_registry.find_one({"_id": "main"})
        feed = {"source": self.feed.source, "connected": self.feed.connected, "error": self.feed.error,
                "last_msg": iso(self.feed.last_msg) if self.feed.last_msg else None, "bootstrap": self.boot,
                "symbols": {k: {"last": v.last, "minutes": len(v.m1), "exact_8h": round(v.exact_share(time.time() // 60 * 60 - 8 * 3600, time.time() // 60 * 60), 3)}
                            for k, v in self.feed.state.items()}}
        open_pnl = 0.0
        positions = []
        for p in await self.db.of_positions.find({"status": "open"}).to_list(50):
            last = self.feed.state[p["symbol"]].last or p["entry"]
            u = (last - p["entry"]) * p["side"] * p["qty"]
            open_pnl += u
            positions.append({**clean(p), "last": last, "upnl": round(u, 2), "r_now": round(u / (p["risk"] * p["qty"]), 2)})
        live = await self.live_status(s)
        account = {**clean(acc), "equity": round(acc["balance"] + open_pnl, 2), "live": False}
        if live["mode"] == "live":
            w = live["wallet"] or {}
            account = {"initial": s.get("live_initial") or w.get("equity") or 0, "balance": w.get("wallet_balance"), "equity": w.get("equity"),
                       "available": w.get("available"), "live": True, "synced": live["wallet"] is not None}
        return {"settings": {k: v for k, v in s.items() if k != "_id"}, "account": account,
                "registry": clean(reg), "feed": feed, "positions": positions, "orders": [clean(o) for o in await self.db.of_orders.find({"status": "open"}).to_list(50)],
                "last_eval": self.last_eval, "revalidating": self.revalidating, "readiness": await self.readiness(), "live": live}
