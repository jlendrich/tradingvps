"""Hard over-extension filter (Bybit, HotForex; never Pepperstone or Labs): no trend entry at the very top/bottom of a vertical impulse.
Evaluated on the last CLOSED candle before any AI call."""
RANGE_N = 20
RANGE_LONG_MAX, RANGE_SHORT_MIN = 0.82, 0.18
EMA_ATR_MAX = 1.8
RUN_N, RUN_ATR = 3, 1.5


def metrics(df, upto: int = None) -> dict:
    """`upto` = index after the last closed candle (default: df's last row is the forming candle)."""
    end = len(df) - 1 if upto is None else upto
    win, row = df.iloc[end - RANGE_N:end], df.iloc[end - 1]
    hi, lo, close, atr, ema = float(win["high"].max()), float(win["low"].min()), float(row["close"]), float(row["atr"]), float(row["ema20"])
    last = df.iloc[end - RUN_N:end]
    ups, downs = bool((last["close"] > last["open"]).all()), bool((last["close"] < last["open"]).all())
    move = float(last["close"].iloc[-1] - last["open"].iloc[0])
    return {"pos_rango_20": (close - lo) / (hi - lo) if hi > lo else 0.5, "dist_ema_atr": (close - ema) / atr if atr > 0 else 0.0,
            "run_atr": move / atr if atr > 0 else 0.0, "run_up": ups, "run_down": downs}


def check(df, side: str, upto: int = None) -> str:
    """Block reason (empty = OK)."""
    if len(df) < RANGE_N + 2 or not {"atr", "ema20"} <= set(df.columns):
        return ""
    m = metrics(df, upto)
    pos, dist = m["pos_rango_20"], m["dist_ema_atr"]
    why = []
    if side == "long":
        if pos >= RANGE_LONG_MAX:
            why.append(f"precio en {pos * 100:.0f}% del rango de 20 velas (máx. {RANGE_LONG_MAX * 100:.0f}% para LONG)")
        if dist > EMA_ATR_MAX:
            why.append(f"a {dist:.2f} ATR por encima de la EMA20 (máx. {EMA_ATR_MAX})")
        if m["run_up"] and m["run_atr"] > RUN_ATR:
            why.append(f"{RUN_N} velas alcistas seguidas sin retroceso (+{m['run_atr']:.2f} ATR)")
    else:
        if pos <= RANGE_SHORT_MIN:
            why.append(f"precio en {pos * 100:.0f}% del rango de 20 velas (mín. {RANGE_SHORT_MIN * 100:.0f}% para SHORT)")
        if -dist > EMA_ATR_MAX:
            why.append(f"a {-dist:.2f} ATR por debajo de la EMA20 (máx. {EMA_ATR_MAX})")
        if m["run_down"] and -m["run_atr"] > RUN_ATR:
            why.append(f"{RUN_N} velas bajistas seguidas sin retroceso ({m['run_atr']:.2f} ATR)")
    return ("Descartada por sobreextensión: " + " / ".join(why)) if why else ""


SWING_MIN_ATR = 0.65
SWING_PREFIX = "Bloqueo técnico: swing contrario cercano"


def swing_block(pa: dict, side: str) -> str:
    """LONG with a prior swing resistance / SHORT with a prior swing support closer than 0.65 ATR → block reason (empty = OK)."""
    opp = (pa or {}).get("opposing_swing_atr")
    if opp is None or opp >= SWING_MIN_ATR:
        return ""
    what = "resistencia" if side == "long" else "soporte"
    return f"{SWING_PREFIX}: {what} swing previo ({pa['opposing_swing']:.6g}) a {opp:.2f} ATR (mín. {SWING_MIN_ATR} ATR)"
