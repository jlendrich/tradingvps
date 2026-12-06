"""Bybit Lab: paper-only clone of the crypto engine for strategy research. It trades ONLY the «Test cruce EMA 9/21» mode, has its own
collections (lab_*) and shares the market data of the main Bybit bot. No REAL mode, no AI, no news, no regular strategies."""
import asyncio
from datetime import datetime, timezone
import time
from fastapi import APIRouter, Depends, HTTPException, Query
from bson import ObjectId

import chart
import notify
from engine import TradingEngine
from fx.engine_core import PrefixedDB
import lab_presets
from models import ema_settings_for, Settings, SettingsUpdate, Position, Trade, Signal, LogEntry, ResetRequest, BacktestRequest, EMA_SYMBOL_KEYS, AVAILABLE_SYMBOLS, TIMEFRAMES, now_iso
from market import TF_SECONDS
from indicators import build_df, trend_label
from strategies import ema_test, ema_test_params, simple_cross, exit_signal, ema9_slope_atr, slope_against, EMA_TEST, EXIT_REASON, SLOPE_REASON, STRATEGY_INFO
from backtest import run_backtest, simulate, simple_cross_signals
from risk import trade_rules, pnl, partial_qty, FEE_RATE, SLIPPAGE
from fx import risk as fx_risk
import maintenance
import cashflow
import logging
import ema27_touch
import history
from risk import c2_exit_rules
from fx.market import SESSIONS, next_sessions_open
from lab_live import LabBybitStore, LabBybitConfig, add_live_routes
from performance import performance

NAME = "Bybit Lab"
DEFAULT_PAIRS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"]

logger = logging.getLogger(__name__)
OUT_OF_PLAN_REASON = "FUERA_PLAN"
LIVE_LABS = ("lab", "lab4h", "cripto2")
SIMPLE_CROSS_LABS = ("cripto2",)  # entry on any new EMA9/21 cross (live or closed candle), fixed USDT size, SL at N×R


class LabEngine(TradingEngine):
    overext_filter = False  # the over-extension filter is for Bybit and HotForex only

    def _exit_unit(self, p: Position, rules: dict):
        """(rules, distance unit, label) of the partial / trailing / breakeven: ATR in the Labs, 1R in Cripto Bot 2."""
        if not self.simple_cross:
            return rules, p.atr, "×ATR"
        r = p.r_dist or abs(p.entry_price - p.initial_sl) / (rules.get("c2_sl_r") or 1)
        return c2_exit_rules(rules), r, "R"

    async def _manage_paper_position(self, p: Position, price: float, rules: dict):
        """EMA-cross trades: three independent exits, as in Pepperstone · partial N % at +N×ATR, trailing N×ATR from the entry, breakeven at +N×ATR."""
        if p.exit_mode != "cross":
            return await super()._manage_paper_position(p, price, rules)
        updates = self._excursion(p, price)
        if (price <= p.sl) if p.side == "long" else (price >= p.sl):
            reason = "SL" if p.sl == p.initial_sl else "BREAKEVEN" if p.sl == self._ema_be(p) else "TRAILING"
            await self.log("RISK", f"{p.symbol}: stop del cruce EMA alcanzado ({p.sl:.6g}) · {reason}")
            await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
            await self.close_position(p.id, p.sl, reason)
            return
        updates.update(mark_price=price, unrealized_pnl=round(pnl(p.side, p.entry_price, price, p.qty), 4))
        if not self.simple_cross and await ema27_touch.apply(self, p, price, rules, updates, updates["unrealized_pnl"] - p.fees):
            return
        rules, unit, u = self._exit_unit(p, rules)
        ex = fx_risk.ema_exits(rules, p.side, p.entry_price, unit, price, p.sl, self._ema_be(p), p.partial_done)
        if ex["partial"]:
            pct, k = rules["ema_partial_pct"], rules["ema_partial_at_atr"]
            part = partial_qty(p.symbol, p.qty, pct)
            updates["partial_done"] = True
            if part <= 0 or part >= p.qty:
                await self.log("RISK", f"{p.symbol}: +{k:g}{u} alcanzado · cierre parcial del {pct:g}% omitido (el lote mínimo no permite dividir la posición)")
            elif await maintenance.claim_partial(self.db, ObjectId(p.id)):
                exit_price = price * (1 - SLIPPAGE) if p.side == "long" else price * (1 + SLIPPAGE)
                fee = exit_price * part * FEE_RATE
                gross = pnl(p.side, p.entry_price, exit_price, part)
                await self.db.account.update_one({"_id": "main"}, {"$inc": {"balance": gross - fee}})
                rest = round(p.qty - part, 8)
                updates.update(qty=rest, margin=round(p.margin * rest / p.qty, 6), fees=round(p.fees + fee, 6), partial_gross=round(p.partial_gross + gross, 6),
                               partial_fees=round(p.partial_fees + fee, 6), initial_qty=p.initial_qty or p.qty, unrealized_pnl=round(pnl(p.side, p.entry_price, price, rest), 4))
                p.qty = rest
                msg = f"cerrado {pct:g}% ({part:.6g}) @ {exit_price:.6g} a +{k:g}{u} · PnL {gross - fee:+.2f} USDT · resto {rest:.6g}"
                await self.log("ORDER", f"PARCIAL {p.side.upper()} {p.symbol} · {msg}")
                await self.tg(f"🎯 <b>PARCIAL {p.side.upper()} {p.symbol}</b>\n{msg[0].upper() + msg[1:]}", "orders")
            else:
                return
        if ex["sl"] is not None and ex["sl"] != p.sl:
            updates.update(sl=ex["sl"], breakeven=True)
            if ex["why"] == "breakeven":
                await self.log("RISK", f"{p.symbol}: +{rules['ema_be_atr']:g}{u} alcanzado · stop movido a breakeven ({ex['sl']:.6g})")
        await self.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})

    async def _ema_partial_live(self, p: Position, price: float, rules: dict, updates: dict):
        """REAL: the same three exits on Bybit · partial = reduce-only market close, breakeven / trailing = move the position stop."""
        p.qty = updates.get("qty", p.qty)  # size just read from the exchange
        if not self.simple_cross and await ema27_touch.apply(self, p, price, rules, updates, pnl(p.side, p.entry_price, price, p.qty) - p.fees):
            return
        rules, unit, u = self._exit_unit(p, rules)
        ex = fx_risk.ema_exits(rules, p.side, p.entry_price, unit, price, p.sl, self._ema_be(p), p.partial_done)
        if ex["partial"] and time.time() - self._partial_fail.get(p.id, 0) < 60:
            ex["partial"] = False  # a failed REAL partial is retried at most once a minute
        if ex["sl"] is not None and ex["why"] == "trailing" and abs(ex["sl"] - p.sl) / p.sl <= 0.0005:
            ex["sl"] = None  # trailing: no Bybit amend for moves under 0.05 % (rate limits)
        if ex["partial"]:
            pct, k = rules["ema_partial_pct"], rules["ema_partial_at_atr"]
            part = partial_qty(p.symbol, p.qty, pct, await self.broker.lot(p.symbol))
            updates["partial_done"] = True
            if part <= 0 or part >= p.qty:
                await self.log("RISK", f"{p.symbol}: +{k:g}{u} alcanzado · cierre parcial del {pct:g}% omitido (el lote mínimo no permite dividir la posición)")
            else:
                try:
                    r = await self.broker.close(p.symbol, p.side, part)
                    exit_price = r["exit"] or price
                    gross = pnl(p.side, p.entry_price, exit_price, part)
                    rest = round(p.qty - part, 8)
                    updates.update(qty=rest, margin=round(p.margin * rest / p.qty, 6), fees=round(p.fees + r["fee"], 6), partial_gross=round(p.partial_gross + gross, 6),
                                   partial_fees=round(p.partial_fees + r["fee"], 6), initial_qty=p.initial_qty or p.qty)
                    p.qty = rest
                    msg = f"cerrado {pct:g}% ({part:.6g}) @ {exit_price:.6g} a +{k:g}{u} · PnL {gross - r['fee']:+.2f} USDT · resto {rest:.6g}"
                    await self.log("ORDER", f"PARCIAL REAL {p.side.upper()} {p.symbol} · {msg}")
                    await self.tg(f"🎯 <b>PARCIAL REAL {p.side.upper()} {p.symbol}</b>\n{msg[0].upper() + msg[1:]}", "orders")
                except Exception as e:
                    updates.pop("partial_done")
                    self._partial_fail[p.id] = time.time()
                    await self.log("ERROR", f"{p.symbol}: cierre parcial REAL fallido · {str(e)[:120]}")
        if ex["sl"] is not None and ex["sl"] != p.sl:
            try:
                await self.broker.set_stop(p.symbol, ex["sl"])
                updates.update(sl=ex["sl"], breakeven=True)
                if ex["why"] == "breakeven":
                    await self.log("RISK", f"{p.symbol}: +{rules['ema_be_atr']:g}{u} alcanzado · stop REAL movido a breakeven ({ex['sl']:.6g})")
            except Exception as e:
                await self.log("ERROR", f"{p.symbol}: no se pudo mover el stop ({ex['why']}) en Bybit · {str(e)[:120]}")

    def __init__(self, db, main: TradingEngine, key: str = "lab", name: str = NAME, source: "LabEngine" = None, timeframe: str = None, capital: float = None):
        """`source`: another lab whose current settings seed this clone on its first start (with `timeframe` and `capital` overriding)."""
        super().__init__(PrefixedDB(db, f"{key}_"))
        self.bot_key, self.name, self.tg_prefix = key, name, f"🧪 <b>{name}</b>\n"
        self.source, self.seed_timeframe, self.seed_capital = source, timeframe, capital
        self.market = main.market  # shared tickers and candle cache: no extra requests for prices
        self.plan_only, self._plan_close_try = key in lab_presets.PRESETS, {}
        self.live_capable = key in LIVE_LABS  # every lab can trade REAL with its own Bybit sub-account
        self.live_store = LabBybitStore(self.db) if self.live_capable else None
        self.cfg = LabBybitConfig()
        self._partial_fail = {}
        self.simple_cross = key in SIMPLE_CROSS_LABS

    async def apply_config(self, cfg):
        """The main app config never drives a lab: the 1h lab has its own Bybit connection (apply_live)."""

    async def apply_live(self):
        await TradingEngine.apply_config(self, self.live_store.cfg)

    async def init(self):
        if self.live_capable:
            await self.live_store.load()
            await self.apply_live()
        preset = lab_presets.PRESETS.get(self.bot_key)  # Bybit Lab / Lab 4H start from their Walk-Forward 4Y preset
        if not await self.db.settings.find_one({"_id": "main"}):
            if preset:
                seed = Settings(**preset).model_dump()
            elif self.source:  # clone of another lab, without its per-pair preset
                seed = {**(await self.source.get_settings()).model_dump(), "weekdays_only": False, "ema_symbol_params": {}}
            else:
                seed = Settings(ema_test_enabled=True, ema_test_symbols=DEFAULT_PAIRS, symbols=DEFAULT_PAIRS).model_dump()
            seed.update(bot_running=False, **({"timeframe": self.seed_timeframe} if self.seed_timeframe and not preset else {}))
            await self.db.settings.insert_one({"_id": "main", **seed})
        if not await self.db.account.find_one({"_id": "main"}):
            capital = lab_presets.PRESET_CAPITAL if preset else self.seed_capital
            await self._new_account(*([capital] if capital else []))
        self.running = (await self.get_settings()).bot_running
        async for s in self.db.signals.find({}, {"key": 1}).sort("_id", -1).limit(500):
            if s.get("key"):
                self.signal_keys.add(s["key"])
        await self.log("INFO", f"{self.name} iniciado · {'REAL · Bybit ' + self.env if self.live else 'paper'} · test cruce EMA · bot {'ACTIVO' if self.running else 'DETENIDO'}")
        self.tasks = [asyncio.create_task(self._monitor_loop()), asyncio.create_task(self._scan_loop())]

    async def shutdown(self):
        for t in self.tasks:
            t.cancel()

    async def update_settings(self, patch: dict, source: str = "manual", summary: str = "", extra: dict = None) -> Settings:
        current = (await self.get_settings()).model_dump()
        current.update({k: v for k, v in patch.items() if v is not None})
        s = Settings.model_validate(current)
        if self.plan_only:  # Bybit Lab / Lab 4H: only the pairs of the plan (those with their own profile) can trade
            out = [x for x in s.ema_test_symbols if x not in s.ema_symbol_params]
            if out:
                raise ValueError(f"Par fuera del plan (sin perfil propio): {', '.join(out)}" + ("" if s.ema_symbol_params else " · aplica primero el preset Walk-Forward 4Y"))
            s.symbols = [x for x in s.symbols if x in s.ema_symbol_params]
        await self.db.settings.update_one({"_id": "main"}, {"$set": s.model_dump()})
        await self.log("INFO", "Configuración actualizada")
        self.scan_event.set()
        return s

    async def stop(self):
        self.running = False
        await self.db.settings.update_one({"_id": "main"}, {"$set": {"bot_running": False}})
        await self.log("INFO", "Bot DETENIDO · las posiciones abiertas siguen protegidas por su SL de seguridad")
        await self.tg(f"⏹ <b>Bot DETENIDO</b> · {'REAL' if self.live else 'paper'}", "orders")

    def _after_close(self, trade: Trade):
        pass  # research bot: no AI analysis, no learned rules

    async def checkin(self, settings=None, summary=None) -> dict:
        return {"message": "", "warnings": [], "ready_to_advance": False}

    async def _monitor_once(self):
        tickers = self.market.tickers  # refreshed every 5 s by the main Bybit engine
        settings = await self.get_settings()
        rules = trade_rules(settings)
        ex = None
        if self.live and self.broker:
            try:
                ex = {x["symbol"]: x for x in await self.broker.positions()}
                self.exchange_error = None
            except Exception as e:
                self.exchange_error = str(e)[:160]
            await self._bybit_health(ex is not None)
        for sym in set(await self.db.positions.distinct("symbol")) - set(self.ema27):  # after a restart: EMA27 of the last closed candle for the touch exits
            try:
                self.ema27[sym] = float(build_df(await self.market.fetch_klines(sym, settings.timeframe, 120, cache_sec=300)).iloc[-2]["ema27"])
            except Exception as e:
                logger.warning(f"EMA27 warm-up {sym}: {e}")
        async for doc in self.db.positions.find():
            p = Position.from_mongo(doc)
            # pair outside the plan: closed at market (retried every minute if the close fails). Never with an EMPTY plan (e.g. an old backup restored): that would close everything
            if self.plan_only and settings.ema_symbol_params and p.symbol not in settings.ema_symbol_params:
                if (not p.live or ex is not None) and time.time() - self._plan_close_try.get(p.id, 0) >= 60:
                    self._plan_close_try[p.id] = time.time()
                    await self.log("RISK", f"{p.symbol}: par fuera del plan Walk-Forward · se cierra la posición a mercado")
                    await self.close_position(p.id, reason=OUT_OF_PLAN_REASON)
                continue
            p_settings = settings if self.simple_cross else ema_settings_for(settings, p.symbol)  # per-pair exits (partial, breakeven, trailing, EMA27 touches)
            p_rules = rules if p_settings is settings else trade_rules(p_settings)
            if p.live:
                if ex is not None:
                    await self._sync_live_position(p, ex.get(p.symbol), tickers.get(p.symbol), p_settings, p_rules)
                continue
            t = tickers.get(p.symbol)
            if t:
                await self._manage_paper_position(p, t["price"], p_rules)
        await self._update_account_metrics(settings)

    async def _update_account_metrics(self, settings: Settings):
        s = await self.account_summary()
        if self.live and self.broker and not self.bybit["down_since"] and await cashflow.poll(self, "bybit", force=cashflow.jumped(self._last_equity, s["equity"])):
            s = await self.account_summary()  # REAL: sub-account deposits / withdrawals are not P&L
        self._last_equity = s["equity"]
        acc = await self.db.account.find_one({"_id": "main"})
        nd = float(acc.get("net_deposits") or 0.0)
        upd = {}
        if acc["day"] != time.strftime("%Y-%m-%d", time.gmtime()):
            upd.update(day=time.strftime("%Y-%m-%d", time.gmtime()), day_start_equity=s["equity"], daily_paused=False)
        elif not acc["daily_paused"] and s["daily_pnl_pct"] <= -settings.daily_loss_limit:
            upd["daily_paused"] = True
            await self.log("RISK", f"Límite de pérdida diaria ({settings.daily_loss_limit}%) alcanzado · nuevas entradas pausadas hasta mañana (UTC)")
        adj = s["equity"] - nd
        peak = max(acc["peak_equity"], adj)
        upd.update(peak_equity=peak, max_drawdown=max(acc["max_drawdown"], (peak - adj) / peak * 100 if peak > 0 else 0))
        await self.db.account.update_one({"_id": "main"}, {"$set": upd})
        if time.time() - self._last_snapshot >= 60:
            self._last_snapshot = time.time()
            await self.db.equity.insert_one({"ts": now_iso(), "equity": s["equity"], "balance": s["balance"], "net_deposits": nd})

    candle_sync, candle_only, candle_delay = True, True, 7  # one scan per closed candle of the lab timeframe, 7 s after the close (entries and exits are candle-close decisions)
    ai_gate, close_beyond_exit_ema, sessions_filter, followups = False, True, True, False
    simple_cross = False  # set per instance (Cripto Bot 2)
    plan_only = False  # set per instance (Bybit Lab / Lab 4H): only pairs with their own profile in ema_symbol_params
    _c2_waits: set = set()  # positions whose opposite-cross exit was held back by c2_cross_delay_min (log once)
    test_scan_sec = 15  # Cripto Bot 2 with live entries: re-reads the forming candle every 15 s

    def is_candle_only(self, settings: Settings) -> bool:
        return not self.simple_cross  # Cripto Bot 2 exits are always live (every 15 s), whatever the entry source

    async def _c2_levels(self, sig: dict, settings: Settings) -> bool:
        """Cripto Bot 2: size = c2_size_usdt, SL where the loss = c2_sl_r × risk per trade. False (logged) when it cannot be placed."""
        if self.live and self.broker:  # risk = N % of the account capital (wallet balance), not of the equity
            w = await self.broker.wallet(max_age=0)
            equity = w["wallet_balance"] or w["equity"]
        else:
            equity = (await self.account_summary())["balance"]
        price, long = sig["price"], sig["side"] == "long"
        loss = equity * settings.risk_per_trade / 100 * settings.c2_sl_r
        dist = loss / (settings.c2_size_usdt / price)
        if dist <= 0 or (long and dist >= price):
            await self.log("RISK", f"{sig.get('symbol', '')}: SL de {settings.c2_sl_r:g}R imposible con un tamaño de {settings.c2_size_usdt:g} USDT · sube el tamaño")
            return False
        sig.update(sl=price - dist if long else price + dist, tp=price + 2 * dist if long else price - 2 * dist, risk_r=settings.c2_sl_r)
        sig["reasons"] = [*sig["reasons"], f"Tamaño {settings.c2_size_usdt:g} USDT · SL a {settings.c2_sl_r:g}R = {loss:.2f} USDT ({dist:.6g} desde la entrada)"]
        return True

    async def open_position(self, symbol: str, sig: dict, settings: Settings, signal_id: str, **kw):
        if not sig.get("risk_r"):
            return await super().open_position(symbol, sig, settings, signal_id, **kw)
        # Cripto Bot 2: the size is sig-driven (risk × N over the N×R distance = the fixed USDT size); 1R is stored for the exits in R
        pos = await super().open_position(symbol, sig, settings.model_copy(update={"risk_per_trade": settings.risk_per_trade * sig["risk_r"]}), signal_id, **kw)
        if pos and getattr(pos, "id", None):
            pos.r_dist = abs(sig["price"] - sig["sl"]) / sig["risk_r"]
            await self.db.positions.update_one({"_id": ObjectId(pos.id)}, {"$set": {"r_dist": pos.r_dist}})
        return pos

    async def _c2_scan_symbol(self, symbol: str, df, settings: Settings, normal: bool, test_syms: set):
        """Cripto Bot 2 exits (live forming candle, every scan; manual trades keep their SL/TP): the EMA9 crosses the EMA21 against the trade,
        or the EMA9 points against it (falls / rises more than c2_slope_min_atr × ATR over the candle). The N×R stop is handled by the monitor / Bybit."""
        live = settings.c2_entry_source == "live"
        i = len(df) - 1 if live else len(df) - 2
        if self.running:
            now, prev = df.iloc[-1], df.iloc[-2]
            slope = ema9_slope_atr(float(now["ema9"]), float(prev["ema9"]), float(prev["atr"]))
            async for d in self.db.positions.find({"symbol": symbol, "strategy": EMA_TEST}, {"_id": 1, "side": 1, "opened_at": 1}):
                age_min = (datetime.now(timezone.utc) - datetime.fromisoformat(d["opened_at"])).total_seconds() / 60 if d.get("opened_at") else 1e9
                if exit_signal(EMA_TEST, d["side"], now) and age_min < settings.c2_cross_delay_min:
                    if d["_id"] not in self._c2_waits:  # logged once per position
                        self._c2_waits.add(d["_id"])
                        await self.log("INFO", f"{symbol}: cruce EMA en contra ignorado · la posición lleva {age_min:.1f} de {settings.c2_cross_delay_min:g} min de espera")
                elif exit_signal(EMA_TEST, d["side"], now):
                    await self.log("INFO", f"{symbol}: EMA9 cruzó la EMA21 en contra de la posición {d['side'].upper()} (precio en vivo) · cierre")
                    await self.close_position(str(d["_id"]), None, EXIT_REASON)
                elif slope_against(d["side"], slope, settings.c2_slope_min_atr):
                    await self.log("INFO", f"{symbol}: la EMA9 apunta en contra de la posición {d['side'].upper()} ({slope:+.3f}×ATR por vela, límite {settings.c2_slope_min_atr:g}) · cierre")
                    await self.close_position(str(d["_id"]), None, SLOPE_REASON)
        sig = simple_cross(df, i) if symbol in test_syms else None
        if sig and self.running:
            sig["symbol"] = symbol
            if await self._c2_levels(sig, settings):
                await self._handle_test_signal(symbol, sig, settings, df)
        return sig, df.iloc[i]

    async def scan_once(self, settings: Settings, normal: bool = True):
        self.scanning = True
        found = 0
        test_syms = set(settings.ema_test_symbols) if settings.ema_test_enabled else set()
        if self.plan_only:
            test_syms &= set(settings.ema_symbol_params)
        open_test = {d["symbol"] for d in await self.db.positions.find({}, {"symbol": 1}).to_list(100)}
        try:
            for symbol in list(dict.fromkeys([*settings.ema_test_symbols, *open_test])):
                try:
                    df = build_df(await self.market.fetch_klines(symbol, settings.timeframe, 300, cache_sec=5))  # never a copy cached before the candle closed
                    if self.simple_cross:
                        tsig, row = await self._c2_scan_symbol(symbol, df, settings, normal, test_syms)
                        found += bool(tsig and self.running)
                        self.analysis[symbol] = {"trend": trend_label(row), "rsi": round(float(row["rsi"]), 1), "macd_hist": float(row["macd_hist"]),
                                                 "adx": round(float(row["adx"]), 1), "htf": None, "signal": tsig["side"] if tsig else None,
                                                 "signal_strategy": EMA_TEST if tsig else None, "updated_at": now_iso()}
                        continue
                    i = len(df) - 2
                    row = df.iloc[i]
                    sym_settings = ema_settings_for(settings, symbol)  # per-pair entry / SL / EMA27 rules
                    if self.running:
                        await self._exit_on_cross(symbol, df, i, settings.timeframe, sym_settings)
                    tsig = ema_test(df, i, params=ema_test_params(sym_settings)) if symbol in test_syms else None
                    self.analysis[symbol] = {"trend": trend_label(row), "rsi": round(float(row["rsi"]), 1), "macd_hist": float(row["macd_hist"]),
                                             "adx": round(float(row["adx"]), 1), "htf": None, "signal": tsig["side"] if tsig else None,
                                             "signal_strategy": EMA_TEST if tsig else None, "updated_at": now_iso()}
                    if tsig and self.running:
                        found += 1
                        await self._handle_test_signal(symbol, tsig, settings, df)
                except Exception as e:
                    await self.log("ERROR", f"{symbol}: {e}")
            self.last_scan = now_iso()
            if self.running and (normal or not self.simple_cross):
                await self.log("SCAN", f"Escaneo {settings.timeframe} completado · {len(test_syms)} pares en test · {found} cruces")
        finally:
            self.scanning = False


def build_router(lab: LabEngine, require_auth) -> APIRouter:
    r = APIRouter(prefix=f"/api/{lab.bot_key}", dependencies=[Depends(require_auth)])
    db = lab.db
    if lab.live_capable:
        add_live_routes(r, lab)

    def status() -> dict:
        return {"running": lab.running, "scanning": lab.scanning, "provider": lab.market.provider, "last_scan": lab.last_scan,
                "next_scan_in": max(0, int(lab.next_scan_ts - time.time())) if lab.next_scan_ts else None,
                "mode": lab.mode_label, "env": lab.env if lab.live else "paper", "market": "USDT Perpetual", "telegram": notify.is_on(), "ai": None, "ai_usage": None,
                "exchange_error": lab.exchange_error if lab.live else None, "broker_health": lab.broker_health(), "paper_only": not lab.live_capable, "live_capable": lab.live_capable}

    async def docs(col, model, limit):
        return [model.from_mongo(d).model_dump() async for d in db[col].find().sort("_id", -1).limit(limit)]

    @r.get("/meta")
    async def meta():
        plan = (await lab.get_settings()).ema_symbol_params if lab.plan_only else None
        return {"symbols": [x for x in AVAILABLE_SYMBOLS if plan is None or x in plan], "plan_only": lab.plan_only, "timeframes": TIMEFRAMES, "strategies": [EMA_TEST], "strategy_keys": [], "strategy_info": STRATEGY_INFO,
                "long_horizon_keys": [], "signal_modes": [], "mode_info": {}, "profiles": [], "session_list": [{"id": x[0], "name": x[1]} for x in SESSIONS],
                "simple_cross": lab.simple_cross}

    @r.get("/overview")
    async def overview():
        acc = await lab.account_summary()
        return {"running": lab.running, "mode": lab.mode_label, "equity": acc["equity"], "balance": acc["balance"], "available": acc["available"], "wallet_live": acc["wallet_live"], "total_return_pct": acc["total_return_pct"], "open_positions": acc["open_positions"]}

    def weekend_pause(settings: Settings):
        """Bybit Labs with «solo lunes a viernes»: on Saturday / Sunday (UTC) no new entries; when the first allowed session reopens."""
        now = datetime.now(timezone.utc)
        if lab.simple_cross or not settings.weekdays_only or now.weekday() < 5:
            return None
        t = next_sessions_open(settings.sessions_allowed, now, True)
        return {"reason": "weekend", "reopens_at": t.isoformat() if t else None}

    @r.get("/dashboard")
    async def dashboard():
        settings = await lab.get_settings()
        watch = [{"symbol": s, **{k: lab.market.tickers.get(s, {}).get(k) for k in ("price", "change_pct", "volume_usdt", "funding_rate")}, **lab.analysis.get(s, {})}
                 for s in settings.ema_test_symbols]
        rows = await db.equity.find({}, {"_id": 0}).sort("ts", -1).limit(1440).to_list(1440)
        rows.reverse()
        return {"status": {**status(), "entry_pause": weekend_pause(settings)}, "settings": settings.model_dump(), "account": await lab.account_summary(), "positions": await docs("positions", Position, 100),
                "trades": await docs("trades", Trade, 50), "signals": await docs("signals", Signal, 30), "logs": await docs("logs", LogEntry, 100),
                "watchlist": watch, "equity": rows[::max(1, len(rows) // 300)]}

    @r.get("/klines")
    async def klines(symbol: str, tf: str = "15m", limit: int = chart.DEFAULT_LIMIT, before: int | None = Query(None, ge=1)):
        if symbol not in AVAILABLE_SYMBOLS or tf not in [*TIMEFRAMES, "1d"]:
            raise HTTPException(400, "Símbolo o temporalidad inválida")
        limit = chart.clamp(limit)
        n = limit + chart.WARMUP
        rows = await lab.market.fetch_before(symbol, tf, before * 1000, n) if before else await lab.market.fetch_klines(symbol, tf, n)
        return await chart.build(db, symbol, tf, rows, TF_SECONDS[tf], limit, before, lab.market.provider or "")

    @r.post("/bot/start")
    async def bot_start():
        await lab.start()
        return status()

    @r.post("/bot/stop")
    async def bot_stop():
        await lab.stop()
        return status()

    @r.post("/bot/scan")
    async def bot_scan():
        lab.scan_full = True
        lab.scan_event.set()
        return {"ok": True}

    @r.get("/settings")
    async def get_settings():
        return (await lab.get_settings()).model_dump()

    @r.put("/settings")
    async def put_settings(body: SettingsUpdate):
        try:
            return (await lab.update_settings(body.model_dump())).model_dump()
        except ValueError as e:
            raise HTTPException(422, str(e))

    if lab.bot_key in lab_presets.PRESETS:
        @r.post("/preset/apply")
        async def apply_preset():
            """Restores the winning Walk-Forward 4Y preset (general settings + per-pair params); bot_running is untouched."""
            s = await lab.update_settings(dict(lab_presets.PRESETS[lab.bot_key]))
            await lab.log("INFO", f"Preset Walk-Forward 4Y aplicado · {len(s.ema_test_symbols)} pares · {s.timeframe}")
            return s.model_dump()

    @r.post("/positions/{pos_id}/close")
    async def close_pos(pos_id: str):
        trade = await lab.close_position(pos_id, reason="MANUAL") if ObjectId.is_valid(pos_id) else None
        if not trade:
            raise HTTPException(404, "Posición no encontrada")
        return trade.model_dump()

    @r.post("/positions/close-all")
    async def close_all():
        ids = [str(d["_id"]) async for d in db.positions.find({}, {"_id": 1})]
        closed = [pid for pid in ids if await lab.close_position(pid, reason="MANUAL")]
        return {"closed": len(closed), "failed": len(ids) - len(closed)}

    @r.get("/trades")
    async def trades(limit: int = 100):
        return await docs("trades", Trade, min(limit, 500))

    @r.post("/account/reset")
    async def reset(body: ResetRequest = None):
        await lab.reset_account(body.initial_balance if body else None)
        return await lab.account_summary()

    @r.get("/performance")
    async def perf(tz: int = 0):
        return await performance(db, tz_min=tz)

    @r.delete("/logs")
    async def clear_logs():
        await db.logs.delete_many({})
        return {"ok": True}

    @r.post("/backtest")
    async def backtest(req: BacktestRequest):
        if req.symbol not in AVAILABLE_SYMBOLS or req.timeframe not in TIMEFRAMES:
            raise HTTPException(400, "Parámetros inválidos")
        acc = await db.account.find_one({"_id": "main"}, {"initial_balance": 1})
        s = await lab.get_settings()
        if lab.plan_only and req.symbol not in s.ema_symbol_params:
            raise HTTPException(400, "Par fuera del plan (sin perfil propio)")
        sym_s = s if lab.simple_cross else ema_settings_for(s, req.symbol)  # the pair's own entry and exit rules, as live
        params, sym_rules = ema_test_params(sym_s), trade_rules(sym_s)

        async def job(progress):  # always the last 4 years of candles (history.py), in the background
            df = build_df(await history.load(None, "crypto", req.symbol, req.timeframe, lab.market, progress))
            progress(f"calculando {len(df):,} velas")
            if lab.simple_cross:  # Cripto Bot 2: any new cross, fixed USDT size, SL at N×R (live entries approximated at the close of the cross candle)
                result = await asyncio.to_thread(lambda: simulate(df, simple_cross_signals(df), req.risk_per_trade, req.leverage, trade_rules(s), acc["initial_balance"],
                                                                  req.symbol, fixed=(s.c2_size_usdt, s.c2_sl_r), c2_slope=s.c2_slope_min_atr,
                                                                  c2_delay_ms=int(s.c2_cross_delay_min * 60_000)))
                result.pop("r_multiples", None)
                rules = {"entry": "cruce nuevo EMA9/21", "entry_source": s.c2_entry_source, "size_usdt": s.c2_size_usdt, "sl_r": s.c2_sl_r, "slope_min_atr": s.c2_slope_min_atr, "cross_delay_min": s.c2_cross_delay_min}
                return history.thin_curve({"symbol": req.symbol, "strategy": EMA_TEST, "timeframe": req.timeframe, "params": rules, **result})
            result = await asyncio.to_thread(lambda: run_backtest(df, EMA_TEST, req.risk_per_trade, req.leverage, sym_rules, initial=acc["initial_balance"], symbol=req.symbol,
                                                                  params=params or None, close_exit_ema=sym_s.ema27_close_candle_on, ema_exits=True,
                                                                  sessions_allowed=s.sessions_allowed, weekdays_only=s.weekdays_only, tf_sec=TF_SECONDS[req.timeframe]))
            result.pop("r_multiples", None)
            effective = {**params, **{k: getattr(sym_s, k) for k in EMA_SYMBOL_KEYS}, "sessions_allowed": s.sessions_allowed, "weekdays_only": s.weekdays_only,
                         "per_symbol": req.symbol in s.ema_symbol_params}
            return history.thin_curve({"symbol": req.symbol, "strategy": EMA_TEST, "timeframe": req.timeframe, "params": effective, **result})
        return history.start_job(job)

    return r
