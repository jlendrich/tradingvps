import time
import ai_advisor
import asyncio
import logging
from datetime import datetime, timezone, timedelta
from bson import ObjectId
from models import Settings, Position, Trade, Signal, LogEntry, now_iso
from market import MarketData, HTF, TF_SECONDS, candle_scan_loop
from indicators import build_df, trend_label, htf_trend
from strategies import evaluate, exit_signal, closed_beyond_exit_ema, atr_params, EXIT_ON_CROSS, EXIT_REASON, CLOSE_EMA_REASON, EMA_TEST, EMA_TEST_TAG, STRATEGY_INFO as FAST_INFO
from strategies_slow import SLOW_INFO, SLOW_KEYS, evaluate_slow
from risk import FEE_RATE, MAKER_FEE, SLIPPAGE, position_size, pnl, check_exit, update_trailing, trade_rules, pos_rules, move_in_r, tp_in_r, partial_qty, be_allowed, ema_partial_due, EMA_PARTIAL_PCT
import price_action
import ai_funnel
import housekeeping
import maintenance
import position_review
import ai_rules
import trade_learning
from plan import SCENARIOS, build_checkin, contributions as plan_contributions
import notify as _notify
from bybit import BybitClient, BybitError
from live import LiveBroker
from shadow import open_shadow, monitor_shadows
import followup as fu_mod
import manual_ops
import ema27_touch
from fx.market import in_sessions_clock, session_names
import overextension
import evolution
import funding
import cashflow
import maker
import broker_health
from broker_health import fmt_duration

STRATEGY_INFO = {**FAST_INFO, **SLOW_INFO}
BLOCK_BY = {"NOTICIAS": "noticias", "FUNDING": "funding", "BLOQUEADA": "riesgo", "REGIMEN": "régimen de BTC", "ROTACION": "rotación semanal",
            "RR_BAJO": "R:R insuficiente", "SPREAD": "spread"}
HORIZON_LABEL = {"long": "largo plazo", "short": "corto plazo"}

logger = logging.getLogger("engine")
INITIAL_BALANCE = 500.0


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")



async def _no_shadow(*a, **k):
    return None


class TradingEngine:
    bot_key, tg_prefix = "bybit", ""
    candle_sync, scan_full, ai_gate = True, False, True

    async def tg(self, text: str, kind: str):
        return await _notify.notify(self.tg_prefix + text, kind, bot=self.bot_key)

    def _after_close(self, trade: Trade):
        """Automatic learning: every closed trade (except the EMA test, immune to the rules) is analysed in the background."""
        if trade.exit_mode != "cross" and trade.strategy != "manual":
            asyncio.create_task(self._learn(trade))

    async def _learn(self, trade: Trade):
        if (await self.get_settings()).rules_auto_learn:
            await trade_learning.learn(self, trade)

    def __init__(self, db):
        self.db = db
        self.market = MarketData()
        self.lock = asyncio.Lock()
        self.running = False
        self.scanning = False
        self.last_scan = None
        self.next_scan_ts = None
        self.analysis = {}
        self.signal_keys = maintenance.RecentKeys()
        self._trade_totals = None
        self.scan_event = asyncio.Event()
        self.tasks = []
        self._last_snapshot = 0.0
        self.live = False
        self.env = "mainnet"
        self.broker = None
        self._broker_key = None
        self.exchange_error = None
        self._open_fail = None
        self._external_warned = set()
        self.news = None
        self.cfg = None
        self._last_equity = None
        self.ema27 = {}  # symbol → EMA27 of the last closed candle (EMA27-touch exits of EMA-cross trades)
        self._cash_checked = 0.0
        self.bybit = broker_health.fresh_health()

    async def apply_config(self, cfg):
        self.cfg = cfg
        self.live = cfg.trading_mode == "live"
        self.env = cfg.bybit_env
        key = (cfg.bybit_api_key, cfg.bybit_api_secret, cfg.bybit_env, cfg.bybit_base_url)
        if key != self._broker_key:
            if self.broker:
                await self.broker.aclose()
            self.broker = LiveBroker(BybitClient(*key)) if cfg.bybit_api_key and cfg.bybit_api_secret else None
            self._broker_key = key
            self.exchange_error = None
            self.bybit = broker_health.fresh_health()
        if not self.live:
            self.bybit = broker_health.fresh_health()

    def broker_health(self) -> dict | None:
        if not (self.live and self.broker):
            return None
        return broker_health.summary(self.bybit, self.cfg.bybit_alert_after_sec if self.cfg else None)

    @property
    def mode_label(self) -> str:
        return "REAL" if self.live else "PAPER"

    async def init(self):
        await self.market.detect()
        if not await self.db.settings.find_one({"_id": "main"}):
            await self.db.settings.insert_one({"_id": "main", **Settings().model_dump()})
        if not await self.db.account.find_one({"_id": "main"}):
            await self._new_account()
        self.running = (await self.get_settings()).bot_running
        async for s in self.db.signals.find({}, {"key": 1}).sort("_id", -1).limit(500):
            if s.get("key"):
                self.signal_keys.add(s["key"])
        await self.log("INFO", f"Motor iniciado · fuente de datos {self.market.provider.upper()} · bot {'ACTIVO' if self.running else 'DETENIDO'}")
        self.tasks = [asyncio.create_task(self._monitor_loop()), asyncio.create_task(self._scan_loop())]

    async def shutdown(self):
        for t in self.tasks:
            t.cancel()
        await self.market.client.aclose()

    async def _new_account(self, initial: float = INITIAL_BALANCE):
        await self.db.account.replace_one({"_id": "main"}, {
            "_id": "main", "initial_balance": initial, "balance": initial,
            "peak_equity": initial, "max_drawdown": 0.0, "day": today(),
            "day_start_equity": initial, "daily_paused": False, "created_at": now_iso(), "net_deposits": 0.0,
        }, upsert=True)

    async def get_settings(self) -> Settings:
        return Settings.model_validate(await self.db.settings.find_one({"_id": "main"}))

    async def update_settings(self, patch: dict, source: str = "manual", summary: str = "", extra: dict = None) -> Settings:
        current = (await self.get_settings()).model_dump()
        before = dict(current)
        current.update({k: v for k, v in patch.items() if v is not None})
        s = Settings.model_validate(current)
        await self.db.settings.update_one({"_id": "main"}, {"$set": s.model_dump()})
        await self.log("INFO", "Configuración actualizada")
        self.scan_event.set()
        await evolution.record(self, source, evolution.diff(before, s.model_dump()), summary, extra)
        return s

    async def log(self, level: str, message: str):
        await self.db.logs.insert_one(LogEntry(level=level, message=message).to_mongo())
        logger.info(f"[{level}] {message}")

    async def start(self):
        self.running = True
        await self.db.settings.update_one({"_id": "main"}, {"$set": {"bot_running": True}})
        await self.log("INFO", f"Bot ACTIVADO · operando 24/7 en modo {'REAL en Bybit ' + self.env.upper() if self.live else 'paper trading'}")
        await self.tg(f"▶️ <b>Bot ACTIVADO</b> · modo {self.mode_label}" + (f" · Bybit {self.env}" if self.live else ""), "orders")
        self.scan_event.set()

    async def stop(self):
        self.running = False
        await self.db.settings.update_one({"_id": "main"}, {"$set": {"bot_running": False}})
        await self.log("INFO", "Bot DETENIDO · las posiciones abiertas siguen protegidas por SL/TP")
        await self.tg(f"⏹ <b>Bot DETENIDO</b> · modo {self.mode_label} · las posiciones abiertas siguen protegidas por SL/TP", "orders")
        await maker.cancel_all(self, "bot detenido")

    async def reset_account(self, initial: float = None):
        initial = initial or INITIAL_BALANCE
        async with self.lock:
            for col in ("positions", "trades", "signals", "equity", "shadow_positions", "shadow_trades", "cash_flows", "pending_entries"):
                await self.db[col].delete_many({})
            self._trade_totals = None
            await self._new_account(initial)
        await self.log("INFO", f"Estadísticas reiniciadas · capital inicial ${initial:,.2f} USDT · modo {self.mode_label}")

    async def _exchange_wallet(self):
        if not (self.live and self.broker):
            return None
        try:
            return await self.broker.wallet()  # cached 10 s: the monitor's positions sync owns clearing exchange_error
        except Exception as e:
            self.exchange_error = str(e)[:160]
            logger.warning(f"wallet: {e}")
            return None

    async def account_summary(self) -> dict:
        acc = await self.db.account.find_one({"_id": "main"})
        positions = await self.db.positions.find({}, {"unrealized_pnl": 1, "margin": 1}).to_list(100)
        unreal = sum(p["unrealized_pnl"] for p in positions)
        used = sum(p["margin"] for p in positions)
        balance, equity, available = acc["balance"], acc["balance"] + unreal, acc["balance"] - used
        w = await self._exchange_wallet()
        if w:
            balance, equity, available, unreal = w["wallet_balance"], w["equity"], w["available"], w["unrealised"]
        st = await maintenance.trade_totals(self)
        daily = equity - acc["day_start_equity"]
        return {
            "initial_balance": acc["initial_balance"], "balance": round(balance, 2), "wallet_live": bool(w),
            "equity": round(equity, 2), "unrealized_pnl": round(unreal, 2),
            "unrealized_pct": round(unreal / balance * 100, 2) if balance else 0,
            "used_margin": round(used, 2), "available": round(available, 2),
            "daily_pnl": round(daily, 2), "daily_pnl_pct": round(daily / acc["day_start_equity"] * 100, 2) if acc["day_start_equity"] else 0,
            "daily_paused": acc["daily_paused"], "total_trades": st["n"], "wins": st["wins"],
            "win_rate": round(st["wins"] / st["n"] * 100, 1) if st["n"] else 0,
            "realized_pnl": round(st["realized"], 2),
            "profit_factor": round(st["gw"] / abs(st["gl"]), 2) if st["gl"] else None,
            **cashflow.fields(acc, equity),
            "max_drawdown": round(acc["max_drawdown"], 2),
            "open_positions": len(positions), "mode": self.mode_label, "exchange_error": self.exchange_error,
            "exchange_synced": bool(w),
        }

    async def checkin(self, settings: Settings = None, summary: dict = None) -> dict:
        settings = settings or await self.get_settings()
        s = summary or await self.account_summary()
        acc = await self.db.account.find_one({"_id": "main"})
        since = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
        agg = await self.db.trades.aggregate([{"$match": {"closed_at": {"$gte": since}}}, {"$group": {
            "_id": None, "n": {"$sum": 1}, "pnl": {"$sum": "$pnl"},
            "wins": {"$sum": {"$cond": [{"$gt": ["$pnl", 0]}, 1, 0]}},
            "gw": {"$sum": {"$cond": [{"$gt": ["$pnl", 0]}, "$pnl", 0]}},
            "gl": {"$sum": {"$cond": [{"$lte": ["$pnl", 0]}, "$pnl", 0]}},
        }}]).to_list(1)
        a = agg[0] if agg else {"n": 0, "pnl": 0.0, "wins": 0, "gw": 0.0, "gl": 0.0}
        last30 = {"trades": a["n"], "pnl": round(a["pnl"], 2), "win_rate": round(a["wins"] / a["n"] * 100, 1) if a["n"] else 0,
                  "profit_factor": round(a["gw"] / abs(a["gl"]), 2) if a["gl"] else None,
                  "return_pct": round(a["pnl"] / (s["equity"] - a["pnl"]) * 100, 2) if s["equity"] - a["pnl"] > 0 else 0}
        days = (datetime.now(timezone.utc) - datetime.fromisoformat(acc["created_at"])).days
        rate = SCENARIOS.get(settings.plan_scenario, SCENARIOS["base"])["rate"]
        contrib = await plan_contributions(self.db, acc, settings, rate)
        return build_checkin(s, acc, last30, settings, rate, days, contributions=contrib)

    async def _monitor_loop(self):
        while True:
            try:
                await self._monitor_once()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.exception(f"monitor error: {e}")
            await asyncio.sleep(5)

    async def _monitor_once(self):
        tickers = await self.market.fetch_tickers()
        settings = await self.get_settings()
        ex = None
        if self.live and self.broker:
            try:
                ex = {x["symbol"]: x for x in await self.broker.positions()}
                self.exchange_error = None
            except Exception as e:
                self.exchange_error = str(e)[:160]
                logger.warning(f"positions sync: {e}")
            await self._bybit_health(ex is not None)
        local_syms = set()
        rules = trade_rules(settings)
        async for doc in self.db.positions.find():
            p = Position.from_mongo(doc)
            local_syms.add(p.symbol)
            if p.live:
                if ex is not None:
                    await self._sync_live_position(p, ex.get(p.symbol), tickers.get(p.symbol), settings, pos_rules(rules, p))
                continue
            t = tickers.get(p.symbol)
            if not t:
                continue
            await self._manage_paper_position(p, t["price"], pos_rules(rules, p))
        if ex:
            for sym in set(ex) - local_syms - self._external_warned:
                self._external_warned.add(sym)
                await self.log("RISK", f"{sym}: posición externa detectada en Bybit (no gestionada por el bot) · tamaño {ex[sym]['size']}")
        await monitor_shadows(self, tickers, rules)
        await maker.monitor_pending(self, tickers)
        await self._update_account_metrics(settings)
        if position_review.due(self, settings) or await position_review.manual_due(self, settings):
            await position_review.review_open_positions(self, settings, "USDT", "Bybit")
        elif shock := await position_review.btc_shock(self, settings):
            await position_review.review_open_positions(self, settings, "USDT", "Bybit", trigger=shock)
        await housekeeping.tick(self, settings)

    def _excursion(self, p: Position, price: float) -> dict:
        m = move_in_r(p.side, p.entry_price, p.initial_sl, price)
        return {"mfe_r": round(max(p.mfe_r, m), 3), "mae_r": round(max(p.mae_r, -m), 3)}

    async def _bybit_health(self, synced: bool):
        """REAL mode: one Telegram alert per Bybit outage (positions not answering for > bybit_alert_after_sec), reminder every 6 h, recovery notice."""
        event, dur = broker_health.transition(self.bybit, synced, self.exchange_error or "Bybit no responde", self.cfg.bybit_alert_after_sec)
        if event == "up":
            await self.log("INFO", f"Conexión con Bybit restablecida · estuvo sin respuesta {fmt_duration(dur)}")
            await self.tg(f"✅ <b>Conexión con Bybit restablecida</b> · estuvo sin respuesta {fmt_duration(dur)}. El bot vuelve a operar con normalidad.", "system")
        elif event:
            n = await self.db.positions.count_documents({"live": True})
            await self.log("ERROR", f"Bybit sin respuesta desde hace {fmt_duration(dur)} · {self.bybit['error']}")
            await self.tg(f"🔌 <b>Bybit {'sigue ' if event == 'remind' else ''}sin respuesta</b> · {fmt_duration(dur)} · {self.env}\n{self.bybit['error']}\n"
                     f"{n} posición(es) real(es) abiertas: siguen protegidas por su SL/TP en el exchange. El bot no abrirá nuevas operaciones hasta reconectar.\n"
                     "Si persiste, revisa el estado de Bybit y las credenciales en Ajustes → Bybit (Probar conexión).", "system")

    async def _manage_paper_position(self, p: Position, price: float, rules: dict):
        """One monitor tick for a PAPER position: exits, partial take-profit, trailing and MFE/MAE tracking."""
        updates = self._excursion(p, price)
        p.mfe_r, p.mae_r = updates["mfe_r"], updates["mae_r"]
        if p.exit_mode == "cross":  # Test cruce EMA: only the safety SL (no TP/partial/BE/trailing); the opposite cross is the normal exit
            if (price <= p.sl) if p.side == "long" else (price >= p.sl):
                await self.log("RISK", f"{p.symbol}: stop en breakeven del test cruce EMA alcanzado ({p.sl:.6g}) tras el cierre parcial" if p.breakeven else
                               f"{p.symbol}: SL de seguridad del test cruce EMA alcanzado ({p.sl:.6g}) · movimiento violento antes del cierre de vela")
                await self.close_position(p.id, p.sl, "BREAKEVEN" if p.breakeven else "SL")
                return
            updates.update(mark_price=price, unrealized_pnl=round(pnl(p.side, p.entry_price, price, p.qty), 4))
            if ema_partial_due(rules, p.side, p.entry_price, p.atr, price, p.partial_done):
                part = partial_qty(p.symbol, p.qty, EMA_PARTIAL_PCT)
                be = self._ema_be(p)
                net = 0.0
                if part > 0 and not await maintenance.claim_partial(self.db, ObjectId(p.id)):
                    return
                if part > 0:
                    exit_price = price * (1 - SLIPPAGE) if p.side == "long" else price * (1 + SLIPPAGE)
                    fee = exit_price * part * FEE_RATE
                    gross = pnl(p.side, p.entry_price, exit_price, part)
                    net = gross - fee
                    await self.db.account.update_one({"_id": "main"}, {"$inc": {"balance": net}})
                    updates.update(qty=round(p.qty - part, 8), margin=round(p.margin * (p.qty - part) / p.qty, 6), fees=round(p.fees + fee, 6),
                                   partial_gross=round(p.partial_gross + gross, 6), partial_fees=round(p.partial_fees + fee, 6), initial_qty=p.initial_qty or p.qty,
                                   unrealized_pnl=round(pnl(p.side, p.entry_price, price, p.qty - part), 4))
                    p.qty = updates["qty"]
                updates.update(partial_done=True, sl=be, breakeven=True)
                await self._announce_ema_partial(p, part, price, net, be, rules)
            await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
            return
        hit, reason = check_exit(p.side, p.sl, p.tp, price, price)
        if hit is not None:
            await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
            if reason == "SL" and p.breakeven:
                reason = "TRAILING"
            await self.close_position(p.id, price, reason)
            return
        updates.update(mark_price=price, unrealized_pnl=round(pnl(p.side, p.entry_price, price, p.qty), 4))
        if rules["partial_tp_enabled"] and not p.partial_done and p.mfe_r >= rules["partial_tp_r"]:
            part = partial_qty(p.symbol, p.qty, rules["partial_tp_pct"])
            if part > 0 and not await maintenance.claim_partial(self.db, ObjectId(p.id)):
                return
            if part > 0:
                exit_price = price * (1 - SLIPPAGE) if p.side == "long" else price * (1 + SLIPPAGE)
                fee = exit_price * part * FEE_RATE
                gross = pnl(p.side, p.entry_price, exit_price, part)
                await self.db.account.update_one({"_id": "main"}, {"$inc": {"balance": gross - fee}})
                updates.update(qty=round(p.qty - part, 8), margin=round(p.margin * (p.qty - part) / p.qty, 6), fees=round(p.fees + fee, 6),
                               partial_done=True, partial_gross=round(p.partial_gross + gross, 6), partial_fees=round(p.partial_fees + fee, 6), initial_qty=p.initial_qty or p.qty,
                               unrealized_pnl=round(pnl(p.side, p.entry_price, price, p.qty - part), 4))
                p.qty = updates["qty"]
                await self._announce_partial(p, part, exit_price, gross - fee, rules)
            else:
                updates["partial_done"] = True
                await self.log("RISK", f"{p.symbol}: cierre parcial omitido · el lote mínimo de Bybit no permite dividir la posición")
        if rules["trailing_enabled"] or rules["breakeven_enabled"]:
            new_sl, be = update_trailing(p.side, p.entry_price, p.sl, p.initial_sl, p.atr, price, rules["be_start_r"], rules["trail_start_r"], rules["trail_atr_mult"],
                                         be_enabled=be_allowed(rules, p.partial_done or updates.get("partial_done", False)), trail_enabled=rules["trailing_enabled"])
            if new_sl != p.sl:
                updates.update(sl=new_sl, breakeven=be)
                if be and not p.breakeven:
                    await self.log("RISK", f"{p.symbol}: stop movido a breakeven ({new_sl:.6g})")
        await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})

    @staticmethod
    def _ema_be(p: Position) -> float:
        return p.entry_price * (1 + 2 * FEE_RATE) if p.side == "long" else p.entry_price * (1 - 2 * FEE_RATE)

    async def _announce_ema_partial(self, p: Position, part: float, price: float, net: float, be: float, rules: dict):
        tag = "REAL " if p.live else ""
        k = rules["ema_test_partial_atr"]
        if part <= 0:
            await self.log("RISK", f"{p.symbol}: test cruce EMA a +{k:g}×ATR · cierre parcial omitido (el lote mínimo de Bybit no permite dividir) · SL movido a breakeven ({be:.6g})")
            return
        await self.log("ORDER", f"PARCIAL {tag}{p.side.upper()} {p.symbol} · {EMA_TEST_TAG}: cerrado {EMA_PARTIAL_PCT}% ({part:.6g}) @ {price:.6g} a +{k:g}×ATR · "
                                f"PnL {net:+.2f} USDT · resto {p.qty:.6g} con SL en breakeven ({be:.6g}) hasta el cruce contrario")
        await self.tg(f"🎯 <b>PARCIAL {tag}{p.side.upper()} {p.symbol}</b> · {EMA_TEST_TAG} @ {price:.6g} (+{k:g}×ATR)\n"
                 f"Cerrado {EMA_PARTIAL_PCT}% · PnL {net:+.2f} USDT · resto {p.qty:.6g} con SL en breakeven ({be:.6g}) hasta el cruce contrario", "orders")

    async def _ema_partial_live(self, p: Position, price: float, rules: dict, updates: dict):
        done = p.partial_done
        if ema_partial_due(rules, p.side, p.entry_price, p.atr, price, done):
            part = partial_qty(p.symbol, p.qty, EMA_PARTIAL_PCT)
            if part > 0:
                try:
                    r = await self.broker.close(p.symbol, p.side, part)
                    exit_price = r["exit"] or price
                    gross = pnl(p.side, p.entry_price, exit_price, part)
                    updates.update(qty=round(p.qty - part, 8), margin=round(p.margin * (p.qty - part) / p.qty, 6), fees=round(p.fees + r["fee"], 6),
                                   partial_done=True, partial_gross=round(p.partial_gross + gross, 6), partial_fees=round(p.partial_fees + r["fee"], 6), initial_qty=p.initial_qty or p.qty)
                    p.qty = updates["qty"]
                    done = True
                    await self._announce_ema_partial(p, part, exit_price, gross - r["fee"], self._ema_be(p), rules)
                except Exception as e:
                    await self.log("ERROR", f"{p.symbol}: cierre parcial REAL del test cruce EMA fallido · {str(e)[:120]}")
            else:
                done = updates["partial_done"] = True
                await self._announce_ema_partial(p, 0, price, 0.0, self._ema_be(p), rules)
        if done and not p.breakeven:
            be = self._ema_be(p)
            try:
                await self.broker.set_stop(p.symbol, be)
                updates.update(sl=be, breakeven=True)
                await self.log("RISK", f"{p.symbol}: stop REAL del test cruce EMA movido a breakeven ({be:.6g})")
            except Exception as e:
                await self.log("ERROR", f"{p.symbol}: no se pudo mover el stop a breakeven en Bybit · {str(e)[:120]}")

    async def _announce_partial(self, p: Position, part: float, exit_price: float, net: float, rules: dict):
        tag = "REAL " if p.live else ""
        await self.log("ORDER", f"PARCIAL {tag}{p.side.upper()} {p.symbol}: cerrado {rules['partial_tp_pct']}% ({part:.6g}) @ {exit_price:.6g} a +{rules['partial_tp_r']:g}R · "
                                f"PnL {net:+.2f} USDT · resto {p.qty:.6g} sigue con trailing")
        await self.tg(f"🎯 <b>PARCIAL {tag}{p.side.upper()} {p.symbol}</b> @ {exit_price:.6g} (+{rules['partial_tp_r']:g}R)\n"
                 f"Cerrado {rules['partial_tp_pct']}% · PnL {net:+.2f} USDT · resto {p.qty:.6g} con trailing", "orders")

    async def _sync_live_position(self, p: Position, ex: dict, ticker: dict, settings: Settings, rules: dict = None):
        rules = rules or trade_rules(settings)
        if not ex:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(p.opened_at)).total_seconds()
            if age < 20:
                return
            try:
                fresh = await self.broker.client.positions(p.symbol)
            except Exception as e:
                logger.warning(f"recheck {p.symbol}: {e}")
                return
            if fresh:
                ex = fresh[0]
            else:
                await self._close_live_from_exchange(p)
                return
        price = ex["mark"] or (ticker or {}).get("price") or p.mark_price
        updates = {"mark_price": price, "unrealized_pnl": round(ex["unrealised"], 4), **self._excursion(p, price)}
        p.mfe_r, p.mae_r = updates["mfe_r"], updates["mae_r"]
        if abs(ex["size"] - p.qty) > 1e-9:
            updates["qty"] = ex["size"]
        if p.exit_mode == "cross":  # Test cruce EMA: only the optional partial + breakeven rule on the exchange
            await self._ema_partial_live(p, price, rules, updates)
            await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
            return
        if rules["partial_tp_enabled"] and not p.partial_done and p.mfe_r >= rules["partial_tp_r"]:
            part = partial_qty(p.symbol, p.qty, rules["partial_tp_pct"])
            if part > 0:
                try:
                    r = await self.broker.close(p.symbol, p.side, part)
                    exit_price = r["exit"] or price
                    gross = pnl(p.side, p.entry_price, exit_price, part)
                    updates.update(qty=round(p.qty - part, 8), margin=round(p.margin * (p.qty - part) / p.qty, 6), fees=round(p.fees + r["fee"], 6),
                                   partial_done=True, partial_gross=round(p.partial_gross + gross, 6), partial_fees=round(p.partial_fees + r["fee"], 6), initial_qty=p.initial_qty or p.qty)
                    p.qty = updates["qty"]
                    await self._announce_partial(p, part, exit_price, gross - r["fee"], rules)
                except Exception as e:
                    await self.log("ERROR", f"{p.symbol}: cierre parcial REAL fallido · {str(e)[:120]}")
            else:
                updates["partial_done"] = True
                await self.log("RISK", f"{p.symbol}: cierre parcial omitido · el lote mínimo de Bybit no permite dividir la posición")
        if rules["trailing_enabled"] or rules["breakeven_enabled"]:
            new_sl, be = update_trailing(p.side, p.entry_price, p.sl, p.initial_sl, p.atr, price, rules["be_start_r"], rules["trail_start_r"], rules["trail_atr_mult"],
                                         be_enabled=be_allowed(rules, p.partial_done or updates.get("partial_done", False)), trail_enabled=rules["trailing_enabled"])
            if new_sl != p.sl and abs(new_sl - p.sl) / p.sl > 0.0005:
                try:
                    await self.broker.set_stop(p.symbol, new_sl)
                    updates.update(sl=new_sl, breakeven=be)
                    await self.log("RISK", f"{p.symbol}: stop REAL movido a {new_sl:.6g}{' (breakeven)' if be and not p.breakeven else ''}")
                except Exception as e:
                    await self.log("ERROR", f"{p.symbol}: no se pudo mover el stop en Bybit · {str(e)[:120]}")
        await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})

    async def _close_live_from_exchange(self, p: Position):
        async with self.lock:
            if not await self.db.positions.find_one({"_id": ObjectId(p.id)}):
                return
            cr = None
            try:
                cr = await self.broker.closed_result(p.symbol, p.opened_at, p.side, p.qty)
            except Exception as e:
                logger.warning(f"closed_pnl {p.symbol}: {e}")
            price = (cr or {}).get("exit") or p.mark_price
            fees = ((cr or {}).get("fee") or p.fees) + (p.partial_fees if cr else 0.0)
            net = (cr["pnl"] + p.partial_gross - p.partial_fees) if cr else pnl(p.side, p.entry_price, price, p.qty) + p.partial_gross - p.fees
            reason = "TP" if abs(price - p.tp) <= abs(price - p.sl) else ("TRAILING" if p.breakeven else "SL")
            if p.exit_mode == "cross":  # same labels as paper: initial stop, breakeven stop or trailed stop
                reason = "SL" if not p.breakeven or p.sl == p.initial_sl else "BREAKEVEN" if abs(p.sl - self._ema_be(p)) <= 1e-9 * p.entry_price else "TRAILING"
            await self.db.positions.delete_one({"_id": ObjectId(p.id)})
            trade = await self._record_trade(p, price, net, fees, reason)
        await self._announce_close(p, trade, reason)

    async def _record_trade(self, p: Position, price: float, net: float, fees: float, reason: str) -> Trade:
        tp_r = tp_in_r(p.side, p.entry_price, p.initial_sl, p.tp)
        mfe = max(p.mfe_r, move_in_r(p.side, p.entry_price, p.initial_sl, price))
        hold = (datetime.now(timezone.utc) - datetime.fromisoformat(p.opened_at)).total_seconds() / 60
        margin = p.margin * (p.initial_qty / p.qty) if p.initial_qty and p.qty else p.margin
        trade = Trade(symbol=p.symbol, side=p.side, strategy=p.strategy, entry_price=p.entry_price, exit_price=price,
                      qty=p.initial_qty or p.qty, leverage=p.leverage, margin=round(margin, 6), pnl=round(net, 4),
                      pnl_pct=round(net / margin * 100, 2) if margin else 0, fees=round(fees, 4),
                      reason=reason, opened_at=p.opened_at, live=p.live, horizon=p.horizon, entry_type=p.entry_type,
                      mfe_r=round(mfe, 2), mae_r=round(p.mae_r, 2), mfe_tp_pct=round(mfe / tp_r * 100, 1) if tp_r else 0.0,
                      partial_tp=p.partial_done and bool(p.partial_gross), hold_min=round(hold, 1),
                      sl=p.sl, tp=p.tp, initial_sl=p.initial_sl, atr=p.atr, breakeven=p.breakeven, signal_id=p.signal_id, order_id=p.order_id,
                      exit_mode=p.exit_mode, tags=[EMA_TEST_TAG] if p.exit_mode == "cross" else [])
        res = await self.db.trades.insert_one(trade.to_mongo())
        self._trade_totals = None
        trade.id = str(res.inserted_id)
        return trade

    async def _announce_close(self, p: Position, trade: Trade, reason: str):
        tag = "REAL " if p.live else ""
        await self.log("ORDER", f"CERRADA {tag}{p.side.upper()} {p.symbol} @ {trade.exit_price:.6g} · {reason} · PnL {trade.pnl:+.2f} USDT")
        await self.tg(f"{'✅' if trade.pnl >= 0 else '❌'} <b>CERRADA {tag}{p.side.upper()} {p.symbol}</b> @ {trade.exit_price:.6g} · {reason}\n"
                 f"PnL <b>{trade.pnl:+.2f} USDT</b> ({trade.pnl_pct:+.2f}%) · entrada {p.entry_price:.6g}", "orders")
        self._after_close(trade)

    async def _update_account_metrics(self, settings: Settings):
        s = await self.account_summary()
        if self.live and self.broker and not self.bybit["down_since"] and await cashflow.poll(self, "bybit", force=cashflow.jumped(self._last_equity, s["equity"])):
            s = await self.account_summary()
        self._last_equity = s["equity"]
        acc = await self.db.account.find_one({"_id": "main"})
        nd = float(acc.get("net_deposits") or 0.0)
        upd = {}
        if acc["day"] != today():
            upd.update(day=today(), day_start_equity=s["equity"], daily_paused=False)
            await self.log("INFO", f"Nuevo día de trading · equidad inicial ${s['equity']:,.2f}")
            c = await self.checkin(settings, s)
            await self.log("PLAN", c["message"] + (" · ".join([""] + c["warnings"]) if c["warnings"] else ""))
            await self.tg(f"📊 <b>Resumen diario</b>\nEquidad ${s['equity']:,.2f} ({s['total_return_pct']:+.2f}% total)\n"
                     f"PnL de ayer {s['daily_pnl']:+.2f} USDT ({s['daily_pnl_pct']:+.2f}%)\n"
                     f"{s['total_trades']} ops · acierto {s['win_rate']}% · PF {s['profit_factor'] or '—'} · DD máx {s['max_drawdown']}%\n"
                     f"{s['open_positions']} posiciones abiertas\n\n📋 {c['message']}", "daily")
            if c["ready_to_advance"] or c["warnings"]:
                await self.tg(f"📋 <b>Plan</b>: {c['message']}" + ("\n⚠️ " + "\n⚠️ ".join(c["warnings"]) if c["warnings"] else ""), "plan")
        elif not acc["daily_paused"] and s["daily_pnl_pct"] <= -settings.daily_loss_limit:
            upd["daily_paused"] = True
            await self.log("RISK", f"Límite de pérdida diaria ({settings.daily_loss_limit}%) alcanzado · nuevas entradas pausadas hasta mañana (UTC)")
            await self.tg(f"🛑 <b>Límite de pérdida diaria alcanzado</b> ({s['daily_pnl_pct']:+.2f}%). Nuevas entradas pausadas hasta mañana (UTC).", "orders")
        adj = s["equity"] - nd
        peak = max(acc["peak_equity"], adj)
        dd = (peak - adj) / peak * 100 if peak > 0 else 0
        upd.update(peak_equity=peak, max_drawdown=max(acc["max_drawdown"], dd))
        await self.db.account.update_one({"_id": "main"}, {"$set": upd})
        if time.time() - self._last_snapshot >= 60:
            self._last_snapshot = time.time()
            await self.db.equity.insert_one({"ts": now_iso(), "equity": s["equity"], "balance": s["balance"], "net_deposits": round(nd, 2)})

    async def live_size(self, symbol: str, entry: float, sl: float, risk_pct: float, leverage: int):
        """Order size on the real wallet; None (and _open_fail set) when below Bybit's minimum lot or margin."""
        w = await self.broker.wallet(max_age=0)
        lot = await self.broker.lot(symbol)
        inst = await self.broker.client.instrument(symbol)
        capital = w["wallet_balance"] or w["equity"]  # risk = N % of the account capital (wallet balance), not of the equity
        qty, margin = position_size(capital, w["available"], risk_pct, entry, sl, leverage, lot=lot, min_notional=float(inst.get("min_notional") or 5))
        if qty <= 0 or margin < 1:
            await self.log("RISK", f"{symbol}: tamaño por debajo del lote mínimo de Bybit ({lot[0]}) o margen insuficiente")
            self._open_fail = f"tamaño por debajo del lote mínimo de Bybit ({lot[0]}) o margen insuficiente"
            return None
        return {"qty": qty, "margin": margin, "equity": capital}

    async def _log_sizing(self, symbol, sig, qty, equity, risk_pct, entry, sl, tp):
        k = sig.get("atr_levels")
        await self.log("RISK", f"{symbol}: tamaño {qty:.6g} = capital {equity:.2f} × {risk_pct:g}% / distancia SL {abs(entry - sl):.6g} (riesgo {abs(entry - sl) * qty:.2f} USDT) · "
                               f"ATR {sig['atr']:.6g}" + (f" · SL {k[0]:g}×ATR · TP {k[1]:g}×ATR" if k else "") + f" · entrada {entry:.6g} · SL {sl:.6g} · TP {tp:.6g}")

    async def open_position(self, symbol: str, sig: dict, settings: Settings, signal_id: str, risk_factor: float = 1.0, risk_reason: str = "noticias",
                            horizon: str = "short", entry_type: str = "market", fill: dict = None, exit_mode: str = None, manage: dict = None,
                            pair_limit: bool = True, qty_override: float = None):
        """`pair_limit=False` (manual orders): a pair that already has a position can be opened again.
        `qty_override` (REAL): exact size, used for the excess when a manual opposite order flips a position.
        `fill` = an already executed maker order ({entry, qty, fee, order_id, link_id} in REAL; {entry} in PAPER): no new order is sent.
        `exit_mode="cross"` (Test cruce EMA): the SL/TP are virtual (sizing only), nothing is sent to Bybit and the position doesn't use a slot."""
        risk_factor = 1.0  # fixed-fractional risk: no filter may shrink the size
        risk_pct = settings.risk_per_trade
        cross = exit_mode == "cross"
        async with self.lock:
            open_docs = await self._open_and_pending(exclude_symbol=symbol)
            slot = None if cross else self._slot_block(open_docs, settings, horizon)
            # a REAL maker fill is already a live position: it must be recorded even if the cap was reached meanwhile
            if (pair_limit and symbol in [p["symbol"] for p in open_docs if not p.get("pending")]) or (slot and not (fill and self.live)):
                await self.log("RISK", f"{symbol}: apertura cancelada · {slot or 'par ya abierto'}")
                self._open_fail = slot or "par ya abierto"
                return None
            price = self.market.tickers.get(symbol, {}).get("price") or sig["price"]
            long = sig["side"] == "long"
            maker_fill = bool(fill) and entry_type == "maker"
            entry = fill["entry"] if maker_fill else (price * (1 + SLIPPAGE) if long else price * (1 - SLIPPAGE))
            sl = entry - (sig["price"] - sig["sl"])
            tp = entry + (sig["tp"] - sig["price"])
            fee_rate = MAKER_FEE if maker_fill else FEE_RATE
            if self.live:
                if not self.broker:
                    await self.log("ERROR", f"{symbol}: modo REAL sin credenciales de Bybit · orden no enviada")
                    self._open_fail = "modo REAL sin credenciales de Bybit"
                    return None
                if fill and fill.get("qty"):
                    r = {"entry": fill["entry"], "qty": fill["qty"], "fee": fill.get("fee") or 0.0, "order_id": fill.get("order_id"), "link_id": fill.get("link_id"), "filled": True}
                else:
                    if self.bybit["down_since"]:
                        await self.log("RISK", f"{symbol}: orden no enviada · Bybit sin respuesta ({self.bybit['error']})")
                        self._open_fail = "Bybit sin respuesta"
                        return None
                    try:
                        size = {"qty": qty_override, "equity": 0} if qty_override else await self.live_size(symbol, entry, sl, risk_pct, settings.leverage)
                        if not size:
                            return None
                        await self._log_sizing(symbol, sig, size["qty"], size["equity"], risk_pct, entry, sl, tp)
                        r = await self.broker.open(symbol, sig["side"], size["qty"], sl, None if cross else tp, settings.leverage)
                    except Exception as e:
                        await self.log("ERROR", f"{symbol}: orden REAL rechazada por Bybit · {str(e)[:160]}")
                        await self.tg(f"⚠️ <b>Orden REAL rechazada · {symbol}</b>\n{str(e)[:300]}", "orders")
                        self._open_fail = f"orden REAL rechazada: {str(e)[:120]}"
                        return None
                entry, qty, fee = (r["entry"] or entry), r["qty"], r["fee"]
                margin = qty * entry / settings.leverage
                pos = Position(symbol=symbol, side=sig["side"], strategy=sig["strategy"], entry_price=entry, qty=qty, initial_qty=qty,
                               leverage=settings.leverage, margin=margin, sl=sl, tp=tp, initial_sl=sl, atr=sig["atr"],
                               fees=fee, mark_price=price, signal_id=signal_id, live=True, order_id=r["order_id"], link_id=r["link_id"],
                               horizon=horizon, entry_type=entry_type, exit_mode=exit_mode, manage=manage)
                res = await self.db.positions.insert_one(pos.to_mongo())
                pos.id = str(res.inserted_id)
                if not r["filled"]:
                    await self.log("RISK", f"{symbol}: orden enviada (id {r['order_id']}) pero sin confirmación de llenado · se sincronizará con Bybit")
            else:
                s = await self.account_summary()
                qty, margin = position_size(s["balance"], s["available"], risk_pct, entry, sl, settings.leverage, symbol)  # risk on the capital (balance)
                if qty <= 0 or margin < 1:
                    await self.log("RISK", f"{symbol}: tamaño por debajo del lote mínimo de Bybit o margen insuficiente · aumenta capital o riesgo")
                    self._open_fail = "tamaño por debajo del lote mínimo de Bybit o margen insuficiente"
                    return None
                await self._log_sizing(symbol, sig, qty, s["balance"], risk_pct, entry, sl, tp)
                fee = entry * qty * fee_rate
                pos = Position(symbol=symbol, side=sig["side"], strategy=sig["strategy"], entry_price=entry, qty=qty, initial_qty=qty,
                               leverage=settings.leverage, margin=margin, sl=sl, tp=tp, initial_sl=sl, atr=sig["atr"],
                               fees=fee, mark_price=price, signal_id=signal_id, horizon=horizon, entry_type=entry_type, exit_mode=exit_mode, manage=manage)
                res = await self.db.positions.insert_one(pos.to_mongo())
                pos.id = str(res.inserted_id)
                await self.db.account.update_one({"_id": "main"}, {"$inc": {"balance": -fee}})
        if signal_id:
            try:
                await self.db.signals.update_one({"_id": ObjectId(signal_id)}, {"$set": {"executed": True}})
            except Exception:
                pass
        tag = "REAL " if self.live else ""
        reduced = f" · tamaño reducido al {int(risk_factor * 100)}% por {risk_reason}" if risk_factor < 1 else ""
        how = {"maker": " · entrada límite maker (comisión 0,02 %)", "market_fallback": " · a mercado tras no llenarse la orden límite"}.get(entry_type, "")
        lp = " · LARGO PLAZO" if horizon == "long" else ""
        levels = f"SL de seguridad {sl:.6g} · sin TP · cierre en el cruce contrario · ⚠️ {EMA_TEST_TAG}" if cross else f"SL {sl:.6g} · TP {tp:.6g}"
        await self.log("ORDER", f"ABIERTA {tag}{sig['side'].upper()} {symbol} @ {entry:.6g} · qty {qty:.6g} · {settings.leverage}x · {levels}{reduced}{how}{lp}")
        await self.tg(f"{'🟢' if long else '🔴'} <b>ABIERTA {tag}{sig['side'].upper()} {symbol}</b> @ {entry:.6g}{lp}\n"
                 f"Cantidad {qty:.6g} · {settings.leverage}x · margen ${margin:,.2f}\n{levels}\n"
                 f"Estrategia: {STRATEGY_INFO.get(sig['strategy'], {}).get('name', sig['strategy'])}{reduced}{how}", "orders")
        return pos

    close_partial = manual_ops.bybit_close_partial

    async def close_position(self, pos_id: str, price: float = None, reason: str = "MANUAL"):
        async with self.lock:
            doc = await self.db.positions.find_one({"_id": ObjectId(pos_id)})
            if not doc:
                return None
            p = Position.from_mongo(doc)
            if p.live:
                if not self.broker:
                    await self.log("ERROR", f"{p.symbol}: cierre REAL imposible · sin credenciales de Bybit")
                    return None
                try:
                    r = await self.broker.close(p.symbol, p.side, p.qty)
                except Exception as e:
                    await self.log("ERROR", f"{p.symbol}: cierre REAL fallido · {str(e)[:160]}")
                    return None
                await asyncio.sleep(0.8)
                cr = None
                try:
                    cr = await self.broker.closed_result(p.symbol, p.opened_at, p.side, p.qty)
                except Exception as e:
                    logger.warning(f"closed_pnl {p.symbol}: {e}")
                price = (cr or {}).get("exit") or r["exit"] or self.market.tickers.get(p.symbol, {}).get("price") or p.mark_price
                fees = ((cr or {}).get("fee") or (p.fees + r["fee"])) + (p.partial_fees if cr else 0.0)
                net = (cr["pnl"] + p.partial_gross - p.partial_fees) if cr else pnl(p.side, p.entry_price, price, p.qty) + p.partial_gross - p.fees - r["fee"]
                await self.db.positions.delete_one({"_id": ObjectId(pos_id)})
            else:
                await self.db.positions.delete_one({"_id": ObjectId(pos_id)})
                price = price or self.market.tickers.get(p.symbol, {}).get("price") or p.mark_price
                if reason != "TP":
                    price = price * (1 - SLIPPAGE) if p.side == "long" else price * (1 + SLIPPAGE)
                exit_fee = price * p.qty * FEE_RATE
                gross = pnl(p.side, p.entry_price, price, p.qty)
                net = gross + p.partial_gross - p.fees - exit_fee
                fees = p.fees + exit_fee
                await self.db.account.update_one({"_id": "main"}, {"$inc": {"balance": gross - exit_fee}})
            trade = await self._record_trade(p, price, net, fees, reason)
        await self._announce_close(p, trade, reason)
        return trade

    async def _scan_loop(self):
        await candle_scan_loop(self)

    overext_filter = True  # overextension.py hard filter (Labs turns it off)
    followups = True  # 1h follow-up scans (followup.py); Bybit Labs turns them off with candle_only

    async def scan_once(self, settings: Settings, normal: bool = True, followup: tuple = None):
        """`normal` = candle-close scan (strategies + rules/AI). False = in-between tick: only the exits of positions left from the removed «Test cruce EMA».
        `followup` = (k, n): intra-hour follow-up scan k of n · re-checks the closed-candle signals with the live 1h candle in the AI context."""
        skip = set()
        if followup:
            skip = await fu_mod.pairs_to_skip(self, settings)
            if skip is None:
                await self.log("SCAN", f"Seguimiento {followup[0]}/{followup[1]} omitido · máximo de posiciones alcanzado ({settings.max_positions})")
                return
        self.scanning = True
        found = 0
        htf_tf = HTF[settings.timeframe]
        # the «Test cruce EMA» no longer opens trades in this bot; pairs with a position left from it keep being scanned so the opposite cross can still close them
        open_test = {d["symbol"] for d in await self.db.positions.find({"exit_mode": "cross"}, {"symbol": 1}).to_list(100)}
        try:
            for symbol in list(dict.fromkeys([*settings.symbols, *open_test])):
                try:
                    params = settings.symbol_params.get(symbol) or {}
                    if followup and symbol in skip and symbol not in open_test:
                        continue  # position open or already opened in this pair this hour
                    df = build_df(await self.market.fetch_klines(symbol, settings.timeframe, 300, cache_sec=0 if normal or followup else 8), int(params.get("atr_period", 14)))
                    i = len(df) - 2
                    row = df.iloc[i]
                    htf = None
                    if settings.htf_filter:
                        htf = htf_trend(build_df(await self.market.fetch_klines(symbol, htf_tf, 200, cache_sec=120)))
                    if self.running:
                        await self._exit_on_cross(symbol, df, i)
                    if symbol not in settings.symbols:
                        continue  # only scanned for the exit of a leftover test position
                    sig = evaluate(df, i, settings.strategy, htf, {**params, **atr_params(settings)}, settings.signal_mode, settings.disabled_strategies)
                    self.analysis[symbol] = {
                        "trend": trend_label(row), "rsi": round(float(row["rsi"]), 1),
                        "macd_hist": float(row["macd_hist"]), "adx": round(float(row["adx"]), 1),
                        "htf": htf, "signal": sig["side"] if sig else None,
                        "signal_strategy": sig["strategy"] if sig else None, "updated_at": now_iso(),
                    }
                    if sig and self.running and normal:
                        found += 1
                        await self._handle_signal(symbol, sig, settings, df, htf, htf_tf)
                    elif sig and self.running and followup and symbol not in skip:
                        found += 1
                        live = fu_mod.live_candle(df, (self.market.tickers.get(symbol) or {}).get("price"), tf=settings.timeframe)
                        await self._handle_signal(symbol, sig, settings, df, htf, htf_tf, followup=followup, live=live)
                except Exception as e:
                    logger.exception(f"scan {symbol}")
                    await self.log("ERROR", f"{symbol}: {e}")
            if normal:
                found += await self._scan_slow(settings)
            self.last_scan = now_iso()
            if self.running and normal:
                await self.log("SCAN", f"Escaneo {settings.timeframe} completado · {len(settings.symbols)} pares · {found} señales")
            elif self.running and followup:
                await self.log("SCAN", f"Seguimiento {followup[0]}/{followup[1]} (vela 1h en curso) · {len(set(settings.symbols) - skip)} pares revisados · {found} señales sin ejecutar re-evaluadas")
        finally:
            self.scanning = False

    close_beyond_exit_ema = False  # Bybit Labs: an EMA-cross trade also leaves when a candle CLOSES on the wrong side of the EMA27
    sessions_filter = False  # Bybit Labs: test entries only inside the selected forex sessions

    async def _exit_on_cross(self, symbol: str, df, i: int, tf: str = None, settings: Settings = None):
        """Strategy exits decided at candle close (ema_cross / ema_test: the EMAs crossed back against the position; labs: the candle closed beyond the EMA27)."""
        row = df.iloc[i]
        self.ema27[symbol] = float(row["ema27"])
        closed_ms = int(row["ts"]) + TF_SECONDS[tf] * 1000 if tf else 0
        candle_rule = not settings or ema27_touch.candle_close_rule_on(settings)
        async for d in self.db.positions.find({"symbol": symbol, "strategy": {"$in": list(EXIT_ON_CROSS)}}, {"_id": 1, "side": 1, "strategy": 1, "opened_at": 1}):
            beyond = (self.close_beyond_exit_ema and candle_rule and tf and d["strategy"] == EMA_TEST and closed_beyond_exit_ema(d["side"], row)
                      and closed_ms > datetime.fromisoformat(d["opened_at"]).timestamp() * 1000)  # only candles that closed after the entry
            if beyond and not exit_signal(d["strategy"], d["side"], row):
                await self.log("INFO", f"{symbol}: la vela cerró {'por debajo' if d['side'] == 'long' else 'por encima'} de la EMA27 ({float(row['ema27']):.6g}) con la posición {d['side'].upper()} abierta · cierre por la regla «cierre de vela al otro lado de la EMA27»")
                await self.close_position(str(d["_id"]), None, CLOSE_EMA_REASON)
            elif exit_signal(d["strategy"], d["side"], row):
                await self.log("INFO", f"{symbol}: las EMAs volvieron a cruzarse en contra de la posición {d['side'].upper()} · cierre por regla de la estrategia"
                               + (" (test cruce EMA: se invierte si el test sigue activo)" if d["strategy"] == EMA_TEST else ""))
                await self.close_position(str(d["_id"]), None, EXIT_REASON)

    async def _handle_test_signal(self, symbol: str, sig: dict, settings: Settings, df):
        """«Test cruce EMA 9/21»: stop-and-reverse on the raw cross. Immune to AI approval, funnel, market gates and «Máx. posiciones»;
        only the daily-loss limit and one position per pair apply. The opposite position was already closed by _exit_on_cross."""
        key = f"{symbol}:{EMA_TEST}:{sig['side']}:{sig['key_ts']}"
        if key in self.signal_keys or await self.db.signals.find_one({"key": key}, {"_id": 1}):
            return
        self.signal_keys.add(key)
        signal = Signal(symbol=symbol, side=sig["side"], strategy=EMA_TEST, timeframe=settings.timeframe, price=sig["price"], sl=sig["sl"], tp=sig["tp"],
                        score=sig["score"], reasons=sig["reasons"], indicators=sig["indicators"], key=key, ai_decision="SIN_IA",
                        ai_reasoning="Test cruce EMA 9/21: entrada directa por cruce, inmune a la aprobación de la IA", context={"exit_mode": "cross"})
        acc = await self.account_summary()
        open_syms = [p["symbol"] for p in await self._open_and_pending()]
        wk = bool(getattr(settings, "weekdays_only", False))
        out_of_session = self.sessions_filter and not in_sessions_clock(settings.sessions_allowed, weekdays_only=wk)
        block = ("límite de pérdida diaria alcanzado" if acc["daily_paused"] else "ya existe una posición abierta en el par" if symbol in open_syms
                 else "Bybit sin respuesta · sin conexión con el exchange" if self.live and self.bybit["down_since"]
                 else "fin de semana (solo lunes a viernes)" if out_of_session and wk and datetime.now(timezone.utc).weekday() >= 5
                 else f"fuera de las sesiones permitidas ({session_names(settings.sessions_allowed) or 'ninguna'})" if out_of_session
                 else await ai_advisor.balance_block() if self.ai_gate else None)
        if block:
            signal.ai_decision, signal.note = "BLOQUEADA", f"Bloqueada por riesgo: {block}"
            await self.db.signals.insert_one(signal.to_mongo())
            await self.log("RISK", f"{symbol}: cruce EMA (test) no operado · {block}")
            return
        res = await self.db.signals.insert_one(signal.to_mongo())
        await self.log("SIGNAL", f"{symbol} {sig['side'].upper()} · Test cruce EMA 9/21 · {sig['reasons'][0]}")
        await self.open_position(symbol, sig, settings, str(res.inserted_id), exit_mode="cross")

    def slow_active(self, settings: Settings) -> list:
        if settings.strategy != "all":
            return [settings.strategy] if settings.strategy in SLOW_KEYS else []
        return [k for k in SLOW_KEYS if k not in settings.disabled_strategies]

    async def _scan_slow(self, settings: Settings) -> int:
        """Long-horizon strategies run on their own timeframe (1d / 4h) with candles cached 10 min; one signal per closed candle."""
        found = 0
        for key in self.slow_active(settings):
            info = SLOW_INFO[key]
            for symbol in settings.symbols:
                try:
                    params = settings.symbol_params.get(symbol) or {}
                    rows = await self.market.fetch_history(symbol, info["tf"], info["bars"], cache_sec=600)
                    if len(rows) < 215:
                        continue
                    df = build_df(rows, int(params.get("atr_period", 14)))
                    sig = evaluate_slow(df, len(df) - 2, key, params)
                    if sig:
                        self.analysis.setdefault(symbol, {})["slow_signal"] = f"{key}:{sig['side']}"
                        if self.running:
                            found += 1
                            await self._handle_signal(symbol, sig, settings, df, None, info["tf"], horizon="long", tf=info["tf"])
                except Exception as e:
                    logger.exception(f"slow scan {symbol} {key}")
                    await self.log("ERROR", f"{symbol} ({info['name']}): {e}")
        return found

    def _slot_block(self, open_docs: list, settings: Settings, horizon: str):
        """Long-horizon positions have their own cap and do not count towards «Máx. posiciones». `open_docs` includes pending maker entries."""
        same = [p for p in open_docs if (p.get("horizon") or "short") == horizon and p.get("exit_mode") != "cross"]  # test positions use no slot
        cap = settings.max_long_positions if horizon == "long" else settings.max_positions
        if len(same) >= cap:
            return f"máximo de posiciones de {HORIZON_LABEL[horizon]} alcanzado ({cap})"
        return None

    async def _open_and_pending(self, exclude_symbol: str = None) -> list:
        docs = await self.db.positions.find({}, {"symbol": 1, "horizon": 1, "exit_mode": 1}).to_list(100)
        q = {"symbol": {"$ne": exclude_symbol}} if exclude_symbol else {}
        docs += [{**d, "pending": True} for d in await self.db.pending_entries.find(q, {"symbol": 1, "horizon": 1}).to_list(100)]
        return docs

    async def _d1_trend(self, symbol: str):
        try:
            return htf_trend(build_df(await self.market.fetch_klines(symbol, "1d", 200, cache_sec=3600)))
        except Exception:
            return None

    async def _handle_signal(self, symbol, sig, settings: Settings, df, htf, htf_tf, horizon: str = "short", tf: str = None, followup: tuple = None, live: dict = None):
        """Every detected signal is opened. Only gates: risk limits (one position per pair, slots, daily loss, exchange down) and the learned rules.
        `followup`/`live`: intra-hour re-check of a closed-candle signal with the forming 1h candle (no shadow trades, blocks only logged)."""
        key = f"{symbol}:{sig['strategy']}:{sig['side']}:{sig['key_ts']}" + (f":seg{followup[0]}" if followup else "")
        if key in self.signal_keys:
            return
        self.signal_keys.add(key)
        shadow = _no_shadow if followup else open_shadow
        tag = f" · seguimiento {followup[0]}/{followup[1]} ({live['label']})" if followup else ""
        tf = tf or settings.timeframe
        name = STRATEGY_INFO[sig["strategy"]]["name"]
        await self.log("SIGNAL", f"{symbol} {sig['side'].upper()} · {name} · {sig['score']} confirmaciones" + (" · largo plazo" if horizon == "long" else "") + tag)
        acc = await self.account_summary()
        open_docs = await self._open_and_pending()
        open_syms = [p["symbol"] for p in open_docs]
        block = None
        if symbol in open_syms:
            block = "ya existe una posición abierta (o una orden límite en espera) en el par"
        elif self._slot_block(open_docs, settings, horizon):
            block = self._slot_block(open_docs, settings, horizon)
        elif acc["daily_paused"]:
            block = "límite de pérdida diaria alcanzado"
        elif self.live and self.bybit["down_since"]:
            block = "Bybit sin respuesta · sin conexión con el exchange"
        else:
            block = await ai_advisor.balance_block()
        t0 = self.market.tickers.get(symbol, {})
        closes = df["close"].iloc[-22:-1]
        context = {"mode": "REAL" if self.live else "PAPER", "htf_tf": htf_tf, "htf_trend": {1: "ALCISTA", -1: "BAJISTA", 0: "NEUTRAL"}.get(htf, "N/D"),
                   "horizon": horizon, "signal_tf": tf, "entry_order_type": settings.entry_order_type,
                   "price_now": t0.get("price"), "change_24h": t0.get("change_pct"), "funding_rate": t0.get("funding_rate"), "funding_interval_h": t0.get("funding_interval_h", 8),
                   "open_positions": len(open_syms), "max_positions": settings.max_positions, "daily_pnl_pct": acc["daily_pnl_pct"], "equity": acc["equity"],
                   "recent_changes": [round(x, 3) for x in (closes.pct_change().dropna() * 100).tolist()],
                   "price_action": price_action.from_df(df, sig["side"], sig["price"], sig["indicators"].get("atr", 0), sig["sl"], sig["tp"], upto=len(df) - 1),
                   **({"live_candle": live, "scan": f"seguimiento {followup[0]}/{followup[1]}"} if followup else {})}
        guard = horizon == "short" and sig.get("exit_mode") != "cross"
        if guard:
            context["d1_trend"] = price_action.TREND_TXT.get(d1 := await self._d1_trend(symbol), "N/D")
            context["price_action"] = price_action.refine(df, sig, context["price_action"], htf_tf, htf, d1)
            block = block or price_action.late_entry(sig["side"], sig["price"], t0.get("price"), sig.get("atr"))
        if sig.get("exit_mode") != "cross" and self.overext_filter:
            block = block or overextension.check(df, sig["side"]) or overextension.swing_block(context["price_action"], sig["side"])  # before any AI call
        signal = Signal(symbol=symbol, side=sig["side"], strategy=sig["strategy"], timeframe=tf,
                        price=sig["price"], sl=sig["sl"], tp=sig["tp"], score=sig["score"], reasons=sig["reasons"],
                        indicators=sig["indicators"], ai_decision="SIN_IA", key=key, context=context)
        if block and followup:
            await self.log("FILTER", f"{symbol}: señal {sig['strategy']} {sig['side'].upper()} sigue sin ejecutarse{tag} · {block}")
            return
        if block:
            swing = block.startswith(overextension.SWING_PREFIX)
            late = "entrada tardía" in block or "sobreextensión" in block or swing
            await self.log("FILTER" if late else "RISK", f"{symbol}: señal {sig['strategy']} {sig['side'].upper()} {'generada y DESCARTADA' if late else 'descartada'} · {block}")
            ox = "sobreextensión" in block
            signal.ai_decision, signal.note = ("SOBREEXTENSION", block) if ox else ("SWING_CERCANO", block) if swing else ("BLOQUEADA", f"Bloqueada por riesgo: {block}")
            res = await self.db.signals.insert_one(signal.to_mongo())
            await shadow(self, str(res.inserted_id), symbol, sig, settings, signal.ai_decision, acc["balance"], horizon=horizon)
            return

        approve, rule = True, None
        rules = await ai_rules.active(self.db, symbol, sig["side"], sig["strategy"])
        if not rules:
            signal.ai_reasoning = "Sin reglas aprendidas activas: entrada directa"
        else:
            try:
                res = await ai_funnel.rules_check_retry(symbol, tf, sig, context, rules)
                signal.ai_stage, signal.ai_model, signal.ai_ms = 1, res["model"], res["ms"]
                if res["violates"]:
                    rule, approve = res["rule"], False
                    signal.ai_decision, signal.ai_reasoning = "RECHAZADA", f"Regla incumplida: «{rule['text']}» · {res['reason']}"
                    await ai_rules.hit(self.db, rule["id"])
                else:
                    signal.ai_decision, signal.ai_reasoning = "APROBADA", f"No incumple ninguna de las {len(rules)} reglas aprendidas"
                    signal.ai_adjusted_sl, signal.ai_adjusted_tp = res["sl"], res["tp"]
                    change = ai_funnel.apply_rule_levels(sig, res["sl"], res["tp"])
                    if change:
                        signal.sl, signal.tp, signal.default_sl, signal.default_tp, signal.ai_levels_applied = sig["sl"], sig["tp"], sig["default_sl"], sig["default_tp"], True
                        signal.ai_reasoning += f" · niveles ajustados por lo aprendido: {change}" + (f" · {res['reason']}" if res["reason"] else "")
                    elif res["sl"] or res["tp"]:
                        signal.ai_reasoning += f" · ajuste propuesto descartado (R:R menor a {ai_funnel.RULE_MIN_RR} o stop más corto): se usan los niveles de la estrategia"
            except Exception as e:
                logger.exception("rules check")
                approve, signal.ai_decision = False, "BLOQUEADA"
                if ai_advisor.classify(e)[0] == "balance":
                    signal.note = f"Bloqueada: {ai_advisor.BALANCE_BLOCK}"
                else:
                    signal.note = f"Bloqueada por seguridad (IA sin respuesta tras {len(ai_funnel.RULES_RETRY_DELAYS) + 1} intentos: {(str(e).strip() or type(e).__name__)[:100]}) · fail-safe activo"
                await self.log("AI_EVAL", f"{symbol}: señal descartada · {signal.note}")
            else:
                await self.log("AI_EVAL", f"{symbol}: {signal.ai_reasoning or signal.note}" + (f" · {signal.ai_model} · {signal.ai_ms} ms" if signal.ai_model else ""))
            if rule:
                await self.tg(f"📚 <b>{symbol} {sig['side'].upper()} bloqueada por regla</b>\n{signal.ai_reasoning[:300]}", "ai")
        res = await self.db.signals.insert_one(signal.to_mongo())
        sid = str(res.inserted_id)
        late = price_action.late_entry(sig["side"], sig["price"], self.market.tickers.get(symbol, {}).get("price"), sig.get("atr")) if approve and guard else ""
        if late:  # the price ran while the rules were being checked: nothing is sent to the exchange
            await self.log("FILTER", f"{symbol}: señal {sig['strategy']} {sig['side'].upper()} generada y DESCARTADA · {late}")
            await self.db.signals.update_one({"_id": res.inserted_id}, {"$set": {"note": f"No ejecutada: {late}"}})
            await shadow(self, sid, symbol, sig, settings, "NO_EJECUTADA", acc["balance"], horizon=horizon)
        elif approve:
            self._open_fail = None
            if settings.entry_order_type == "maker":
                pos = await maker.queue_entry(self, symbol, sig, settings, sid, 1.0, "", horizon, tf)
            else:
                pos = await self.open_position(symbol, sig, settings, sid, horizon=horizon)
            if not pos:
                reason = self._open_fail or "apertura cancelada"
                await self.db.signals.update_one({"_id": res.inserted_id}, {"$set": {"note": f"No ejecutada: {reason}"}})
                await shadow(self, sid, symbol, sig, settings, "NO_EJECUTADA", acc["balance"], horizon=horizon)
        else:
            await shadow(self, sid, symbol, sig, settings, "REGLA" if rule else "BLOQUEADA", acc["balance"], horizon=horizon, rule_id=rule["id"] if rule else None)
