"""EMA-cross trades (Labs, Pepperstone, HotForex test): optional exits on the live price TOUCHING the EMA27 against the position, only with positive PnL.
· close: price reaches EMA27 ∓ N×ATR (entry ATR) → close the whole position (replaces the «candle closed beyond the EMA27» rule)
· partial: price touches the EMA27 → close N % once.
· safety («Cierre de seguridad EMA27»): price reaches EMA27 ∓ N×ATR with NEGATIVE PnL → close the whole position."""
from bson import ObjectId

TOUCH_CLOSE_REASON = "TOQUE_EMA27"
SAFETY_CLOSE_REASON = "SEGURIDAD_EMA27"
DEFAULTS = {"ema27_touch_close_on": False, "ema27_touch_close_atr": 0.5, "ema27_touch_partial_on": False, "ema27_touch_partial_pct": 50.0,
            "ema27_safety_close_on": False, "ema27_safety_close_atr": 0.5}


def beyond(side: str, price: float, ema27: float, k: float, atr: float) -> bool:
    """Price at or past EMA27 ∓ k×ATR against the position."""
    d = 1 if side == "long" else -1
    return (price - (ema27 - d * k * (atr or 0))) * d <= 0


def decide(rules: dict, side: str, price: float, ema27, atr: float, net_pnl: float, partial_done: bool):
    """'close' | 'safety' | 'partial' | None."""
    if ema27 is None:
        return None
    if net_pnl < 0:
        return "safety" if rules.get("ema27_safety_close_on") and beyond(side, price, ema27, rules["ema27_safety_close_atr"], atr) else None
    if net_pnl == 0:
        return None
    if rules.get("ema27_touch_close_on") and beyond(side, price, ema27, rules["ema27_touch_close_atr"], atr):
        return "close"
    if rules.get("ema27_touch_partial_on") and not partial_done and beyond(side, price, ema27, 0, atr):
        return "partial"
    return None


def candle_close_rule_on(settings) -> bool:
    """The hard «candle closed beyond the EMA27» exit is off while the touch-close setting is on."""
    return bool(getattr(settings, "ema27_close_candle_on", True)) and not getattr(settings, "ema27_touch_close_on", False)


async def apply(engine, p, price: float, rules: dict, updates: dict, net_pnl: float, fmt=lambda v: f"{v:.6g}") -> bool:
    """Runs the decision for one cross position on a monitor tick. True = the position was closed."""
    ema = getattr(engine, "ema27", {}).get(p.symbol)
    act = decide(rules, p.side, price, ema, p.atr, net_pnl, p.touch_partial_done)
    if act in ("close", "safety"):
        k = rules["ema27_touch_close_atr" if act == "close" else "ema27_safety_close_atr"]
        what = "con PnL positivo" if act == "close" else "con PnL negativo · cierre de seguridad EMA27"
        await engine.log("INFO" if act == "close" else "RISK", f"{p.symbol}: el precio tocó la EMA27 ({fmt(ema)}) y avanzó {k:g}×ATR en contra {what} ({net_pnl:+.2f}) · cierre de la posición {p.side.upper()}")
        await engine.db.positions.update_one({"_id": ObjectId(p.id)}, {"$set": updates})
        await engine.close_position(p.id, None if p.live else price, TOUCH_CLOSE_REASON if act == "close" else SAFETY_CLOSE_REASON)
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
