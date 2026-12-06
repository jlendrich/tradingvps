from datetime import datetime, timezone
import numpy as np
from strategies import evaluate, simple_cross, exit_signal, ema9_slope_atr, slope_against, SLOPE_REASON, closed_beyond_exit_ema, EXIT_REASON, CLOSE_EMA_REASON, CROSS_ONLY
from risk import FEE_RATE, MIN_NOTIONAL, c2_exit_rules, lot_qty, lot_spec, position_size, pnl, check_exit, update_trailing, trade_rules, partial_qty, tp_in_r, EMA_PARTIAL_PCT
from fx import risk as fx_risk
from ema27_touch import SAFETY_CLOSE_REASON, TOUCH_CLOSE_REASON
from fx.market import in_sessions_clock, SESSIONS

ALL_SESSIONS = [s[0] for s in SESSIONS]


def _iso(ts_ms) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).isoformat()


def scan_signals(df, strategy: str, params: dict = None, mode: str = "strict", disabled=()) -> dict:
    """Signal detection is independent of SL/TP → scan once, simulate many times."""
    out, used = {}, set()
    for i in range(210, len(df)):
        sig = evaluate(df, i, strategy, None, params, mode, disabled)
        if sig and (sig["strategy"], sig["key_ts"]) not in used:
            used.add((sig["strategy"], sig["key_ts"]))
            out[i] = sig
    return out


def _fixed_qty(p, balance, leverage, symbol, size_usdt):
    qty = lot_qty(symbol, size_usdt / p) if symbol else size_usdt / p
    return qty if qty * p <= balance * leverage * 0.95 and qty * p >= (lot_spec(symbol)["min_notional"] if symbol else MIN_NOTIONAL) else 0.0


def _fixed_levels(sig, balance, risk_pct, leverage, symbol, size_usdt, sl_r):
    """SL so that the fixed size loses sl_r × risk at the stop (TP virtual at 2× that distance); (None, None) when it cannot be placed."""
    p, d = sig["price"], 1 if sig["side"] == "long" else -1
    qty = _fixed_qty(p, balance, leverage, symbol, size_usdt)
    dist = balance * risk_pct / 100 * sl_r / qty if qty > 0 else 0
    if dist <= 0 or (d == 1 and dist >= p):
        return None, None
    return p - d * dist, p + d * 2 * dist


def simple_cross_signals(df) -> dict:
    """Cripto Bot 2: every new EMA9/21 cross on a closed candle."""
    return {i: sig for i in range(210, len(df)) if (sig := simple_cross(df, i))}


def _levels(sig, sl_atr, tp_atr):
    if sl_atr is None:
        return sig["sl"], sig["tp"]
    long, p, atr = sig["side"] == "long", sig["price"], sig["atr"]
    sl = p - sl_atr * atr if long else p + sl_atr * atr
    if sig.get("tp_mode") == "fixed":
        tp = sig["tp"]
        if abs(tp - p) < abs(p - sl):
            return None, None
    else:
        tp = p + tp_atr * atr if long else p - tp_atr * atr
    return sl, tp


def simulate(df, signals: dict, risk_pct: float, leverage: int, trailing, initial: float,
             symbol: str = None, sl_atr: float = None, tp_atr: float = None, start: int = 210, end: int = None, close_exit_ema: bool = False, ema_exits: bool = False, fixed: tuple = None, c2_slope: float = None,
             c2_delay_ms: int = 0, sessions_allowed=None, weekdays_only: bool = False, tf_sec: int = 0) -> dict:
    """`c2_slope` (Cripto Bot 2): EMA-cross trades only leave on the stop, the EMA9/21 cross against them or the EMA9 slope against them (× ATR), at the candle close.
    `fixed` = (size_usdt, sl_r) · Cripto Bot 2: fixed notional per trade and SL where the loss = sl_r × risk_pct of the balance.
    `trailing` is either a bool (classic rules) or a rules dict from risk.trade_rules (trailing + partial take-profit).
    `ema_exits` (Bybit Labs): EMA-cross trades use the three independent exits of Pepperstone (partial N % at N×ATR, trailing N×ATR, breakeven at N×ATR)."""
    rules = trade_rules(trailing)
    use_trailing, use_partial = rules["trailing_enabled"], rules["partial_tp_enabled"]
    highs, lows, closes, ts, atrs = df["high"].values, df["low"].values, df["close"].values, df["ts"].values, df["atr"].values
    e10, e20, e9, e21, e27 = df["ema10"].values, df["ema20"].values, df["ema9"].values, df["ema21"].values, df["ema27"].values
    balance, peak, max_dd = initial, initial, 0.0
    trades, curve, pos, rejected = [], [], None, 0
    n = len(df)
    end = end or n
    session_gate = sessions_allowed is not None or weekdays_only  # Bybit Labs: entries only inside the sessions / Monday to Friday (exits run on every candle)

    def close(price, reason, i):
        nonlocal balance, pos
        if reason == "SL" and pos["be"]:
            reason = "BREAKEVEN" if pos["strategy"] in CROSS_ONLY else "TRAILING"
        fee = price * pos["qty"] * FEE_RATE
        gross = pnl(pos["side"], pos["entry"], price, pos["qty"])
        net = gross + pos["partial_gross"] - pos["fee"] - fee
        balance += gross - fee
        tp_r = tp_in_r(pos["side"], pos["entry"], pos["init_sl"], pos["tp"])
        trades.append({"side": pos["side"], "strategy": pos["strategy"], "entry": pos["entry"], "exit": float(price), "qty": float(pos["init_qty"]),
                       "pnl": round(float(net), 2), "r": round(float(net / pos["risk_amt"]), 3), "reason": reason,
                       "mfe_r": round(pos["mfe"], 2), "mae_r": round(pos["mae"], 2), "mfe_tp_pct": round(pos["mfe"] / tp_r * 100, 1) if tp_r else 0.0,
                       "partial": pos["partial"], "opened_at": pos["opened_at"], "closed_at": _iso(ts[i])})
        pos = None

    for i in range(start, end):
        if pos:
            r_dist = abs(pos["entry"] - pos["init_sl"])
            fav = (highs[i] - pos["entry"]) if pos["side"] == "long" else (pos["entry"] - lows[i])
            adv = (pos["entry"] - lows[i]) if pos["side"] == "long" else (highs[i] - pos["entry"])
            pos["mfe"], pos["mae"] = max(pos["mfe"], fav / r_dist), max(pos["mae"], adv / r_dist)
            cross_only = pos["strategy"] in CROSS_ONLY
            price, reason = check_exit(pos["side"], pos["sl"], (float("inf") if pos["side"] == "long" else 0.0) if cross_only else pos["tp"], highs[i], lows[i])
            d = 1 if pos["side"] == "long" else -1
            if c2_slope is not None and cross_only:
                if price is not None:
                    close(price, reason, i)
                elif ts[i] - pos["open_ts"] >= c2_delay_ms and exit_signal(pos["strategy"], pos["side"], {"ema9": e9[i], "ema21": e21[i]}):
                    close(closes[i], EXIT_REASON, i)
                elif i > 0 and slope_against(pos["side"], ema9_slope_atr(e9[i], e9[i - 1], atrs[i - 1]), c2_slope):
                    close(closes[i], SLOPE_REASON, i)
                else:  # optional partial / trailing / breakeven in R (1R = SL distance ÷ N)
                    c2r = c2_exit_rules(rules)
                    ex = fx_risk.ema_exits(c2r, pos["side"], pos["entry"], r_dist / (fixed[1] if fixed else 1), closes[i], pos["sl"], pos["entry"] * (1 + 2 * FEE_RATE * d), pos["partial"])
                    if ex["partial"]:
                        part = partial_qty(symbol, pos["qty"], c2r["ema_partial_pct"]) if symbol else round(pos["qty"] * c2r["ema_partial_pct"] / 100, 8)
                        if 0 < part < pos["qty"]:
                            fee = closes[i] * part * FEE_RATE
                            gross = pnl(pos["side"], pos["entry"], closes[i], part)
                            balance += gross - fee
                            pos.update(qty=round(pos["qty"] - part, 8), fee=pos["fee"] + fee, partial_gross=pos["partial_gross"] + gross)
                        pos["partial"] = True
                    if ex["sl"] is not None:
                        pos.update(sl=ex["sl"], be=True)
            else:
                touch = cross_only and i > 0 and price is None and (lows[i] <= e27[i - 1] if d == 1 else highs[i] >= e27[i - 1])  # the EMA27 of the last closed candle, as live
                if touch and rules["ema27_touch_partial_on"] and not pos.get("touch_partial") and pnl(pos["side"], pos["entry"], e27[i - 1], pos["qty"]) - pos["fee"] > 0:
                    part = partial_qty(symbol, pos["qty"], rules["ema27_touch_partial_pct"]) if symbol else round(pos["qty"] * rules["ema27_touch_partial_pct"] / 100, 8)
                    if 0 < part < pos["qty"]:
                        fee = e27[i - 1] * part * FEE_RATE
                        gross = pnl(pos["side"], pos["entry"], e27[i - 1], part)
                        balance += gross - fee
                        pos.update(qty=round(pos["qty"] - part, 8), fee=pos["fee"] + fee, partial_gross=pos["partial_gross"] + gross)
                    pos["touch_partial"] = True
                lvl = e27[i - 1] - d * rules["ema27_touch_close_atr"] * pos["atr"] if i > 0 else None
                slv = e27[i - 1] - d * rules["ema27_safety_close_atr"] * pos["atr"] if i > 0 else None
                if price is not None:
                    close(price, reason, i)
                elif cross_only and rules["ema27_touch_close_on"] and lvl is not None and (lows[i] <= lvl if d == 1 else highs[i] >= lvl) and pnl(pos["side"], pos["entry"], lvl, pos["qty"]) - pos["fee"] > 0:
                    close(lvl, TOUCH_CLOSE_REASON, i)
                elif cross_only and rules["ema27_safety_close_on"] and slv is not None and (lows[i] <= slv if d == 1 else highs[i] >= slv) and pnl(pos["side"], pos["entry"], slv, pos["qty"]) - pos["fee"] < 0:
                    close(slv, SAFETY_CLOSE_REASON, i)
                elif exit_signal(pos["strategy"], pos["side"], {"ema9": e9[i], "ema21": e21[i], "ema10": e10[i], "ema20": e20[i]}):
                    close(closes[i], EXIT_REASON, i)
                elif cross_only and close_exit_ema and rules.get("ema27_close_candle_on", True) and not rules["ema27_touch_close_on"] and closed_beyond_exit_ema(pos["side"], {"close": closes[i], "ema27": e27[i]}):
                    close(closes[i], CLOSE_EMA_REASON, i)
                elif cross_only and ema_exits:
                    d = 1 if pos["side"] == "long" else -1
                    ex = fx_risk.ema_exits(rules, pos["side"], pos["entry"], pos["atr"], closes[i], pos["sl"], pos["entry"] * (1 + 2 * FEE_RATE * d), pos["partial"])
                    if ex["partial"]:
                        part = partial_qty(symbol, pos["qty"], rules["ema_partial_pct"]) if symbol else round(pos["qty"] * rules["ema_partial_pct"] / 100, 8)
                        if 0 < part < pos["qty"]:
                            fee = closes[i] * part * FEE_RATE
                            gross = pnl(pos["side"], pos["entry"], closes[i], part)
                            balance += gross - fee
                            pos.update(qty=round(pos["qty"] - part, 8), fee=pos["fee"] + fee, partial_gross=pos["partial_gross"] + gross)
                        pos["partial"] = True
                    if ex["sl"] is not None:
                        pos.update(sl=ex["sl"], be=True)
                elif cross_only:
                    if rules["ema_test_partial_enabled"] and not pos["partial"] and fav >= rules["ema_test_partial_atr"] * pos["atr"]:
                        d = 1 if pos["side"] == "long" else -1
                        part = partial_qty(symbol, pos["qty"], EMA_PARTIAL_PCT) if symbol else round(pos["qty"] * EMA_PARTIAL_PCT / 100, 8)
                        if part > 0:
                            level = pos["entry"] + rules["ema_test_partial_atr"] * pos["atr"] * d
                            fee = level * part * FEE_RATE
                            gross = pnl(pos["side"], pos["entry"], level, part)
                            balance += gross - fee
                            pos.update(qty=round(pos["qty"] - part, 8), fee=pos["fee"] + fee, partial_gross=pos["partial_gross"] + gross)
                        pos.update(partial=True, sl=pos["entry"] * (1 + 2 * FEE_RATE * d), be=True)
                else:
                    if use_partial and not pos["partial"] and fav >= rules["partial_tp_r"] * r_dist:
                        part = partial_qty(symbol, pos["qty"], rules["partial_tp_pct"]) if symbol else round(pos["qty"] * rules["partial_tp_pct"] / 100, 8)
                        if part > 0:
                            level = pos["entry"] + rules["partial_tp_r"] * r_dist * (1 if pos["side"] == "long" else -1)
                            fee = level * part * FEE_RATE
                            gross = pnl(pos["side"], pos["entry"], level, part)
                            balance += gross - fee
                            pos.update(qty=round(pos["qty"] - part, 8), fee=pos["fee"] + fee, partial_gross=pos["partial_gross"] + gross, partial=True)
                    if use_trailing or rules["breakeven_enabled"]:
                        pos["sl"], pos["be"] = update_trailing(pos["side"], pos["entry"], pos["sl"], pos["init_sl"], pos["atr"], closes[i],
                                                               rules["be_start_r"], rules["trail_start_r"], rules["trail_atr_mult"],
                                                               be_enabled=rules["breakeven_enabled"], trail_enabled=use_trailing)
        if not pos and i in signals and (not session_gate or in_sessions_clock(ALL_SESSIONS if sessions_allowed is None else sessions_allowed,
                                                                               datetime.fromtimestamp(ts[i] / 1000 + tf_sec + 7, tz=timezone.utc), weekdays_only=weekdays_only)):
            sig = signals[i]
            sl, tp = _fixed_levels(sig, balance, risk_pct, leverage, symbol, *fixed) if fixed else _levels(sig, sl_atr, tp_atr)
            if sl is not None:
                qty = _fixed_qty(sig["price"], balance, leverage, symbol, fixed[0]) if fixed else position_size(balance, balance, risk_pct, sig["price"], sl, leverage, symbol)[0]
                if qty > 0:
                    fee = sig["price"] * qty * FEE_RATE
                    balance -= fee
                    pos = {"side": sig["side"], "strategy": sig["strategy"], "entry": sig["price"], "sl": sl, "init_sl": sl,
                           "tp": tp, "atr": sig["atr"], "qty": qty, "init_qty": qty, "fee": fee, "risk_amt": qty * abs(sig["price"] - sl),
                           "be": False, "mfe": 0.0, "mae": 0.0, "partial": False, "partial_gross": 0.0, "opened_at": _iso(ts[i]), "open_ts": int(ts[i])}
                else:
                    rejected += 1
            elif fixed:
                rejected += 1  # SL of N×R impossible with that size, or not enough margin
        if pos and i == end - 1 and end < n:
            close(closes[i], "FIN", i)
        equity = balance + (pnl(pos["side"], pos["entry"], closes[i], pos["qty"]) if pos else 0)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100 if peak else 0)
        if i % 5 == 0 or i == end - 1:
            curve.append({"time": _iso(ts[i]), "equity": round(float(equity), 2)})

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    final = curve[-1]["equity"] if curve else initial
    R = np.array([t["r"] for t in trades]) if trades else np.zeros(0)
    sqn = float(R.mean() / R.std() * np.sqrt(len(R))) if len(R) > 1 and R.std() > 0 else 0.0
    near_miss = [t for t in trades if t["reason"] != "TP" and t["mfe_tp_pct"] >= 70]
    by_strategy = {}
    for t in trades:
        s = by_strategy.setdefault(t["strategy"], {"trades": 0, "wins": 0, "pnl": 0.0, "r_sum": 0.0, "gw": 0.0, "gl": 0.0})
        s["trades"] += 1
        s["wins"] += int(t["pnl"] > 0)
        s["pnl"] += t["pnl"]
        s["r_sum"] += t["r"]
        s["gw" if t["pnl"] > 0 else "gl"] += abs(t["pnl"])
    return {
        "initial": initial,
        "final_equity": round(final, 2),
        "return_pct": round((final - initial) / initial * 100, 2),
        "total_trades": len(trades),
        "rejected_lot": rejected,
        "win_rate": round(len(wins) / len(trades) * 100, 1) if trades else 0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else (round(gross_win, 2) if gross_win else 0),
        "max_drawdown": round(max_dd, 2),
        "avg_win": round(gross_win / len(wins), 2) if wins else 0,
        "avg_loss": round(-gross_loss / len(losses), 2) if losses else 0,
        "expectancy_r": round(float(R.mean()), 3) if len(R) else 0,
        "sqn": round(sqn, 2),
        "excursion": {"avg_mfe_r": round(float(np.mean([t["mfe_r"] for t in trades])), 2) if trades else 0,
                      "avg_mae_r": round(float(np.mean([t["mae_r"] for t in trades])), 2) if trades else 0,
                      "near_miss": len(near_miss), "near_miss_pct": round(len(near_miss) / len(trades) * 100, 1) if trades else 0,
                      "partial_closes": sum(1 for t in trades if t["partial"])},
        "period_start": _iso(ts[start]) if n > start else None,
        "period_end": _iso(ts[end - 1]),
        "candles": n,
        "equity_curve": curve,
        "r_multiples": [t["r"] for t in trades],
        "strategy_stats": {k: {f: round(v, 3) for f, v in s.items()} for k, s in by_strategy.items()},
        "trades": trades[-50:][::-1],
    }


def run_backtest(df, strategy: str, risk_pct: float, leverage: int, trailing=True,
                 initial: float = 10000.0, symbol: str = None, params: dict = None, mode: str = "strict", disabled=(), close_exit_ema: bool = False, ema_exits: bool = False,
                 sessions_allowed=None, weekdays_only: bool = False, tf_sec: int = 0) -> dict:
    return simulate(df, scan_signals(df, strategy, params, mode, disabled), risk_pct, leverage, trailing, initial, symbol, close_exit_ema=close_exit_ema, ema_exits=ema_exits,
                    sessions_allowed=sessions_allowed, weekdays_only=weekdays_only, tf_sec=tf_sec)
