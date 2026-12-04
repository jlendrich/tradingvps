from typing import Optional
from indicators import snapshot

STRATEGY_INFO = {
    "trend_ema": {
        "name": "Tendencia Multi-Confirmación",
        "rules": "Cruce EMA9/EMA21 a favor de EMA200 + RSI 50-70 (long) / 30-50 (short) + MACD + ADX/Volumen. SL 1.5×ATR, TP 3×ATR (R:R 1:2).",
        "basis": "Trend following clásico (Dennis, Seykota): cortar pérdidas rápido y dejar correr ganancias con filtro de tendencia mayor.",
    },
    "mean_reversion": {
        "name": "Reversión a la Media",
        "rules": "Cierre fuera de Bandas de Bollinger(20,2) que regresa al interior + RSI extremo + ADX<25 (mercado lateral). TP en banda media, SL 1.5×ATR.",
        "basis": "Bollinger + RSI en rangos: alta tasa de acierto cuando no hay tendencia fuerte.",
    },
    "breakout_turtle": {
        "name": "Ruptura Turtle (Donchian 20)",
        "rules": "Ruptura del máximo/mínimo de 20 velas con volumen ≥1.5× y ADX>20 a favor de EMA50. SL 2×ATR (N), TP 4×ATR.",
        "basis": "Sistema de las Tortugas de Richard Dennis (1983), uno de los casos de éxito más documentados del trading sistemático.",
    },
    "supertrend_momentum": {
        "name": "Supertrend + Momentum",
        "rules": "Giro del Supertrend(10, 3×ATR) en las últimas 2 velas confirmado por precio sobre/bajo EMA50, RSI a favor (>50 / <50) y ADX con fuerza. SL 2×ATR, TP 4×ATR.",
        "basis": "Seguimiento de tendencia con stop dinámico de volatilidad (Olivier Seban); popular en cripto por filtrar el ruido lateral.",
    },
    "ema_pullback": {
        "name": "Pullback a EMA21",
        "rules": "Tendencia definida (EMA50 sobre/bajo EMA200 y precio a favor), retroceso que toca la EMA21 y vela de continuación que cierra de nuevo a favor con RSI sin sobreextensión. SL 1.5×ATR, TP 3×ATR.",
        "basis": "Compra de retrocesos en tendencia (Raschke, Minervini): entrar a favor de la tendencia con un stop más ajustado que en la ruptura.",
    },
    "ema_cross": {
        "name": "Cruce EMA 10/20",
        "rules": "La EMA10 cruza la EMA20 al cierre de la vela (al alza → largo, a la baja → corto) con el precio a favor de la EMA200 (tendencia mayor) y ADX>20 (sin laterales); en criterios estrictos las EMAs deben ir ordenadas 10/20/50. SL de protección 2×ATR, objetivo lejano 6×ATR (3R) y salida clásica: se cierra en cuanto las EMAs vuelven a cruzarse al revés, dejando correr la tendencia (el trailing del bot, si está activo, también puede cerrarla antes). Apagada por defecto.",
        "basis": "Cruce de medias rápido de los swing traders (9/21 ≈ 10/20). En backtests publicados ronda el 40-47 % de acierto con profit factor 1,6-3 en activos con tendencia; su punto débil son los rangos, por eso se exige la media de 200 y ADX.",
    },
}

MODES = {
    "strict": dict(trend_rsi=(50, 70), trend_macd=True, trend_ema200=True, trend_min_score=5, adx_conf=20, vol_conf=1.0,
                   mr_adx=22, mr_rsi=35, mr_range=True, turtle_vol=1.5, turtle_adx=20, st_adx=20, pb_adx=20, pb_rsi=(40, 65), xc_adx=20, xc_ema200=True, xc_stack=True),
    "relaxed": dict(trend_rsi=(45, 75), trend_macd=True, trend_ema200=True, trend_min_score=4, adx_conf=15, vol_conf=0.8,
                    mr_adx=22, mr_rsi=35, mr_range=True, turtle_vol=1.2, turtle_adx=15, st_adx=15, pb_adx=15, pb_rsi=(35, 70), xc_adx=15, xc_ema200=True, xc_stack=False),
    "minimal": dict(trend_rsi=(40, 80), trend_macd=False, trend_ema200=False, trend_min_score=4, adx_conf=10, vol_conf=0.6,
                    mr_adx=22, mr_rsi=35, mr_range=True, turtle_vol=1.0, turtle_adx=10, st_adx=10, pb_adx=10, pb_rsi=(30, 75), xc_adx=0, xc_ema200=False, xc_stack=False),
}
MODE_INFO = {
    "strict": {"name": "Estrictos", "desc": "Umbrales originales: todas las confirmaciones deben coincidir"},
    "relaxed": {"name": "Relajados", "desc": "RSI y ADX más amplios, volumen menos exigente: ~2× más señales"},
    "minimal": {"name": "Mínimos", "desc": "Solo la condición principal de cada estrategia: máxima frecuencia, mínima calidad"},
}


def _signal(side, row, sl, tp, strategy, reasons, score, key_ts, tp_mode="atr"):
    return {
        "side": side, "strategy": strategy, "price": float(row["close"]), "sl": float(sl), "tp": float(tp),
        "atr": float(row["atr"]), "score": score, "reasons": reasons, "key_ts": int(key_ts), "tp_mode": tp_mode,
        "indicators": snapshot(row),
    }


def _k(params, key, default):
    return float((params or {}).get(key) or default)


def _rsi_ok(rsi, band, long):
    lo, hi = band
    return lo < rsi < hi if long else (100 - hi) < rsi < (100 - lo)


def _against_htf(htf, long):
    return htf is not None and htf == (-1 if long else 1)


def _with_htf(htf, long):
    return htf is not None and htf == (1 if long else -1)


def _atr_levels(r, long, params, sl_def, tp_def):
    atr = r["atr"]
    sl_k, tp_k = _k(params, "sl_atr", sl_def), _k(params, "tp_atr", tp_def)
    sl = r["close"] - sl_k * atr if long else r["close"] + sl_k * atr
    tp = r["close"] + tp_k * atr if long else r["close"] - tp_k * atr
    return sl, tp


PULLBACK_RR = 2.0  # ema_pullback: TP = 2 × the SL distance (SL 1×ATR → TP 2×ATR)
MIN_TREND_ADX = 20  # ema_pullback / supertrend_momentum never trade a sideways market (ADX 10-19), whatever the «Criterios de entrada» mode


def _structure(df, i, long: bool) -> bool:
    """Active short/medium-term structure: close beyond the EMA50, EMA9 beyond the EMA21 and the EMA21 sloping the same way."""
    r, slope = df.iloc[i], df.iloc[i]["ema21"] - df.iloc[i - 1]["ema21"]
    return bool(r["close"] > r["ema50"] and r["ema9"] > r["ema21"] and slope > 0) if long else bool(r["close"] < r["ema50"] and r["ema9"] < r["ema21"] and slope < 0)


def trend_ema(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r = df.iloc[i]
    cross = None
    for j in range(i, i - 3, -1):
        a, b = df.iloc[j], df.iloc[j - 1]
        if a["ema9"] > a["ema21"] and b["ema9"] <= b["ema21"]:
            cross = ("long", int(a["ts"]))
            break
        if a["ema9"] < a["ema21"] and b["ema9"] >= b["ema21"]:
            cross = ("short", int(a["ts"]))
            break
    if not cross:
        return None
    side, key_ts = cross
    long = side == "long"
    aligned = r["ema9"] > r["ema21"] if long else r["ema9"] < r["ema21"]
    trend_ok = _structure(df, i, long)  # active short/medium-term structure: no wait for the slow EMA50/EMA200 (or EMA200) confirmation after a sharp turn
    rsi_ok = _rsi_ok(r["rsi"], m["trend_rsi"], long)
    macd_ok = (r["macd_hist"] > 0 if long else r["macd_hist"] < 0) if m["trend_macd"] else True
    if not (aligned and trend_ok and rsi_ok and macd_ok and r["adx"] >= MIN_TREND_ADX) or _against_htf(htf, long):
        return None
    reasons = [
        f"Cruce {'alcista' if long else 'bajista'} EMA9/EMA21",
        f"Precio {'sobre' if long else 'bajo'} EMA50 y EMA21 con pendiente {'positiva' if long else 'negativa'}",
        f"RSI {r['rsi']:.1f} en zona de momentum",
    ]
    if m["trend_macd"]:
        reasons.append(f"MACD histograma {'positivo' if long else 'negativo'}")
    score = 4
    if r["adx"] > m["adx_conf"]:
        score += 1
        reasons.append(f"ADX {r['adx']:.1f} (tendencia con fuerza)")
    if r["vol_ratio"] >= m["vol_conf"]:
        score += 1
        reasons.append(f"Volumen {r['vol_ratio']:.2f}× el promedio")
    if _with_htf(htf, long):
        score += 1
        reasons.append("Temporalidad superior a favor")
    if score < m["trend_min_score"]:
        return None
    sl, tp = _atr_levels(r, long, params, 1.5, 3.0)
    return _signal(side, r, sl, tp, "trend_ema", reasons, score, key_ts)


MR_REJECTION_WICK = 0.4   # re-entry candle of the wrong colour still counts with a rejection wick ≥ 40 % of its range
MR_MAX_BREAK_VOL = 2.0    # the candle that pierced the band with more relative volume than this = real breakout, not exhaustion
MR_TP_BUFFER_ATR = 0.2    # TP this far in front of the 20-period mean or the nearest opposing swing
MR_MIN_RR = 1.3


def _opposing_swing(df, i, long: bool, ref: float, lookback: int = 60, k: int = 3):
    """Nearest confirmed pivot high above (long) / pivot low below (short) the entry in the last `lookback` candles."""
    col = df["high" if long else "low"].values
    best = None
    for j in range(max(k, i - lookback), i - k + 1):
        win = col[j - k:j + k + 1]
        if long and col[j] >= win.max() and col[j] > ref:
            best = col[j] if best is None else min(best, col[j])
        elif not long and col[j] <= win.min() and col[j] < ref:
            best = col[j] if best is None else max(best, col[j])
    return None if best is None else float(best)


def mean_reversion(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r, p = df.iloc[i], df.iloc[i - 1]
    if r["adx"] >= m["mr_adx"]:
        return None
    atr = r["atr"]
    sl_k = _k(params, "sl_atr", 1.5)
    strict = bool(m.get("mr_range"))  # real ranges only: RSI extreme (inclusive), re-entry candle in our favour, no explosive breakout, TP with margin
    rsi_lo, rsi_hi = (p["rsi"] <= m["mr_rsi"], p["rsi"] >= 100 - m["mr_rsi"]) if strict else (p["rsi"] < m["mr_rsi"], p["rsi"] > 100 - m["mr_rsi"])
    if p["close"] < p["bb_low"] and r["close"] > r["bb_low"] and rsi_lo:
        side, sl, tp = "long", r["close"] - sl_k * atr, r["bb_mid"]
    elif p["close"] > p["bb_up"] and r["close"] < r["bb_up"] and rsi_hi:
        side, sl, tp = "short", r["close"] + sl_k * atr, r["bb_mid"]
    else:
        return None
    long = side == "long"
    extra = []
    if strict:
        rng = r["high"] - r["low"]
        wick = (min(r["open"], r["close"]) - r["low"]) if long else (r["high"] - max(r["open"], r["close"]))
        turned = (r["close"] > r["open"]) if long else (r["close"] < r["open"])
        if not (turned or (rng > 0 and wick / rng >= MR_REJECTION_WICK)) or p["vol_ratio"] > MR_MAX_BREAK_VOL:
            return None
        swing = _opposing_swing(df, i, long, r["close"])
        target = tp if swing is None else (min(tp, swing) if long else max(tp, swing))
        tp = target - MR_TP_BUFFER_ATR * atr if long else target + MR_TP_BUFFER_ATR * atr
        extra = [f"Vela de reingreso {'verde' if long else 'roja'}" if turned else f"Rechazo {'inferior' if long else 'superior'} en la vela de reingreso",
                 f"Volumen de la perforación {p['vol_ratio']:.2f}× (≤ {MR_MAX_BREAK_VOL:g}×: agotamiento, no ruptura)",
                 f"TP {MR_TP_BUFFER_ATR:g}×ATR antes de {'la media de 20' if target == r['bb_mid'] else 'el swing contrario más cercano'}"]
    reward = (tp - r["close"]) if long else (r["close"] - tp)
    if reward < (MR_MIN_RR if strict else 1.0) * abs(r["close"] - sl):
        return None
    sig = _mr_signal(side, r, p, sl, tp, m, extra)
    sig["indicators"].update(bb_upper=sig["indicators"].get("bb_up"), bb_lower=sig["indicators"].get("bb_low"))  # explicit names for the AI (bb_mid is already there)
    return sig


def _mr_signal(side, r, p, sl, tp, m, extra):
    long = side == "long"
    reasons = [
        f"Reingreso a Bollinger desde banda {'inferior' if long else 'superior'}",
        f"RSI previo {p['rsi']:.1f} en {'sobreventa' if long else 'sobrecompra'}",
        f"ADX {r['adx']:.1f}: mercado lateral",
        *(extra or ["Objetivo en la media de 20 periodos"]),
    ]
    score = 4 + (1 if r["vol_ratio"] >= m["vol_conf"] else 0)
    return _signal(side, r, sl, tp, "mean_reversion", reasons, score, r["ts"], tp_mode="fixed")


def breakout_turtle(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r, p = df.iloc[i], df.iloc[i - 1]
    if r["vol_ratio"] < m["turtle_vol"] or r["adx"] <= m["turtle_adx"]:
        return None
    if r["close"] > r["don_high"] and p["close"] <= p["don_high"] and r["close"] > r["ema50"]:
        side = "long"
    elif r["close"] < r["don_low"] and p["close"] >= p["don_low"] and r["close"] < r["ema50"]:
        side = "short"
    else:
        return None
    long = side == "long"
    if _against_htf(htf, long):
        return None
    sl, tp = _atr_levels(r, long, params, 2.0, 4.0)
    reasons = [
        f"Ruptura del {'máximo' if long else 'mínimo'} de 20 velas (Donchian)",
        f"Volumen {r['vol_ratio']:.2f}× el promedio",
        f"ADX {r['adx']:.1f}",
        f"Precio {'sobre' if long else 'bajo'} EMA50",
    ]
    score = 5 + (1 if _with_htf(htf, long) else 0)
    return _signal(side, r, sl, tp, "breakout_turtle", reasons, score, r["ts"])




IMPULSE = dict(vol=1.8, range_atr=1.5, lookback=10, adx=22, sl_atr=1.8, tp_atr=3.2, htf_free_vol=2.0)  # volume ≥ 2.0× = regime break: the 4H trend filter is ignored


def _impulse(df, i, htf=None) -> Optional[dict]:
    """«Impulso rápido»: a closed breakout candle (volume ≥ 1.8×, range ≥ 1.5 ATR) through the high/low of the last 10 candles with ADX ≥ 22 fires at once,
    even if the price crossed the EMA50 on that same candle and the Supertrend has not flipped yet. Fixed SL 1.8×ATR / TP 3.2×ATR."""
    q = IMPULSE
    if i < q["lookback"] + 1:
        return None
    r, atr = df.iloc[i], df.iloc[i]["atr"]
    if not atr > 0 or r["vol_ratio"] < q["vol"] or r["high"] - r["low"] < q["range_atr"] * atr or r["adx"] < q["adx"]:
        return None
    prev = df.iloc[i - q["lookback"]:i]
    if r["close"] > prev["high"].max() and r["close"] > r["open"] and r["close"] > r["ema50"]:
        long = True
    elif r["close"] < prev["low"].min() and r["close"] < r["open"] and r["close"] < r["ema50"]:
        long = False
    else:
        return None
    against = _against_htf(htf, long)
    if against and r["vol_ratio"] < q["htf_free_vol"]:
        return None
    d = 1 if long else -1
    reasons = [*([f"Ruptura de régimen (volumen ≥ {q['htf_free_vol']:g}×): entra aunque la tendencia del marco superior aún sea contraria"] if against else []), f"Impulso rápido: vela de ruptura {'alcista' if long else 'bajista'} de {(r['high'] - r['low']) / atr:.1f}×ATR con volumen {r['vol_ratio']:.1f}×",
               f"Cierra {'por encima del máximo' if long else 'por debajo del mínimo'} de las últimas {q['lookback']} velas y {'sobre' if long else 'bajo'} la EMA50",
               f"ADX {r['adx']:.1f}", f"SL {q['sl_atr']:g}×ATR · TP {q['tp_atr']:g}×ATR (niveles fijos del impulso)"]
    sig = _signal("long" if long else "short", r, r["close"] - d * q["sl_atr"] * atr, r["close"] + d * q["tp_atr"] * atr, "supertrend_momentum", reasons,
                  5 + (1 if _with_htf(htf, long) else 0), r["ts"])
    return {**sig, "trigger": "impulse", **({"htf_override": True} if against else {})}


def supertrend_momentum(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r = df.iloc[i]
    flip = None
    for j in (i, i - 1):
        a, b = df.iloc[j], df.iloc[j - 1]
        if a["st_dir"] != 0 and b["st_dir"] != 0 and a["st_dir"] != b["st_dir"]:
            flip = ("long" if a["st_dir"] == 1 else "short", int(a["ts"]))
            break
    if not flip:
        return _impulse(df, i, htf)
    side, key_ts = flip
    long = side == "long"
    still = r["st_dir"] == (1 if long else -1)
    ema_ok = r["close"] > r["ema50"] if long else r["close"] < r["ema50"]
    rsi_ok = r["rsi"] > 50 if long else r["rsi"] < 50
    if not (still and ema_ok and rsi_ok and r["adx"] >= max(m["st_adx"], MIN_TREND_ADX)) or _against_htf(htf, long):
        return None
    reasons = [
        f"Supertrend girado a {'alcista' if long else 'bajista'} en {r['st']:.4g}",
        f"Precio {'sobre' if long else 'bajo'} EMA50",
        f"RSI {r['rsi']:.1f} {'>' if long else '<'} 50 (momentum a favor)",
        f"ADX {r['adx']:.1f}",
    ]
    score = 4 + (1 if r["adx"] > 25 else 0) + (1 if r["vol_ratio"] >= m["vol_conf"] else 0) + (1 if _with_htf(htf, long) else 0)
    sl, tp = _atr_levels(r, long, params, 2.0, 4.0)
    return _signal(side, r, sl, tp, "supertrend_momentum", reasons, score, key_ts)


def ema_pullback(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r, p = df.iloc[i], df.iloc[i - 1]
    if r["adx"] < max(m["pb_adx"], MIN_TREND_ADX):
        return None
    up, down = _structure(df, i, True), _structure(df, i, False)  # close vs EMA50, EMA9 vs EMA21 and EMA21 slope (EMA50 may still be on the wrong side of EMA200)
    if up and p["low"] <= p["ema21"] and r["close"] > r["ema21"] and r["close"] > r["open"] and _rsi_ok(r["rsi"], m["pb_rsi"], True):
        side = "long"
    elif down and p["high"] >= p["ema21"] and r["close"] < r["ema21"] and r["close"] < r["open"] and _rsi_ok(r["rsi"], m["pb_rsi"], False):
        side = "short"
    else:
        return None
    long = side == "long"
    if _against_htf(htf, long):
        return None
    reasons = [
        f"Estructura {'alcista' if long else 'bajista'}: precio {'sobre' if long else 'bajo'} EMA50, EMA9 {'sobre' if long else 'bajo'} EMA21 y EMA21 {'subiendo' if long else 'bajando'}",
        f"Retroceso tocó la EMA21 y la vela cierra de nuevo {'por encima' if long else 'por debajo'}",
        f"RSI {r['rsi']:.1f} sin sobreextensión",
        f"ADX {r['adx']:.1f}",
    ]
    score = 4 + (1 if r["adx"] > 25 else 0) + (1 if r["vol_ratio"] >= m["vol_conf"] else 0) + (1 if _with_htf(htf, long) else 0)
    sl_k = _k(params, "sl_atr", 1.5)
    sl, tp = _atr_levels(r, long, {**(params or {}), "tp_atr": PULLBACK_RR * sl_k}, 1.5, PULLBACK_RR * sl_k)  # R:R exactly 2:1 (an optimized 6×ATR TP is never reached intraday)
    return _signal(side, r, sl, tp, "ema_pullback", reasons, score, r["ts"])


def ema_cross(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    r = df.iloc[i]
    cross = None
    for j in (i, i - 1):  # the cross on this closed candle or the previous one (the bot may scan a little late)
        a, b = df.iloc[j], df.iloc[j - 1]
        if a["ema10"] > a["ema20"] and b["ema10"] <= b["ema20"]:
            cross = ("long", int(a["ts"]))
            break
        if a["ema10"] < a["ema20"] and b["ema10"] >= b["ema20"]:
            cross = ("short", int(a["ts"]))
            break
    if not cross:
        return None
    side, key_ts = cross
    long = side == "long"
    aligned = r["ema10"] > r["ema20"] if long else r["ema10"] < r["ema20"]
    ref_n = 200 if m["xc_ema200"] else 50
    trend_ok = r["close"] > r[f"ema{ref_n}"] if long else r["close"] < r[f"ema{ref_n}"]
    stack_ok = (r["ema20"] > r["ema50"] if long else r["ema20"] < r["ema50"]) if m["xc_stack"] else True
    if not (aligned and trend_ok and stack_ok and r["adx"] > m["xc_adx"]) or _against_htf(htf, long):
        return None
    reasons = [
        f"EMA10 cruza {'al alza' if long else 'a la baja'} la EMA20 al cierre de la vela",
        f"Precio {'sobre' if long else 'bajo'} EMA{ref_n} (tendencia mayor a favor)",
    ]
    if m["xc_adx"]:
        reasons.append(f"ADX {r['adx']:.1f} > {m['xc_adx']}: mercado con tendencia, no lateral")
    if m["xc_stack"]:
        reasons.append("EMAs ordenadas 10/20/50")
    score = 4
    if (r["rsi"] > 50) == long:
        score += 1
        reasons.append(f"RSI {r['rsi']:.1f} a favor del momentum")
    if r["vol_ratio"] >= m["vol_conf"]:
        score += 1
        reasons.append(f"Volumen {r['vol_ratio']:.2f}× el promedio")
    if _with_htf(htf, long):
        score += 1
        reasons.append("Temporalidad superior a favor")
    reasons.append("Salida: cierre al cruce contrario de las EMAs (SL 2×ATR de protección)")
    sl, tp = _atr_levels(r, long, params, 2.0, 6.0)
    return _signal(side, r, sl, tp, "ema_cross", reasons, score, key_ts)


EMA_TEST = "ema_test"
EMA_TEST_TAG = "Cruce EMAs Especial"
SAFETY_SL_ATR = 3.0  # wide emergency stop: only a violent move against the position closes it before the opposite cross
STRATEGY_INFO[EMA_TEST] = {
    "name": "Test cruce EMA 9/21",
    "rules": "EXPERIMENTAL · Cruce puro de EMA9/EMA21 al cierre de la vela: al alza abre largo, a la baja abre corto. Sin TP: la posición se cierra "
             "(y se invierte) en el siguiente cruce contrario. Solo un SL de seguridad a 3×ATR contra movimientos violentos entre cierres de vela. "
             "Sin filtros (salvo el ADX opcional), sin IA de aprobación ni revisión. Solo en los pares del test.",
    "basis": "Sistema stop-and-reverse clásico de medias móviles para medir la rentabilidad bruta del cruce antes de añadirle filtros.",
}


def ema_test_params(settings) -> dict:
    """Entry params of the test from a Settings / FxSettings object (the confirmed entry replaces the plain ADX filter)."""
    sl_k = float(getattr(settings, "ema_sl_atr", SAFETY_SL_ATR) or SAFETY_SL_ATR)
    sl = {"ema_test_sl_atr": sl_k} if sl_k != SAFETY_SL_ATR else {}
    if settings.ema_test_confirm_enabled:
        return {"ema_test_confirm": {"adx": settings.ema_test_confirm_adx, "dist_atr": settings.ema_test_confirm_dist_atr, "bars": settings.ema_test_confirm_bars, **({"sl_atr": sl_k} if sl else {})}}
    return {**({"ema_test_adx_min": settings.ema_test_adx_min} if settings.ema_test_adx_filter else {}), **sl}


def _ema_test_confirmed(df, i, c: dict) -> Optional[dict]:
    """Confirmed entry: after an EMA9/21 cross, enter on the FIRST candle (within `bars` of the cross) whose ADX exceeds `adx`,
    and only if the EMAs are still closer than `dist_atr` × ATR on that candle; otherwise the cross is discarded."""
    e10, e20, adx = df["ema9"].values, df["ema21"].values, df["adx"].values
    up = e10[i] > e20[i]
    if e10[i] == e20[i]:
        return None
    cross = next((j for j in range(i, max(i - int(c["bars"]), 0) - 1, -1) if (e10[j - 1] <= e20[j - 1] if up else e10[j - 1] >= e20[j - 1])), None)
    if cross is None or not adx[i] > c["adx"] or any(adx[k] > c["adx"] for k in range(cross, i)):
        return None
    a = df.iloc[i]
    gap = abs(e10[i] - e20[i]) / a["atr"] if a["atr"] > 0 else float("inf")
    if gap >= c["dist_atr"]:
        return None
    long = bool(up)
    if not candle_colour_ok(a, long):
        return None
    sl_k = float(c.get("sl_atr") or SAFETY_SL_ATR)
    sl, tp = _atr_levels(a, long, None, sl_k, 2 * sl_k)
    reasons = [f"EMA9 cruzó {'al alza' if long else 'a la baja'} la EMA21 hace {i - cross} vela(s) (máx. {int(c['bars'])})",
               f"Entrada confirmada: ADX {adx[i]:.1f} > {c['adx']:g} con las EMAs a {gap:.2f}×ATR (máx. {c['dist_atr']:g}×ATR)",
               f"Vela de la señal {'verde' if long else 'roja'} al cierre · SL de seguridad {sl_k:g}×ATR · salida en el siguiente cruce contrario"]
    return {**_signal("long" if long else "short", a, sl, tp, EMA_TEST, reasons, 3, int(a["ts"])), "exit_mode": "cross"}


def simple_cross(df, i) -> Optional[dict]:
    """Cripto Bot 2: a NEW EMA9/21 cross between candle i-1 (closed) and candle i (closed, or the live forming one) · no colour, ADX or confirmation.
    SL/TP are placeholders: the bot sets the SL from its fixed size and N×R."""
    a, b = df.iloc[i], df.iloc[i - 1]
    if a["ema9"] > a["ema21"] and b["ema9"] <= b["ema21"]:
        side = "long"
    elif a["ema9"] < a["ema21"] and b["ema9"] >= b["ema21"]:
        side = "short"
    else:
        return None
    long = side == "long"
    sl, tp = _atr_levels(a, long, None, SAFETY_SL_ATR, 2 * SAFETY_SL_ATR)
    reasons = [f"EMA9 {'por encima' if long else 'por debajo'} de la EMA21 tras un cruce nuevo", "Cripto Bot 2 · SL por N×R con tamaño fijo · salida y giro en el cruce contrario"]
    return {**_signal(side, a, sl, tp, EMA_TEST, reasons, 3, int(a["ts"])), "exit_mode": "cross"}


SLOPE_REASON = "PENDIENTE_EMA9"  # Cripto Bot 2: the EMA9 points against the trade


def ema9_slope_atr(ema9_now: float, ema9_prev: float, atr: float) -> float:
    """EMA9 change over one candle in ATR units: > 0 rising, < 0 falling, 0 flat."""
    return (ema9_now - ema9_prev) / atr if atr else 0.0


def slope_against(side: str, slope: float, min_atr: float) -> bool:
    """A buy closes when the EMA9 falls more than min_atr; a sell when it rises more than min_atr (flat never closes)."""
    return slope < -min_atr if side == "long" else slope > min_atr


def candle_colour_ok(a, long: bool) -> bool:
    """The signal candle must close green for a buy and red for a sell."""
    return float(a["close"]) > float(a["open"]) if long else float(a["close"]) < float(a["open"])


def ema_test(df, i, htf=None, params=None, m=None) -> Optional[dict]:
    """Raw EMA9/EMA21 cross on the closed candle `i`. The SL/TP returned are VIRTUAL (2×ATR / 6×ATR): used only for position sizing and R metrics, never executed."""
    if (params or {}).get("ema_test_confirm"):
        return _ema_test_confirmed(df, i, params["ema_test_confirm"])
    a, b = df.iloc[i], df.iloc[i - 1]
    if a["ema9"] > a["ema21"] and b["ema9"] <= b["ema21"]:
        side = "long"
    elif a["ema9"] < a["ema21"] and b["ema9"] >= b["ema21"]:
        side = "short"
    else:
        return None
    long = side == "long"
    if not candle_colour_ok(a, long):
        return None  # the cross candle closed against the side (red for a buy / green for a sell)
    adx_min = float((params or {}).get("ema_test_adx_min") or 0)
    adx = float(a["adx"]) if "adx" in a else 0.0
    if adx_min and adx < adx_min:
        return None  # sideways filter: ignore the cross (the exit on the opposite cross still applies to open positions)
    sl_k = float((params or {}).get("ema_test_sl_atr") or SAFETY_SL_ATR)
    sl, tp = _atr_levels(a, long, None, sl_k, 2 * sl_k)  # SL = safety net only (executed); TP virtual (never executed)
    reasons = [f"EMA9 cruza {'al alza' if long else 'a la baja'} la EMA21 al cierre de una vela {'verde' if long else 'roja'}",
               (f"Filtro de lateral: ADX {adx:.1f} ≥ {adx_min:g} · " if adx_min else "Test experimental · ") + f"SL de seguridad {sl_k:g}×ATR · salida y giro en el siguiente cruce contrario"]
    return {**_signal(side, a, sl, tp, EMA_TEST, reasons, 3, int(a["ts"])), "exit_mode": "cross"}


STRATEGIES = {"trend_ema": trend_ema, "mean_reversion": mean_reversion, "breakout_turtle": breakout_turtle,
              "supertrend_momentum": supertrend_momentum, "ema_pullback": ema_pullback, "ema_cross": ema_cross, EMA_TEST: ema_test}
TEST_ONLY = {EMA_TEST}  # never part of «all»: only via its own toggle
EXIT_ON_CROSS = {"ema_cross", EMA_TEST}
CROSS_ONLY = {EMA_TEST}  # no SL/TP at all: the opposite cross is the only exit
EXIT_REASON = "CRUCE"
TOUCH_REASON = "TOQUE_EMA"  # retired exit (kept so old trades keep their label)
EXIT_EMA = "ema27"  # only used by this exit: a bit more room than the EMA21 of the entry cross
CLOSE_EMA_REASON = "CIERRE_EMA27"  # Bybit Labs, HotForex test + Pepperstone: the candle CLOSED on the wrong side of the EMA27 (a wick through it does not count)


def closed_beyond_exit_ema(side: str, r) -> bool:
    """The closing price is on the wrong side of the EMA27: below it for a long, above it for a short."""
    close, ema = float(r["close"]), float(r[EXIT_EMA])
    return close < ema if side == "long" else close > ema


def exit_signal(strategy: str, side: str, r) -> bool:
    """Strategy-specific exit at candle close: the fast EMA is back on the wrong side of the slow one (ema_test: EMA9/EMA21 · ema_cross: EMA10/EMA20). `r` = candle row."""
    if strategy not in EXIT_ON_CROSS:
        return False
    fast, slow = (float(r["ema9"]), float(r["ema21"])) if strategy == EMA_TEST else (float(r["ema10"]), float(r["ema20"]))
    return fast < slow if side == "long" else fast > slow



def active_strategies(strategy: str, disabled=()) -> list:
    if strategy != "all":
        return [strategy] if strategy in STRATEGIES else []
    return [k for k in STRATEGIES if k not in set(disabled or ()) and k not in TEST_ONLY]


def atr_params(settings) -> dict:
    """User-level «SL/TP dinámico por ATR»: one pair of multipliers for every normal strategy (the EMA test keeps its own exits)."""
    return {"atr_levels": (settings.atr_sl_mult, settings.atr_tp_mult)} if settings.atr_levels_enabled else {}


def apply_atr_levels(sig: dict, levels) -> dict:
    """SL = price ∓ sl_k × ATR, TP = price ± tp_k × ATR. With no usable ATR the strategy's own levels are kept."""
    atr = sig.get("atr") or 0
    if not levels or sig.get("exit_mode") == "cross" or sig.get("strategy") == "mean_reversion" or sig.get("trigger") == "impulse" or not atr > 0 or not sig["price"] > 0:  # mean reversion keeps its own target (the mean)
        return sig
    sl_k, tp_k = levels
    d = 1 if sig["side"] == "long" else -1
    return {**sig, "sl": sig["price"] - d * sl_k * atr, "tp": sig["price"] + d * tp_k * atr, "tp_mode": "atr", "atr_levels": [sl_k, tp_k],
            "reasons": [*sig["reasons"], f"SL/TP por ATR: SL {sl_k:g}×ATR · TP {tp_k:g}×ATR (ATR {atr:.6g})"]}


def evaluate(df, i, strategy: str, htf=None, params=None, mode: str = "strict", disabled=()) -> Optional[dict]:
    m = MODES.get(mode, MODES["strict"])
    for k in active_strategies(strategy, disabled):
        sig = STRATEGIES[k](df, i, htf, params, m)
        if sig:
            return apply_atr_levels(sig, (params or {}).get("atr_levels"))
    return None
