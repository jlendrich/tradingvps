"""EMA-cross trades (Labs, Pepperstone, HotForex test): optional exits on the live price TOUCHING the EMA27 against the position, only with positive PnL.
· close: price reaches EMA27 ∓ N×ATR (entry ATR) → close the whole position (replaces the «candle closed beyond the EMA27» rule)
· partial: price touches the EMA27 → close N % once."""
from bson import ObjectId

TOUCH_CLOSE_REASON = "TOQUE_EMA27"
DEFAULTS = {"ema27_touch_close_on": False, "ema27_touch_close_atr": 0.5, "ema27_touch_partial_on": False, "ema27_touch_partial_pct": 50.0}


def decide(rules: dict, side: str, price: float, ema27, atr: float, net_pnl: float, partial_done: bool):
    """'close' | 'partial' | None."""
    if ema27 is None or net_pnl <= 0:
        return None
    d = 1 if side == "long" else -1
    if rules.get("ema27_touch_close_on") and (price - (ema27 - d * rules["ema27_touch_close_atr"] * (atr or 0))) * d <= 0:
        return "close"
    if rules.get("ema27_touch_partial_on") and not partial_done and (price - ema27) * d <= 0:
        return "partial"
    return None


def candle_close_rule_on(settings) -> bool:
    """The hard «candle closed beyond the EMA27» exit is off while the touch-close setting is on."""
    return not getattr(settings, "ema27_touch_close_on", False)


async def apply(engine, p, price: float, rules: dict, updates: dict, net_pnl: float, fmt=lambda v: f"{v:.6g}") -> bool:
    """Runs the decision for one cross position on a monitor tick. True = the position was closed."""
    ema = getattr(engine, "ema27", {}).get(p.symbol)
    act = decide(rules, p.side, price, ema, p.atr, net_pnl, p.touch_partial_done)
    if act == "close":
        k = rules["ema27_touch_close_atr"]
        await engine.log("INFO", f"{p.symbol}: el precio tocó la EMA27 ({fmt(ema)}) y avanzó {k:g}×ATR en contra con PnL positivo ({net_pnl:+.2f}) · cierre de la posición {p.side.upper()}")
        await engine.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
        await engine.close_position(p.id, None if p.live else price, TOUCH_CLOSE_REASON)
        return True
    if act == "partial":
        pct = rules["ema27_touch_partial_pct"]
        updates["touch_partial_done"] = True
        try:
            res = await engine.close_partial(p.id, pct)
            p.qty = res["rest_qty"]
            for k in ("qty", "margin", "fees", "partial_gross", "partial_fees", "initial_qty", "unrealized_pnl"):
                updates.pop(k, None)  # already written by the partial close
            await engine.log("RISK", f"{p.symbol}: el precio tocó la EMA27 ({fmt(ema)}) con PnL positivo · beneficio parcial del {pct:g}% tomado")
        except ValueError as e:
            await engine.log("RISK", f"{p.symbol}: toque de la EMA27 · parcial del {pct:g}% omitido ({e})")
        except Exception as e:
            updates.pop("touch_partial_done")
            await engine.log("ERROR", f"{p.symbol}: parcial al tocar la EMA27 fallido · {str(e)[:120]}")
    return False
