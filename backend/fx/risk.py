"""Position sizing in lots, PnL in USD and trailing logic for forex/metals (paper account in USD, HFM-style spreads, no commission)."""
import math
import ema27_touch
from fx.symbols import SPECS

LOT_STEP, MIN_LOT, MAX_LOT = 0.01, 0.01, 50.0


def quote_usd(symbol: str, tickers: dict) -> float:
    """USD value of 1 unit of the quote currency."""
    q = SPECS[symbol]["quote"]
    if q == "USD":
        return 1.0
    t = tickers.get(f"USD{q}")
    return 1.0 / t["price"] if t and t.get("price") else 1.0


def base_usd(symbol: str, tickers: dict, price: float) -> float:
    """USD value of 1 unit of the base asset (contract notional helper)."""
    b, q = SPECS[symbol]["base"], SPECS[symbol]["quote"]
    if b == "USD":
        return 1.0
    if q == "USD":
        return price
    t = tickers.get(f"{b}USD")
    if t and t.get("price"):
        return t["price"]
    t = tickers.get(f"USD{b}")
    return 1.0 / t["price"] if t and t.get("price") else price * quote_usd(symbol, tickers)


def usd_per_unit(symbol: str, lots: float, tickers: dict) -> float:
    """USD gained per 1.0 price unit move for `lots`."""
    return lots * SPECS[symbol]["contract"] * quote_usd(symbol, tickers)


def spread_cost(symbol: str, lots: float, tickers: dict, costs=None) -> float:
    """Cost of one side (entry or exit) in USD: half spread (+ half commission) of the broker account type."""
    from fx.broker import DEFAULT_COSTS
    return (costs or DEFAULT_COSTS).side_cost(symbol, lots, tickers)


def round_lots(lots: float, lot: dict = None) -> float:
    mn, step, mx = (lot["min"], lot["step"], lot["max"]) if lot else (MIN_LOT, LOT_STEP, MAX_LOT)
    lots = math.floor(lots / step + 1e-9) * step
    return round(min(lots, mx), 8) if lots >= mn - 1e-9 else 0.0


def account_usd(currency: str, tickers: dict) -> float:
    """USD value of 1 unit of the account currency (1.0 for USD, or when the rate is not available)."""
    c = (currency or "USD").upper()
    if c == "USD":
        return 1.0
    t = tickers.get(f"{c}USD")
    if t and t.get("price"):
        return float(t["price"])
    t = tickers.get(f"USD{c}")
    return 1 / float(t["price"]) if t and t.get("price") else 1.0


def position_size(equity: float, available: float, risk_pct: float, entry: float, sl: float, leverage: int, symbol: str, tickers: dict,
                  min_lot_max_risk: float = 0.0, lot: dict = None):
    """Returns (lots, margin_usd, real_risk_pct). Risk = equity × risk% lost if SL is hit; margin = notional / leverage.
    If the ideal size is below the minimum lot, the minimum is used when its risk stays ≤ min_lot_max_risk % of equity.
    `lot` = {min, step, max, contract?} from the broker (REAL mode); defaults to HFM 0.01 lots."""
    dist = abs(entry - sl)
    if dist <= 0 or entry <= 0 or equity <= 0:
        return 0.0, 0.0, 0.0
    min_lot = lot["min"] if lot else MIN_LOT
    contract = lot.get("contract") if lot and lot.get("contract") else SPECS[symbol]["contract"]
    per_lot_loss = dist * contract * quote_usd(symbol, tickers)
    lots = (equity * risk_pct / 100) / per_lot_loss
    notional_per_lot = contract * base_usd(symbol, tickers, entry)
    max_affordable = available * leverage * 0.95 / notional_per_lot
    if lots > max_affordable or lots < min_lot - 1e-9:
        return 0.0, 0.0, 0.0  # exact risk not tradable (margin or minimum lot): never open with a different risk
    lots = round_lots(lots, lot)
    if lots <= 0:
        return 0.0, 0.0, 0.0
    return lots, lots * notional_per_lot / leverage, round(per_lot_loss * lots / equity * 100, 2)


def min_lot_risk_pct(equity: float, entry: float, sl: float, symbol: str, tickers: dict, min_lot: float = MIN_LOT) -> float:
    """Risk (% of equity) of trading the minimum lot with this stop — used to explain rejected sizes."""
    if equity <= 0:
        return 0.0
    return round(abs(entry - sl) * usd_per_unit(symbol, min_lot, tickers) / equity * 100, 2)


def pnl(symbol: str, side: str, entry: float, price: float, lots: float, tickers: dict) -> float:
    move = (price - entry) if side == "long" else (entry - price)
    return move * usd_per_unit(symbol, lots, tickers)


def check_exit(side: str, sl: float, tp: float, price: float):
    if side == "long":
        if price <= sl:
            return sl, "SL"
        if price >= tp:
            return tp, "TP"
    else:
        if price >= sl:
            return sl, "SL"
        if price <= tp:
            return tp, "TP"
    return None, None


def update_trailing(side: str, entry: float, sl: float, initial_sl: float, atr: float, price: float, spread: float,
                    be_r: float = 1.0, trail_r: float = 1.5, trail_atr: float = 1.0, be_enabled: bool = True, trail_enabled: bool = True):
    """Breakeven (+spread) at +be_r R (only if `be_enabled`), ATR trailing (trail_atr × ATR) from +trail_r R (only if `trail_enabled`). Returns (new_sl, breakeven_flag)."""
    r = abs(entry - initial_sl)
    if r <= 0:
        return sl, False
    move = (price - entry) if side == "long" else (entry - price)
    new_sl = sl
    if side == "long":
        if be_enabled and move >= be_r * r:
            new_sl = max(new_sl, entry + spread)
        if trail_enabled and move >= trail_r * r:
            new_sl = max(new_sl, price - trail_atr * atr)
    else:
        if be_enabled and move >= be_r * r:
            new_sl = min(new_sl, entry - spread)
        if trail_enabled and move >= trail_r * r:
            new_sl = min(new_sl, price + trail_atr * atr)
    be = (new_sl >= entry) if side == "long" else (new_sl <= entry)
    return new_sl, be


DEFAULT_RULES = {"trailing_enabled": True, "breakeven_enabled": True, "be_start_r": 1.0, "trail_start_r": 1.5, "trail_atr_mult": 1.0,
                 "partial_tp_enabled": False, "partial_tp_r": 1.5, "partial_tp_pct": 50,
                 "ema_test_partial_enabled": False, "ema_test_partial_atr": 1.5, "ema_touch_exit_enabled": False,
                 "weekend_hold_be_only": True, "weekend_hold_fx_only": True,
                 "ema_partial_on": False, "ema_partial_pct": 50.0, "ema_partial_at_atr": 1.5, "ema_trail_on": False, "ema_trail_atr": 2.0, "ema_be_on": False, "ema_be_atr": 1.0, **ema27_touch.DEFAULTS}


WEEKEND_BE_ROOM_ATR = 0.5  # profit (in ATR, beyond breakeven) needed on Friday to move the stop to breakeven and keep the trade over the weekend


def weekend_hold(rules: dict, symbol: str, side: str, sl: float, be: float, atr: float, price: float) -> tuple:
    """EMA-cross test trade at the Friday close → (keep open?, stop to set or None, reason when closed)."""
    d = 1 if side == "long" else -1
    if rules["weekend_hold_fx_only"] and SPECS[symbol]["group"] == "Metales":
        return False, None, "metal: propenso a huecos de apertura"
    if not rules["weekend_hold_be_only"] or (sl - be) * d >= 0:
        return True, None, ""
    if (price - be) * d >= WEEKEND_BE_ROOM_ATR * atr:
        return True, be, ""
    return False, None, f"sin ganancia suficiente para dejar el stop en breakeven (hacen falta {WEEKEND_BE_ROOM_ATR:g}×ATR)"


def ema_exits(rules: dict, side: str, entry: float, atr: float, price: float, sl: float, be: float, partial_done: bool) -> dict:
    """Single-strategy bot (Pepperstone), three independent exits → {"partial": due now?, "sl": new stop or None, "why": "breakeven" | "trailing"}. The stop only ever tightens."""
    out = {"partial": False, "sl": None, "why": ""}
    if not atr or atr <= 0:
        return out
    d = 1 if side == "long" else -1
    fav = (price - entry) * d
    out["partial"] = bool(rules["ema_partial_on"]) and not partial_done and fav >= rules["ema_partial_at_atr"] * atr
    best = sl
    if rules["ema_be_on"] and fav >= rules["ema_be_atr"] * atr and (be - best) * d > 0:
        best, out["why"] = be, "breakeven"
    if rules["ema_trail_on"] and ((trail := price - d * rules["ema_trail_atr"] * atr) - best) * d > 0:
        best, out["why"] = trail, "trailing"
    out["sl"] = best if best != sl else None
    return out


def trade_rules(settings) -> dict:
    """Exit-management rules (trailing + partial take-profit) from FxSettings / bool / dict; missing fields = classic constants."""
    if isinstance(settings, dict):
        return {**DEFAULT_RULES, **settings}
    if isinstance(settings, bool):
        return {**DEFAULT_RULES, "trailing_enabled": settings}
    return {k: getattr(settings, k, v) for k, v in DEFAULT_RULES.items()}


def pos_rules(rules: dict, p) -> dict:
    """Per-operation overrides (manual orders) on top of the bot's current rules."""
    return {**rules, **p.manage} if getattr(p, "manage", None) else rules


def move_in_r(side: str, entry: float, initial_sl: float, price: float) -> float:
    r = abs(entry - initial_sl)
    return (((price - entry) if side == "long" else (entry - price)) / r) if r > 0 else 0.0


def tp_in_r(side: str, entry: float, initial_sl: float, tp: float) -> float:
    r = abs(entry - initial_sl)
    return abs(tp - entry) / r if r > 0 else 0.0


def partial_lots(lots: float, pct: int, lot: dict = None) -> float:
    """Lots to close at the partial take-profit; 0 when either leg would fall below the broker minimum."""
    mn, step = (lot["min"], lot["step"]) if lot else (MIN_LOT, LOT_STEP)
    part = round(math.floor(lots * pct / 100 / step + 1e-9) * step, 8)
    if part < mn - 1e-9 or round(lots - part, 8) < mn - 1e-9:
        return 0.0
    return part
