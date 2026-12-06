import ema27_touch
import instruments
from instruments import floor_step

FEE_RATE = 0.00055
MAKER_FEE = 0.0002
SLIPPAGE = 0.0002
MIN_NOTIONAL = 5.0
# Bybit USDT perpetuals: (min order qty, qty step)
LOT_SIZES = {
    "BTCUSDT": (0.001, 0.001), "ETHUSDT": (0.01, 0.01), "SOLUSDT": (0.1, 0.1), "XRPUSDT": (1, 1),
    "BNBUSDT": (0.01, 0.01), "DOGEUSDT": (1, 1), "AVAXUSDT": (0.1, 0.1), "LINKUSDT": (0.1, 0.1),
    "ADAUSDT": (1, 1), "NEARUSDT": (0.1, 0.1), "SUIUSDT": (10, 10), "LTCUSDT": (0.1, 0.1),
}


DEFAULT_LOT = (0.001, 0.001)


def lot_spec(symbol: str) -> dict:
    """PAPER lot of a pair: Bybit's real one (public API or its Mongo snapshot, see instruments.py), else the static table above."""
    spec = instruments.SPECS.get(symbol)
    if spec:
        return spec
    min_qty, step = LOT_SIZES.get(symbol, DEFAULT_LOT)
    return {"qty_step": step, "min_qty": min_qty, "min_notional": MIN_NOTIONAL, "source": instruments.STATIC}


def _lot(symbol: str, lot: tuple = None) -> tuple:
    if lot:
        return lot
    spec = lot_spec(symbol)
    return spec["min_qty"], spec["qty_step"]


def lot_qty(symbol: str, qty: float, lot: tuple = None) -> float:
    min_qty, step = _lot(symbol, lot)
    qty = floor_step(qty, step)
    return qty if qty >= min_qty else 0.0


def position_size(equity: float, available: float, risk_pct: float, entry: float, sl: float, leverage: int,
                  symbol: str = None, lot: tuple = None, min_notional: float = None):
    if min_notional is None:
        min_notional = lot_spec(symbol)["min_notional"] if symbol and not lot else MIN_NOTIONAL
    dist = abs(entry - sl)
    if dist <= 0 or entry <= 0:
        return 0.0, 0.0
    qty = (equity * risk_pct / 100) / dist
    if qty * entry > available * leverage * 0.95:
        return 0.0, 0.0  # not enough margin for the exact risk: never open a smaller (or bigger) position
    if symbol or lot:
        qty = lot_qty(symbol, qty, lot)
    if qty * entry < min_notional:
        return 0.0, 0.0
    return qty, qty * entry / leverage


def pnl(side: str, entry: float, price: float, qty: float) -> float:
    return (price - entry) * qty if side == "long" else (entry - price) * qty


def check_exit(side: str, sl: float, tp: float, high: float, low: float):
    if side == "long":
        if low <= sl:
            return sl, "SL"
        if high >= tp:
            return tp, "TP"
    else:
        if high >= sl:
            return sl, "SL"
        if low <= tp:
            return tp, "TP"
    return None, None


def update_trailing(side: str, entry: float, sl: float, initial_sl: float, atr: float, price: float,
                    be_r: float = 1.0, trail_r: float = 1.5, trail_atr: float = 1.0, be_enabled: bool = True, trail_enabled: bool = True):
    """Breakeven at +be_r R (only if `be_enabled`), ATR trailing (trail_atr × ATR) from +trail_r R (only if `trail_enabled`). Returns (new_sl, breakeven_flag)."""
    r = abs(entry - initial_sl)
    if r <= 0:
        return sl, False
    move = (price - entry) if side == "long" else (entry - price)
    new_sl = sl
    if side == "long":
        if be_enabled and move >= be_r * r:
            new_sl = max(new_sl, entry * (1 + 2 * FEE_RATE))
        if trail_enabled and move >= trail_r * r:
            new_sl = max(new_sl, price - trail_atr * atr)
    else:
        if be_enabled and move >= be_r * r:
            new_sl = min(new_sl, entry * (1 - 2 * FEE_RATE))
        if trail_enabled and move >= trail_r * r:
            new_sl = min(new_sl, price + trail_atr * atr)
    be = (new_sl >= entry) if side == "long" else (new_sl <= entry)
    return new_sl, be


DEFAULT_RULES = {"trailing_enabled": True, "breakeven_enabled": True, "be_start_r": 1.0, "trail_start_r": 1.5, "trail_atr_mult": 1.0,
                 "partial_tp_enabled": False, "partial_tp_r": 1.5, "partial_tp_pct": 50,
                 "ema_test_partial_enabled": False, "ema_test_partial_atr": 1.5,
                 "ema_partial_on": False, "ema_partial_pct": 50.0, "ema_partial_at_atr": 1.5, "ema_trail_on": False, "ema_trail_atr": 2.0, "ema_be_on": False, "ema_be_atr": 1.0, "ema27_close_candle_on": True, **ema27_touch.DEFAULTS,
                 "c2_sl_r": 1.0, "c2_partial_on": False, "c2_partial_r": 1.0, "c2_partial_pct": 50.0, "c2_trail_on": False, "c2_trail_r": 1.0, "c2_be_on": False, "c2_be_r": 1.0}


def c2_exit_rules(rules: dict) -> dict:
    """Cripto Bot 2: its partial / trailing / breakeven (in R) mapped onto the EMA-cross exit keys, to be used with 1R as the distance unit."""
    return {**rules, "ema_partial_on": rules["c2_partial_on"], "ema_partial_at_atr": rules["c2_partial_r"], "ema_partial_pct": rules["c2_partial_pct"],
            "ema_trail_on": rules["c2_trail_on"], "ema_trail_atr": rules["c2_trail_r"], "ema_be_on": rules["c2_be_on"], "ema_be_atr": rules["c2_be_r"]}


EMA_PARTIAL_PCT = 50


def ema_partial_due(rules: dict, side: str, entry: float, atr: float, price: float, done: bool) -> bool:
    """Test cruce EMA: bank half and go to breakeven once price runs ema_test_partial_atr × ATR in favour."""
    if done or not rules.get("ema_test_partial_enabled") or not atr or atr <= 0:
        return False
    return ((price - entry) if side == "long" else (entry - price)) >= rules["ema_test_partial_atr"] * atr


def be_allowed(rules: dict, partial_done: bool) -> bool:
    """Breakeven is an independent toggle: it no longer waits for the partial take-profit."""
    return bool(rules["breakeven_enabled"])


def trade_rules(settings) -> dict:
    """Exit-management rules (breakeven + trailing + partial take-profit) from a Settings object; missing fields fall back to the classic constants."""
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
    if r <= 0:
        return 0.0
    return ((price - entry) if side == "long" else (entry - price)) / r


def tp_in_r(side: str, entry: float, initial_sl: float, tp: float) -> float:
    r = abs(entry - initial_sl)
    return abs(tp - entry) / r if r > 0 else 0.0


def partial_qty(symbol: str, qty: float, pct: int, lot: tuple = None) -> float:
    """Quantity to close at the partial take-profit; 0 when either leg would fall below the exchange minimum lot."""
    min_qty, step = _lot(symbol, lot)
    part = floor_step(qty * pct / 100, step)
    if part < min_qty or round(qty - part, 8) < min_qty:
        return 0.0
    return part
