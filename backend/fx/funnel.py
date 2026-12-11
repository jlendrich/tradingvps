"""FX (HotForex / Pepperstone, forex + metals) AI funnel — isolated clone of the crypto funnel: tune here without touching Bybit.

AI funnel shared by the three bots. Every 60 s (inside operating hours, with free slots):
  stage 0 · metrics per pair (EMAs 20/50/200, RSI, MACD, ADX, ATR, volume, supply/demand zones) + deterministic filter, no AI
  stage 1 · cheap model picks 0–3 candidates from the whole table (one call)
  stage 2 · strong model analyses each candidate like a professional trader (+ learned rules) → BUY / SELL / PASS and a success confidence.
Confidence above the configured threshold → real entry; below → shadow trade (one per candle). A stage-1 candidate is sent again to stage 2 after the
5-minute cool-down passes (while the cheap model keeps picking it and slots remain). Position size always comes from the fixed-fractional risk sizing of each engine."""
import time
import json
import asyncio
from bson import ObjectId
import logging
from datetime import datetime, timezone, timedelta
import pandas as pd
from models import Signal, now_iso
from ai_advisor import _chat, _ask, _cfg, parse_json, label
from fx.ai_funnel import fast_cfg
from fx.symbols import SPECS
from fx import filters as fx_filters, risk as fx_risk
import ai_rules
import trade_guard

logger = logging.getLogger("funnel")
STRATEGY = "ai_funnel"
INFO = {STRATEGY: {"name": "Embudo IA", "rules": "Filtro técnico sin IA → modelo rápido elige hasta 3 candidatos → modelo potente decide BUY/SELL/PASS con un % de confianza. "
                                                 "Solo se ejecuta si la confianza supera «Confianza IA para abrir operación»; si no, se sigue como operación sombra.",
                   "basis": "Análisis discrecional de un trader profesional (tendencia, EMAs, momentum, volumen, oferta y demanda) con dimensionamiento por riesgo fijo."}}
TF_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}
TRIGGER_DELAY_SEC = 5   # the funnel fires 5 s after the close (UTC) of the candle of the bot's timeframe, once the exchange/broker has published it
MTF_BY_TF = {"1h": ("1d", "4h"), "4h": ("1d", "4h")}   # entry timeframe → (structure, confirmation); every lower timeframe uses 4H / 1H
MTF_DEFAULT = ("4h", "1h")
MIN_ADX, TREND_MIN_ADX, MIN_VOLUME, FX_MIN_VOLUME = 15, 18.0, 0.45, 0.25   # FX trend requires ADX >= 18 when range trading is disabled; 15 kept for range_trading_enabled=True
NEWS_BEFORE_MIN, NEWS_AFTER_MIN = 60, 15   # FX red-news entry blackout: 60 min before, 15 min after (saves Gemini tokens before CPI/NFP/FOMC)
MIN_LOT_STOP_ATR = 0.85   # conservative minimum technical stop used in Stage 0 to check 0.01-lot risk viability vs min_lot_max_risk
OVEREXT_RSI, OVEREXT_ATR = (32, 68), 2.0   # late entries: RSI beyond these and price further than 2 ATR from the EMA20 (rich engines)
SL_BUFFER_ATR = 0.15                        # safety margin added behind an AI stop (rich engines)
SWING_BARS, RANGE_BARS, RANGE_CROSSES = 20, 15, 5
# range-edge path: a sideways pair (ADX < 18 or RANGO / CHOPPY) still reaches the AI when the price sits on a tested edge of the range
RANGE_ZONE_ATR, RANGE_TOUCHES, RANGE_RSI, RANGE_ROOM_ATR = 0.55, 1, (45, 55), 1.3
RANGE_LOCK_ADX, RANGE_LOCK_SPREAD_ATR = 16, 1.2   # range_ema_lock only bites on an open trend: ADX >= 16 and EMA20/EMA200 more than 1.2 ATR apart
TURN_VOLUME, TURN_BARS, TURN_ADX = 2.0, 6, 20   # structural turn: break of the last swing + ADX >= 20 + an impulse candle this strong within the last 6 closed candles
TURN_SIDE = {"GIRO_ALCISTA_CONFIRMADO": "long", "GIRO_BAJISTA_CONFIRMADO": "short"}
from risk import COUNTER_RR, COUNTER_BE_R   # noqa: E402  counter-trend trade with a confirmed turn of the entry timeframe: exact 1.3:1, free path up to 100 % of the target
TREND_RR, RANGE_RR = 1.6, 1.0   # exact reward:risk of every trade: trend / breakout / counter-trend vs range (edge tag or RANGO / CHOPPY regime)
RR_FREE_4H, RR_FREE_ENTRY, RANGE_ROOM_GAP_ATR = 0.60, 0.20, 0.2   # trend: no structure-timeframe zone before 60 % of the way to the target, no entry-timeframe micro-zone before 20 % · range: target 0.2 ATR short of the opposite edge
PULLBACK_MID_ADX = 28     # orderly pullback: the confirmation timeframe may be neutral or pulling back, never trending against the side with ADX above this
PULLBACK_ZONE_ATR = 0.9   # orderly pullback: the price must be testing the EMA20 / EMA50 / EMA200 of the entry timeframe or the EMA50 of the confirmation timeframe within this distance
PULLBACK_EMA200_ATR = 0.3  # orderly pullback: the close may go past the entry EMA50, never more than this beyond the entry EMA200
ADAPTED_RR = 1.35         # trend trade whose 1.6:1 hits a nearby zone: retried at 1.35:1 before giving up
RANGE_SIDE = {"EXTREMO_OFERTA": "short", "EXTREMO_DEMANDA": "long"}
RANGE_MTF_ADX = 20             # range edge vetoed when the structure tf, or the confirmation tf with ADX >= this, trends against the rebound
TREND_RSI_MAX, TREND_RSI_MIN = 65.0, 36.0   # anti-chase: no long above / short below this RSI outside the range path
SL_COOLDOWN_BARS = 3           # same pair and side wait this many candles after a Stop Loss
SPREAD_ATR_MAX = 0.22         # FX stage 0: spread above 22 % of the ATR (Asian session crosses) is a mathematical loser
SPREAD_SL_MAX, SPREAD_SL_MAX_RANGE = 0.22, 0.15   # FX stage 2: spread vs final stop distance (trend / range)
RANGE_MIN_ACTIVITY = 0.30     # FX range edge needs at least this tick-volume activity
RANGE_WINDOW_BARS, RANGE_MAX_TRIES = 12, 2   # FX range edge: no new try after a range SL, max 2 range entries per pair+side in 12 candles
FX_D1_RSI_LOW, FX_D1_RSI_HIGH = 25.0, 75.0   # FX trend: no short at/below, no long at/above this daily RSI
LIVE_LATE_ATR = 0.35           # follow-up scan: max run from the live price the AI saw (the candle-close scan keeps funnel_late_atr vs the close)
# range-edge trades only (EXTREMO_OFERTA / EXTREMO_DEMANDA, 1:1): tighter AI stop 0.65–1.05 ATR + 0.15 ATR buffer (final 0.80–1.20 ATR), target 0.05 ATR short of the opposite edge, entry on the touch candle
RANGE_SL_ATR_BAND, RANGE_SL_BUFFER_ATR, RANGE_EDGE_GAP_ATR, RANGE_TOUCH_ATR = (0.65, 1.05), 0.15, 0.05, 0.15


FOLLOW_UPS = {"1h": (300, 5)}   # timeframe → default (seconds between follow-up scans, how many) after the close scan: 1h bots re-scan the forming candle at :05 … :25


def follow_ups(tf: str, settings=None) -> tuple:
    """(seconds between follow-up scans, how many) of a bot: its own settings (followup_minutes / followup_count) on the timeframes of FOLLOW_UPS, (0, 0) elsewhere."""
    if tf not in FOLLOW_UPS:
        return 0, 0
    every, count = FOLLOW_UPS[tf]
    every, count = int(getattr(settings, "followup_minutes", every // 60)) * 60, int(getattr(settings, "followup_count", count))
    return (every, count) if count > 0 and every > 0 else (0, 0)


def next_trigger(tf: str = "15m", now: float = None, follow: tuple = None) -> float:
    """Epoch of the next scan of `tf`: its candle close (UTC-aligned) + safety delay, plus the follow-up marks (`follow`, FOLLOW_UPS by default) inside the new candle."""
    now = time.time() if now is None else now
    step = TF_SECONDS[tf]
    every, count = FOLLOW_UPS.get(tf, (0, 0)) if follow is None else follow
    base = (now - TRIGGER_DELAY_SEC) // step * step + TRIGGER_DELAY_SEC   # last close scan
    return next(t for t in (*(base + k * every for k in range(1, count + 1)), base + step) if t > now)


def forming_minute(tf: str, now: float = None, follow: tuple = None) -> int | None:
    """Minute of the forming candle while a follow-up scan of `tf` is due (1h default: 5 … 25); None on the close scan and on every other timeframe."""
    if tf not in FOLLOW_UPS:
        return None
    every, count = FOLLOW_UPS[tf] if follow is None else follow
    sec = (time.time() if now is None else now) % TF_SECONDS[tf]
    return int(sec // 60) if count and every <= sec < every * count + 60 else None


def live_candle(df, i: int, tf: str, atr: float, price: float, minute: int, now: float = None) -> dict | None:
    """The forming candle of `tf` (row after the last closed one) with the live price: open, high / low so far and both wicks in ATR. Never a closed candle."""
    step, now = TF_SECONDS[tf], time.time() if now is None else now
    if i + 1 >= len(df) or int(df["ts"].iloc[i + 1]) // 1000 != int(now // step * step) or not atr > 0:
        return None
    r = df.iloc[i + 1]
    o, hi, lo = float(r["open"]), max(float(r["high"]), price), min(float(r["low"]), price)
    rsi = float(r["rsi"]) if "rsi" in r and r["rsi"] == r["rsi"] else None
    return {"label": f"vela {tf} en curso (minuto {minute}/{step // 60})", "minute": minute, "of": step // 60, "ts": int(r["ts"]), "open": o, "high": hi, "low": lo, "price": price,
            "upper_wick_atr": round((hi - max(o, price)) / atr, 2), "lower_wick_atr": round((min(o, price) - lo) / atr, 2), "body_atr": round((price - o) / atr, 2),
            "rsi": round(rsi, 1) if rsi is not None else None}


def _live_txt(lc: dict) -> str:
    return (f"{lc['label']}, NO cerrada: apertura {lc['open']:.6g} · máximo {lc['high']:.6g} · mínimo {lc['low']:.6g} · precio actual {lc['price']:.6g} · "
            f"cuerpo {lc['body_atr']:+} ATR · mecha superior {lc['upper_wick_atr']} ATR · mecha inferior {lc['lower_wick_atr']} ATR"
            + (f" · RSI en vivo {lc['rsi']}" if lc.get("rsi") is not None else ""))


async def schedule(engine, tf: str, settings=None) -> float:
    """Next scan of the engine; logged when the bot starts and whenever its timeframe or its follow-up settings change."""
    follow = every, count = follow_ups(tf, settings)
    ts = next_trigger(tf, follow=follow)
    if (getattr(engine, "scan_tf", None), getattr(engine, "scan_follow", follow)) != (tf, follow):
        engine.scan_tf = tf
        await engine.log("INFO", (f"Próximo escaneo de seguimiento de la vela {tf} en curso" if forming_minute(tf, ts, follow) is not None else f"Próximo escaneo al cierre de vela {tf}")
                         + f": {datetime.fromtimestamp(ts, timezone.utc):%H:%M:%S} UTC"
                         + (f" · cierre de vela + {count} seguimientos cada {every // 60} min (hasta el minuto {every * count // 60})" if count else ""))
    engine.scan_follow = follow
    return ts


def closed_index(df, tf: str, now: float = None) -> int:
    """Index of the last CLOSED candle: the last row once the clock proves it closed (new candle not published yet), else the one before the forming candle."""
    step, now = TF_SECONDS.get(tf), time.time() if now is None else now
    return len(df) - 1 if step and int(df["ts"].iloc[-1]) / 1000 + step <= now else len(df) - 2


def fresh_sec(tf: str, default: float, now: float = None) -> float:
    """Cache age allowed for a `tf` frame: never older than its last candle close, so a scan at close + 5 s refetches."""
    step, now = TF_SECONDS.get(tf), time.time() if now is None else now
    return max(0.0, min(default, now % step - 1)) if step else default


def mtf_of(tf: str) -> tuple:
    return MTF_BY_TF.get(tf, MTF_DEFAULT)


def _relabel(text: str, tfs) -> str:
    """Rewrites the 4H / 1H wording of a prompt for another (structure, confirmation) pair."""
    if not tfs or tuple(tfs) == MTF_DEFAULT:
        return text
    return text.replace("4H", "\0").replace("1H", tfs[1].upper()).replace("\0", tfs[0].upper())


def _tfs(m: dict):
    return tuple(m["mtf"]) if m.get("mtf") else None
MAX_CANDIDATES = 4
CONFIDENCE_LEVELS = (10, 20, 30, 40, 50, 60, 70, 80, 90)
FAST_TIMEOUT_SEC, DEEP_TIMEOUT_SEC = 25, 75
SL_ATR_BAND = (0.85, 4.0)   # an AI stop must sit between 0.85 and 4 ATR from the entry (before the safety buffer → final stop ≥ 1.10 ATR)
MIN_RR = 1.0
DEEP_COOLDOWN_SEC = 300    # guard against manual re-scans: a candidate goes back to the strong model on every 15-min trigger, never sooner than 5 min
REPEAT_MOVE_ATR = 0.15     # stage 1 is not repeated while no eligible pair moved this much (in ATR) since the last call on the same candle
MTF_TTL = {"1d": 900, "4h": 300, "1h": 120}   # seconds a higher-timeframe frame is reused (multi-timeframe engines only)
MTF_STALE_SEC = 3600   # a failed refetch may fall back to a cached frame this old
MTF_FAST = {"provider": "gemini", "model": "gemini-3.5-flash"}   # cheap model of the multi-timeframe stage 1
BIAS_SIDE = {"ALCISTA": "long", "BAJISTA": "short"}
MARKET = {"crypto": "criptomonedas (futuros perpetuos USDT)", "fx": "forex y metales (CFD)"}


def coerce_confidence(v) -> int:
    try:
        v = int(round(float(v) / 10) * 10)
    except (TypeError, ValueError):
        return 60
    return min(90, max(10, v))


# ---------- stage 0 ----------
def zones(df: pd.DataFrame, i: int, atr: float, price: float, k: int = 5, lookback: int = 150) -> dict:
    """Nearest virgin demand zone below and supply zone above the price: clusters of unbroken swing lows / highs (≥2 touches within 0.5 ATR weigh more)."""
    if not atr > 0:
        return {"demand": None, "supply": None}
    lo, hi, cl = df["low"].values, df["high"].values, df["close"].values
    start = max(k, i - lookback)
    lows = [float(lo[j]) for j in range(start, i - k + 1)
            if lo[j] <= lo[j - k:j + k + 1].min() and (j >= i or cl[j + 1:i + 1].min() >= lo[j] - 0.25 * atr)]
    highs = [float(hi[j]) for j in range(start, i - k + 1)
             if hi[j] >= hi[j - k:j + k + 1].max() and (j >= i or cl[j + 1:i + 1].max() <= hi[j] + 0.25 * atr)]

    def nearest(levels: list, below: bool):
        side = sorted((x for x in levels if (x < price if below else x > price)), key=lambda x: abs(price - x))
        if not side:
            return None
        base = side[0]
        touches = [x for x in side if abs(x - base) <= 0.5 * atr]
        return {"low": round(min(touches), 8), "high": round(max(touches), 8), "touches": len(touches), "dist_atr": round(abs(price - base) / atr, 2)}
    return {"demand": nearest(lows, True), "supply": nearest(highs, False)}


def _rich(df: pd.DataFrame, i: int, atr: float, price: float, activity: pd.Series = None) -> dict:
    """Extra context for the learned rules: fast EMAs, ADX slope, last swings and range regime."""
    close, adx, hi, lo = df["close"], df["adx"].values, df["high"].values, df["low"].values
    e9, e21 = float(close.ewm(span=9, adjust=False).mean().iloc[i]), float(close.ewm(span=21, adjust=False).mean().iloc[i])
    prev = (float(adx[i - 1]), float(adx[i - 2]))
    slope = "SUBIENDO" if adx[i] > max(prev) + 0.3 else "BAJANDO" if adx[i] < min(prev) - 0.3 else "PLANA"
    start = max(2, i - SWING_BARS + 1)
    highs = [j for j in range(start, i - 1) if hi[j] >= hi[j - 2:j + 3].max()]
    lows = [j for j in range(start, i - 1) if lo[j] <= lo[j - 2:j + 3].min()]
    sh = float(hi[highs[-1]]) if highs else float(hi[start:i + 1].max())
    sl = float(lo[lows[-1]]) if lows else float(lo[start:i + 1].min())
    above = (close.iloc[i - RANGE_BARS + 1:i + 1] > df["ema20"].iloc[i - RANGE_BARS + 1:i + 1]).values
    crosses = int((above[1:] != above[:-1]).sum())
    turn = None
    if activity is not None and adx[i] >= TURN_ADX:   # early structural turn of the entry timeframe, whatever 4H / 1H still say
        last = df.iloc[i - TURN_BARS + 1:i + 1]
        strong = activity.iloc[i - TURN_BARS + 1:i + 1].values >= TURN_VOLUME
        if e9 > e21 and price > sh and (strong & (last["close"] > last["open"]).values).any():
            turn = "GIRO_ALCISTA_CONFIRMADO"
        elif e9 < e21 and price < sl and (strong & (last["close"] < last["open"]).values).any():
            turn = "GIRO_BAJISTA_CONFIRMADO"
    return {"rich": True, "ema9": round(e9, 8), "ema21": round(e21, 8), "fast_cross": "ALCISTA" if e9 > e21 else "BAJISTA", "adx_slope": slope,
            "swing_high": round(sh, 8), "swing_high_atr": round((sh - price) / atr, 2) if atr else 0,
            "swing_low": round(sl, 8), "swing_low_atr": round((price - sl) / atr, 2) if atr else 0,
            "ema20_crosses": crosses, "regime": "RANGO / CHOPPY" if crosses >= RANGE_CROSSES else None, "turn": turn}


def metrics(df: pd.DataFrame, i: int, has_volume: bool, price: float, rich: bool = False) -> dict:
    """Everything the models see about a pair; `i` = last closed candle. Without real/tick volume the candle range replaces it."""
    row = df.iloc[i]
    atr = float(row["atr"])
    rng = (df["high"] - df["low"])
    act = df["vol_ratio"] if has_volume else rng / rng.rolling(20).mean().shift(1).clip(lower=1e-12)
    activity = float(act.iloc[i])
    e20, e50, e200 = float(row["ema20"]), float(row["ema50"]), float(row["ema200"])
    trend = "ALCISTA" if e20 > e50 > e200 else "BAJISTA" if e20 < e50 < e200 else "MIXTA"
    z = zones(df, i, atr, price)
    return {"price": price, "close": float(row["close"]), "ema20": round(e20, 8), "ema50": round(e50, 8), "ema200": round(e200, 8), "trend": trend,
            "rsi": round(float(row["rsi"]), 1), "macd_hist": round(float(row["macd_hist"]), 8), "macd_rising": bool(row["macd_hist"] > df["macd_hist"].iloc[i - 1]),
            "adx": round(float(row["adx"]), 1), "atr": round(atr, 8), "atr_pct": round(atr / price * 100, 3) if price else 0,
            "activity": round(activity, 2), "activity_kind": "volumen" if has_volume else "rango",
            "dist_ema20_atr": round((price - e20) / atr, 2) if atr else 0, "demand": z["demand"], "supply": z["supply"], "candle_ts": int(row["ts"]),
            **(_rich(df, i, atr, price, act) if rich else {})}


def range_ema_lock(m: dict, edge: str) -> str | None:
    """A clean trend is not a range: no long from demand with the close below EMA20 and EMA200, no short from supply with the close above both.
    Only while a real trend is open (ADX >= 16 and EMA20/EMA200 more than 1.2 ATR apart): in a compressed range the EMAs run through the middle."""
    close, e20, e200 = m.get("close"), m.get("ema20"), m.get("ema200")
    if close is None or e20 is None or e200 is None:
        return None
    if m.get("adx", 0) < RANGE_LOCK_ADX or abs(e20 - e200) <= RANGE_LOCK_SPREAD_ATR * m.get("atr", 0):
        return None
    if edge == "EXTREMO_DEMANDA" and close < e20 and close < e200:
        return f"{edge} bloqueado: el cierre ({close:.6g}) está por debajo de EMA20 y EMA200 (tendencia bajista limpia, no rango)"
    if edge == "EXTREMO_OFERTA" and close > e20 and close > e200:
        return f"{edge} bloqueado: el cierre ({close:.6g}) está por encima de EMA20 y EMA200 (tendencia alcista limpia, no rango)"
    return None


def range_mtf_veto(m: dict) -> str | None:
    """No range rebound against the higher timeframes: demand vetoed if the structure tf is BAJISTA or the confirmation tf is BAJISTA with ADX >= 20 (mirror for supply)."""
    edge, tfs = m.get("range_edge"), _tfs(m)
    if not edge or not tfs:
        return None
    against = FAST_CROSS_SIDE["short" if RANGE_SIDE[edge] == "long" else "long"]
    top, mid = m["mtf"].get(tfs[0]) or {}, m["mtf"].get(tfs[1]) or {}
    if top.get("trend") == against or (mid.get("trend") == against and (mid.get("adx") or 0) >= RANGE_MTF_ADX):
        return f"{edge} anulado: {tfs[0].upper()} {top.get('trend')} / {tfs[1].upper()} {mid.get('trend')} (ADX {mid.get('adx')}) en contra del rebote"
    return None


def trend_entry_block(m: dict, c: dict, ext) -> str | None:
    """Post stage-1 locks for every non-range candidate: anti-chase RSI and (MTF engines, no confirmed turn / rebound) at least one higher tf in favour."""
    if c.get("range_edge"):
        return None
    if c["side"] == "long" and m["rsi"] > TREND_RSI_MAX:
        return f"compra tardía con RSI > {TREND_RSI_MAX:g} (RSI {m['rsi']})"
    if c["side"] == "short" and m["rsi"] < TREND_RSI_MIN:
        return f"venta tardía con RSI < {TREND_RSI_MIN:g} (RSI {m['rsi']})"
    tfs, want = _tfs(m), FAST_CROSS_SIDE[c["side"]]
    if not tfs or ext or (m.get("turn") and TURN_SIDE[m["turn"]] == c["side"]):
        return None
    if want not in ((m["mtf"].get(tfs[0]) or {}).get("trend"), (m["mtf"].get(tfs[1]) or {}).get("trend")):
        return f"sin tendencia a favor en {tfs[0].upper()} ni {tfs[1].upper()} ({m['mtf'][tfs[0]]['trend']} / {m['mtf'][tfs[1]]['trend']}) y sin giro confirmado"
    return None


def fx_daily_block(m: dict, c: dict) -> str | None:
    """FX trend (no range edge, no same-side confirmed turn): no short with daily RSI <= 25, no long with daily RSI >= 75."""
    if c.get("range_edge") or (m.get("turn") and TURN_SIDE[m["turn"]] == c["side"]):
        return None
    rsi = ((m.get("mtf") or {}).get("1d") or {}).get("rsi")
    if rsi is not None and ((c["side"] == "short" and rsi <= FX_D1_RSI_LOW) or (c["side"] == "long" and rsi >= FX_D1_RSI_HIGH)):
        return "tendencia diaria sobreextendida en FX (RSI 1D extremo)"
    return None


async def range_wear_block(engine, symbol: str, side: str, tf: str, now: float = None) -> str | None:
    """FX range edge wear: a range SL in the last 12 candles means the level broke; 2 range entries already taken there means it is exhausted."""
    trades = getattr(getattr(engine, "db", None), "trades", None)
    if trades is None:
        return None
    since = datetime.fromtimestamp((time.time() if now is None else now) - RANGE_WINDOW_BARS * TF_SECONDS.get(tf, 3600), timezone.utc).isoformat()
    rows = await trades.find({"symbol": symbol, "side": side, "rr_target": RANGE_RR, "closed_at": {"$gte": since}}, {"reason": 1}).to_list(50)
    if any(r.get("reason") == "SL" for r in rows):
        return f"rango roto recientemente (SL en las últimas {RANGE_WINDOW_BARS} velas)"
    if len(rows) >= RANGE_MAX_TRIES:
        return f"zona de rango agotada (máx. {RANGE_MAX_TRIES} entradas en {RANGE_WINDOW_BARS} velas)"
    return None


async def sl_cooldown(engine, symbol: str, side: str, tf: str, now: float = None) -> str | None:
    """Same pair and side wait SL_COOLDOWN_BARS candles after the last Stop Loss of that pair."""
    trades = getattr(getattr(engine, "db", None), "trades", None)
    if trades is None:   # lightweight engines (tests, research) without a trade history
        return None
    last = await trades.find_one({"symbol": symbol, "reason": "SL"}, {"side": 1, "closed_at": 1}, sort=[("closed_at", -1)])
    if not last or last.get("side") != side or not last.get("closed_at"):
        return None
    try:
        age = (time.time() if now is None else now) - datetime.fromisoformat(str(last["closed_at"]).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    return "enfriamiento tras Stop Loss reciente (espera 3 velas)" if age < SL_COOLDOWN_BARS * TF_SECONDS.get(tf, 3600) else None


def range_edge(m: dict) -> str | None:
    """'EXTREMO_OFERTA' / 'EXTREMO_DEMANDA' when a sideways pair sits on a tested edge of its range with room to the other side and is not trending (range_ema_lock)."""
    edge = _raw_edge(m)
    return None if edge and range_ema_lock(m, edge) else edge


def _raw_edge(m: dict) -> str | None:
    if not (m["adx"] < MIN_ADX or m.get("regime")):
        return None
    sup, dem = m.get("supply"), m.get("demand")
    if not sup or not dem:
        return None

    def edge(zone, other, rsi_ok):
        return zone["dist_atr"] <= RANGE_ZONE_ATR and zone.get("touches", 0) >= RANGE_TOUCHES and rsi_ok and other["dist_atr"] >= RANGE_ROOM_ATR
    rsi = m.get("rsi", 50)
    if edge(sup, dem, rsi >= RANGE_RSI[1]):
        return "EXTREMO_OFERTA"
    if edge(dem, sup, rsi <= RANGE_RSI[0]):
        return "EXTREMO_DEMANDA"
    return None


def stage0(m: dict, range_enabled: bool = None) -> str | None:
    """Deterministic filter: a flat or quiet pair is not worth an AI call, unless it sits on a tested edge of its range. Returns the discard reason."""
    if not m["atr"] > 0:
        return "sin ATR válido"
    if m.get("spread", 0) / m["atr"] > SPREAD_ATR_MAX:
        return f"spread alto frente al ATR ({m['spread'] / m['atr'] * 100:.0f}% > {SPREAD_ATR_MAX * 100:.0f}%)"
    if range_enabled is None:
        r_on = bool(m["range_trading_enabled"]) if "range_trading_enabled" in m else bool(m.get("range_edge"))
    else:
        r_on = bool(range_enabled)
    if r_on and m.get("range_edge"):
        if m.get("activity_kind") == "volumen" and m.get("activity", 1) < RANGE_MIN_ACTIVITY:
            return f"borde de rango sin actividad (volumen {m['activity']}× < {RANGE_MIN_ACTIVITY}×)"
        return None
    min_adx = MIN_ADX if r_on else TREND_MIN_ADX
    why, edge = trend_gate(m, min_adx), (_raw_edge(m) if r_on else None)
    lock = edge and range_ema_lock(m, edge)
    return f"{why} · {lock}" if why and lock else why


def min_lot_stage0_block(symbol: str, atr: float, settings, acc: dict, tickers: dict = None, price: float = None) -> str | None:
    """Stage-0 lot-size viability: if 0.01 lots with a conservative 0.85×ATR stop already exceeds min_lot_max_risk (% of capital), discard before AI."""
    cap = float(getattr(settings, "min_lot_max_risk", 0) or 0)
    if cap <= 0 or not atr > 0 or symbol not in SPECS:
        return None
    acc = acc or {}
    capital = float(acc.get("balance") or acc.get("equity") or 0)
    if capital <= 0:
        return None
    tks = dict(tickers or {})
    if price and symbol not in tks:
        tks[symbol] = {"price": price}
    risk_usd = (MIN_LOT_STOP_ATR * atr) * fx_risk.usd_per_unit(symbol, fx_risk.MIN_LOT, tks)
    risk_pct = risk_usd / capital * 100.0
    if risk_pct > cap:
        return f"lote mínimo {fx_risk.MIN_LOT:g} excede riesgo máximo para ATR actual ({risk_pct:.2f}% > {cap:g}% con SL mín. {MIN_LOT_STOP_ATR:g}×ATR)"
    return None


def seasonality_stage0_block(symbol: str, m: dict, settings, now: datetime = None) -> str | None:
    """Stage-0 seasonality pre-filter: when seasonality_bias is active and `symbol` is in seasonality_block_pairs, discard before Stage 1
    if the intraday seasonal bias opposes the only direction supported by the pair's trend/MTF structure (and no confirmed turn supports the allowed side)."""
    if not getattr(settings, "seasonality_bias", False):
        return None
    blocked = getattr(settings, "seasonality_block_pairs", None) or ()
    if symbol not in blocked or symbol not in SPECS:
        return None
    s_bias = fx_filters.seasonality_bias(symbol, now)
    if s_bias == "both":
        return None
    if m.get("turn") and TURN_SIDE.get(m["turn"]) == s_bias:
        return None
    want = FAST_CROSS_SIDE[s_bias]
    opp = "short" if s_bias == "long" else "long"
    tfs = _tfs(m)
    if tfs:
        trends = ((m["mtf"].get(tfs[0]) or {}).get("trend"), (m["mtf"].get(tfs[1]) or {}).get("trend"))
        if want in trends:
            return None
        return fx_filters.seasonality_block(symbol, opp, settings, now)
    if m.get("trend") in (want, "MIXTA", None):
        return None
    return fx_filters.seasonality_block(symbol, opp, settings, now)


def swing_block(m: dict, side: str, price: float, tp: float) -> str | None:
    """Range 1:1: the target may not sit beyond the last opposite swing of the entry timeframe (it would have to break it to pay)."""
    swing = m.get("swing_high" if side == "long" else "swing_low")
    d = 1 if side == "long" else -1
    if swing is None or (swing - price) * d <= 0 or (tp - swing) * d <= 0:
        return None
    atr = m["atr"]
    return (f"el TP 1:1 queda más allá del último swing {'high' if side == 'long' else 'low'} de {m.get('tf') or 'entrada'} ({swing:.6g}, a {(swing - price) * d / atr:.2f} ATR): "
            f"el objetivo necesita {(tp - price) * d / atr:.2f} ATR y exigiría romperlo")


def trend_gate(m: dict, min_adx: float = None) -> str | None:
    """ADX / volume reason that keeps a pair out of the trend path."""
    floor = MIN_ADX if min_adx is None else min_adx
    if m["adx"] < floor:
        return f"sin tendencia (ADX {m['adx']} < {floor:g})"
    vmin = FX_MIN_VOLUME if m.get("market_kind") == "fx" else MIN_VOLUME
    if m["activity_kind"] == "volumen" and m["activity"] < vmin:   # forex on Yahoo data has no reliable volume: ADX only
        return f"volumen débil ({m['activity']}× < {vmin}×)"
    return None


def overextended(m: dict) -> str | None:
    """'suelo' / 'techo' when the price is stretched (RSI + distance to the EMA20). Rich engines only."""
    if not m.get("rich"):
        return None
    if m["rsi"] < OVEREXT_RSI[0] and m["dist_ema20_atr"] < -OVEREXT_ATR:
        return "suelo"
    if m["rsi"] > OVEREXT_RSI[1] and m["dist_ema20_atr"] > OVEREXT_ATR:
        return "techo"
    return None


FAST_CROSS_SIDE = {"long": "ALCISTA", "short": "BAJISTA"}   # EMA9/21 cross each side needs (rich engines), unless it is a rebound
OVEREXT_KEEP = {"suelo": ("ALCISTA", "long"), "techo": ("BAJISTA", "short")}   # 4H trend that keeps the pair alive for a rebound, and the only side allowed


def pullback_block(m: dict, side: str) -> str | None:
    """Why a candidate against the EMA9/21 cross is NOT an orderly pullback in favour of the structure timeframe (None = it may reach the strong model)."""
    d, want, mtf = (1 if side == "long" else -1), FAST_CROSS_SIDE[side], m.get("mtf") or {}
    tfs = tuple(mtf) if len(mtf) == 2 else MTF_DEFAULT
    if (mtf.get(tfs[0]) or {}).get("trend") not in (want, "MIXTA"):
        return f"{tfs[0].upper()} no apoya el lado"
    mid = mtf.get(tfs[1]) or {}
    if mid.get("trend") == FAST_CROSS_SIDE["short" if side == "long" else "long"] and (mid.get("adx") or 0) > PULLBACK_MID_ADX:
        return f"{tfs[1].upper()} en tendencia opuesta fuerte (ADX {mid['adx']} > {PULLBACK_MID_ADX})"
    if m.get("turn") and TURN_SIDE[m["turn"]] != side:
        return f"giro de estructura en contra ({m['turn']})"
    if m.get("ema200") is not None and (m["close"] - m["ema200"]) * d < -PULLBACK_EMA200_ATR * m["atr"]:   # a pullback to 4H zones may cross the entry EMA50; past the EMA200 it is a reversal
        return f"el cierre perforó la EMA200 más de {PULLBACK_EMA200_ATR} ATR ({m['close']:.6g} vs {m['ema200']:.6g})"
    tests = [x for x in (m["ema20"], m["ema50"], m.get("ema200"), mid.get("ema50")) if x is not None]
    if min(abs(m["price"] - x) for x in tests) > PULLBACK_ZONE_ATR * m["atr"]:
        return f"el precio no está testeando la EMA20/EMA50/EMA200 ni la EMA50 de {tfs[1].upper()} (a más de {PULLBACK_ZONE_ATR} ATR)"
    if (m["price"] - (m["swing_low"] if side == "long" else m["swing_high"])) * d < 0:
        return f"el precio rompió el último swing {'low' if side == 'long' else 'high'} de {SWING_BARS} velas"
    return None


def overext_discard(m: dict, trend_4h: str = None) -> str | None:
    """Stage-0 reason: a stretched pair is dropped without AI unless the 4H trend backs the rebound."""
    ext = overextended(m)
    if ext and trend_4h != OVEREXT_KEEP[ext][0]:
        return f"sobreextendido en {ext} (RSI/ATR) · RSI {m['rsi']}, precio a {m['dist_ema20_atr']:+} ATR de EMA20, {(_tfs(m) or MTF_DEFAULT)[0].upper()} {trend_4h or 's/d'}"
    return None


def _in_band(risk: float, atr: float, band: tuple = None) -> bool:
    """AI stop distance inside `band` (SL_ATR_BAND by default; inclusive, tolerant to float rounding at the edges)."""
    lo, hi = band or SL_ATR_BAND
    return lo * atr - 1e-6 * atr <= risk <= hi * atr + 1e-6 * atr


def levels(side: str, price: float, atr: float, settings, ai_sl=None, ai_tp=None, digits: int = None, buffer_atr: float = 0.0) -> tuple:
    """(sl, tp, source). Fixed toggle ON → sl_mult×ATR / tp_mult×ATR. OFF → the AI's levels when sane, otherwise the same ATR multiples.
    `buffer_atr` moves an accepted AI stop that many ATR further away (the position size is computed afterwards from the final stop)."""
    d = 1 if side == "long" else -1
    sl, tp, source = price - d * settings.atr_sl_mult * atr, price + d * settings.atr_tp_mult * atr, "atr"
    if not settings.atr_levels_enabled and ai_sl and ai_tp:
        risk, reward = (price - ai_sl) * d, (ai_tp - price) * d
        if _in_band(risk, atr) and reward >= MIN_RR * (risk + buffer_atr * atr):
            sl, tp, source = float(ai_sl) - d * buffer_atr * atr, float(ai_tp), "ia"
    if digits is not None:
        sl, tp = round(sl, digits), round(tp, digits)
    return sl, tp, source


def stop_level(side: str, price: float, atr: float, settings, ai_sl=None, digits: int = None, buffer_atr: float = 0.0, band: tuple = None) -> tuple:
    """(sl, source). Fixed toggle ON → sl_mult×ATR. OFF → the AI's stop when sane (inside `band`, 0.85–4 ATR by default) pushed `buffer_atr` further away, otherwise the ATR stop."""
    d = 1 if side == "long" else -1
    sl, source = price - d * settings.atr_sl_mult * atr, "atr"
    if not settings.atr_levels_enabled and ai_sl and _in_band((price - ai_sl) * d, atr, band):
        sl, source = float(ai_sl) - d * buffer_atr * atr, "ia"
    return (sl if digits is None else round(sl, digits)), source


def rr_block(m: dict, side: str, price: float, dist: float, rr: float, ranging: bool, gap_atr: float = RANGE_ROOM_GAP_ATR) -> str | None:
    """Why the exact-R:R target is not reachable: an opposing zone in the way (trend) or not enough room inside the range."""
    d, atr, reward = (1 if side == "long" else -1), m["atr"], rr * dist
    name = "oferta" if side == "long" else "demanda"

    def zone(src):
        z = (src or {}).get("supply" if side == "long" else "demand")
        if not z:
            return None
        near, far = (z["low"], z["high"]) if side == "long" else (z["high"], z["low"])
        return None if (price - far) * d > 0 else max(0.0, (near - price) * d)   # already beyond the zone: no obstacle
    if ranging:
        free = zone(m)
        if free is not None and free - gap_atr * atr < reward - 1e-9 * atr:
            return (f"falta de recorrido para 1:1 en rango: la {name} opuesta está a {free / atr:.2f} ATR y el objetivo necesita {reward / atr:.2f} ATR "
                    f"más {gap_atr:g} ATR de margen")
        return None
    for tf, src, pct in ((m.get("tf") or "entrada", m, RR_FREE_ENTRY), ((_tfs(m) or MTF_DEFAULT)[0], (m.get("mtf") or {}).get((_tfs(m) or MTF_DEFAULT)[0]), RR_FREE_4H)):
        free = zone(src)
        if free is not None and free < pct * reward:
            return (f"falta de recorrido para {rr:g}:1: {name} de {tf} a {free / atr:.2f} ATR, antes del {pct:.0%} del recorrido al objetivo "
                    f"({reward / atr:.2f} ATR)")
    return None


def counter_turn(m: dict, side: str) -> bool:
    """Counter-trend trade (against the structure timeframe) backed by a confirmed structural turn of the entry timeframe on its side."""
    return m.get("bias") not in (None, side) and TURN_SIDE.get(m.get("turn")) == side


def counter_block(m: dict, side: str, price: float, tp: float) -> str | None:
    """Counter-trend 1.3:1: the whole target must sit before every major barrier ahead: EMA50 of both higher timeframes, EMA200 of the confirmation and entry timeframes
    and the structure-timeframe supply / demand zone."""
    d, atr = (1 if side == "long" else -1), m["atr"]
    hi, mid = _tfs(m) or MTF_DEFAULT
    mtf = m.get("mtf") or {}
    z = (mtf.get(hi) or {}).get("supply" if side == "long" else "demand")
    barriers = [(f"EMA50 de {hi.upper()}", (mtf.get(hi) or {}).get("ema50")), (f"EMA50 de {mid.upper()}", (mtf.get(mid) or {}).get("ema50")),
                (f"EMA200 de {mid.upper()}", (mtf.get(mid) or {}).get("ema200")), (f"EMA200 de {(m.get('tf') or 'entrada').upper()}", m.get("ema200")),
                (f"{'oferta' if side == 'long' else 'demanda'} de {hi.upper()}", z and (z["low"] if side == "long" else z["high"]))]
    ahead = sorted(((lv - price) * d, name, lv) for name, lv in barriers if lv is not None and (lv - price) * d > 0 and (tp - lv) * d >= 0)
    if z and (price - (z["high"] if side == "long" else z["low"])) * d <= 0 <= (price - (z["low"] if side == "long" else z["high"])) * d:
        ahead.insert(0, (0.0, f"{'oferta' if side == 'long' else 'demanda'} de {hi.upper()}", price))   # already inside the structure zone
    if not ahead:
        return None
    dist, name, lv = ahead[0]
    return (f"falta de recorrido para {COUNTER_RR:g}:1 de contratendencia: {name} ({lv:.6g}) a {dist / atr:.2f} ATR, antes del objetivo "
            f"({(tp - price) * d / atr:.2f} ATR) · se exige recorrido libre hasta el 100%")


# ---------- stage 1 ----------
FAST_SYSTEM = (
    "Eres el primer filtro de un bot de trading de {market}. Recibes una tabla con el estado técnico de varios pares en la temporalidad {tf} "
    "(tendencia por EMAs 20/50/200, RSI, histograma MACD, ADX, ATR, actividad = volumen o rango frente a su media, y las zonas de demanda/oferta más cercanas "
    "con su distancia en ATR). Elige como máximo {n} pares en los que AHORA MISMO pueda haber una entrada de calidad (tendencia clara con retroceso a EMA o zona, "
    "ruptura con actividad, rechazo en oferta/demanda). Lo normal es que no haya ninguno: no fuerces candidatos. Otro modelo hará después el análisis completo. "
    'Responde EXCLUSIVAMENTE con JSON válido: {{"candidates":[{{"symbol":"PAR","side":"long"|"short","reason":"máx. 15 palabras en español"}}]}}'
)


RANGE_FAST_SYSTEM = (
    " OPERACIONES DE RANGO: un par marcado con `oportunidad_rango` está en un mercado lateral, pegado a un borde ya testeado del rango y con recorrido hacia el otro lado. "
    "Para ese par propón únicamente SHORT si es EXTREMO_OFERTA o LONG si es EXTREMO_DEMANDA, y solo si ves rechazo en el borde; no exijas tendencia, ADX alto ni alineación de EMAs."
)

LIVE_FAST_SYSTEM = (
    " VELA EN CURSO: este es un escaneo de seguimiento dentro de la vela. Los indicadores de la tabla son de velas CERRADAS; la línea «vela … en curso (minuto X/N)» es la vela "
    "que se está formando y NO está cerrada: úsala para ver si el precio está dejando un rechazo en vivo (mecha, doble techo/suelo) en una zona de oferta/demanda."
)

TURN_FAST_SYSTEM = (
    " GIRO ESTRUCTURAL: si un par tiene giro_estructura_{tf}: GIRO_ALCISTA_CONFIRMADO (aunque 4H y 1H sigan marcando BAJISTA), deja de proponer SHORT y evalúalo como "
    "candidato LONG (contratendencia temprana) si el precio está haciendo un retroceso ordenado hacia la EMA 9/EMA 21 o consolidando en el tercio superior tras la ruptura. "
    "Aplica la misma lógica inversa para GIRO_BAJISTA_CONFIRMADO."
)

MTF_SYSTEM = (
    " ANÁLISIS MULTITEMPORAL: cada par trae además su estructura en 4H y en 1H. Evalúa primero 4H (estructura y dirección de fondo), después 1H "
    "(confirmación: tendencia, momentum y si el precio está en una zona útil) y usa la tabla de {tf} solo como gatillo de entrada. "
    "Prefiere pares donde 4H y 1H apoyen la misma dirección o donde 1H esté retrocediendo hacia una zona a favor de 4H. "
    "También puedes proponer el lado contrario a 4H como rebote técnico de contratendencia, pero solo si {tf} muestra un giro claro: RSI en sobreventa/sobrecompra extrema, "
    "rechazo o absorción en una demanda/oferta relevante, o cruce de las EMAs 20/50. "
    "CONTINUACIÓN INTRADÍA: si 1H y {tf} están alineadas con fuerza en la misma dirección (ADX >= 18 y cruce EMA9/EMA21 a favor), SÍ puedes proponer la entrada "
    "a favor de ese impulso (1H + {tf}) aunque 4H esté en contra o MIXTA: trátala como continuación intradía / contratendencia estructural, no la descartes por 4H."
)


def _mtf_txt(m: dict) -> str:
    out = []
    for tf, h in (m.get("mtf") or {}).items():
        z = f" · demanda {_zone_txt(h['demand'])} · oferta {_zone_txt(h['supply'])}" if "demand" in h else ""
        out.append(f"{tf.upper()}: tendencia {h['trend']} · RSI {h['rsi']} · ADX {h['adx']} · precio a {h['dist_ema50_atr']:+} ATR de su EMA50{z}")
    return " || ".join(out) + (f" || lado a favor de {next(iter(m['mtf'])).upper()}: {m['bias'].upper() + ' (el contrario solo como rebote de contratendencia)' if m.get('bias') else 'LONG o SHORT'}" if out else "")


def _zone_txt(z) -> str:
    return f"{z['low']:.6g}-{z['high']:.6g} ({z['touches']} toques, a {z['dist_atr']} ATR)" if z else "ninguna"


def _row_txt(symbol: str, m: dict) -> str:
    return (f"{symbol}: precio {m['price']:.6g} | tendencia {m['trend']} (EMA20 {m['ema20']:.6g}, EMA50 {m['ema50']:.6g}, EMA200 {m['ema200']:.6g}; precio a {m['dist_ema20_atr']:+} ATR de EMA20) | "
            f"RSI {m['rsi']} | MACD hist {m['macd_hist']:.4g} {'subiendo' if m['macd_rising'] else 'bajando'} | ADX {m['adx']} | ATR {m['atr_pct']}% | "
            f"{m['activity_kind']} {m['activity']}× | demanda {_zone_txt(m['demand'])} | oferta {_zone_txt(m['supply'])}"
            + (f"\n   EMA9 {m['ema9']:.6g}, EMA21 {m['ema21']:.6g} · cruce_emas_rapidas: {m['fast_cross']} ({'EMA9 > EMA21' if m['fast_cross'] == 'ALCISTA' else 'EMA9 < EMA21'}) | "
               f"pendiente_adx: {m['adx_slope']} | último swing high ({SWING_BARS} velas) {m['swing_high']:.6g} (a {m['swing_high_atr']:+} ATR) · "
               f"último swing low {m['swing_low']:.6g} (a {m['swing_low_atr']:+} ATR)"
               + f" | giro_estructura_{m.get('tf', 'tf')}: {m.get('turn') or 'NINGUNO'}"
               + (f" | regimen_{m.get('tf', 'tf')}: {m['regime']} ({m['ema20_crosses']} cruces de EMA20 en {RANGE_BARS} velas): exige extremos claros de oferta/demanda" if m["regime"] else "")
               if m.get("rich") else "")
            + (f"\n   {_live_txt(m['live'])}" if m.get("live") else "")
            + (f"\n   oportunidad_rango: {m['range_edge']} (mercado lateral: solo {RANGE_SIDE[m['range_edge']].upper()} desde este borde, objetivo antes de la zona opuesta)" if m.get("range_edge") else "")
            + (f"\n   {_mtf_txt(m)}" if m.get("mtf") else ""))


async def stage1(kind: str, tf: str, rows: dict, limit: int, usage_kind: str) -> dict:
    mtf = any(m.get("mtf") for m in rows.values())
    system = _relabel(FAST_SYSTEM.format(market=MARKET[kind], tf=tf, n=limit) + (MTF_SYSTEM.format(tf=tf) if mtf else "")
                      + (RANGE_FAST_SYSTEM if any(m.get("range_edge") for m in rows.values()) else "")
                      + (LIVE_FAST_SYSTEM if any(m.get("live") for m in rows.values()) else "")
                      + (TURN_FAST_SYSTEM.format(tf=tf) if any(m.get("turn") for m in rows.values()) else ""), next((_tfs(m) for m in rows.values() if m.get("mtf")), None))
    prompt = "\n".join(_row_txt(s, m) for s, m in rows.items()) + f"\n\n¿Qué pares (máx. {limit}) merecen el análisis completo?"
    t0 = time.monotonic()

    async def ask(cfg):
        chat = _chat(system, f"{usage_kind}-fast", cfg)
        chat._probe = False
        return parse_json(await _ask(chat, prompt, timeout=FAST_TIMEOUT_SEC), "embudo etapa 1")
    cfg = {**_cfg, **MTF_FAST} if mtf else fast_cfg()
    try:
        data = await ask(cfg)
    except Exception as e:
        if not mtf:
            raise
        logger.warning(f"[STAGE 1] {cfg['model']} falló ({str(e)[:120]}) → modelo rápido de respaldo")
        cfg = fast_cfg()
        data = await ask(cfg)
    out = []
    for c in data.get("candidates") or []:
        sym, side = str((c or {}).get("symbol", "")).upper(), str((c or {}).get("side", "")).lower()
        if sym in rows and side in ("long", "short") and sym not in [x["symbol"] for x in out]:
            out.append({"symbol": sym, "side": side, "reason": str(c.get("reason") or "")[:160]})
    res = {"candidates": out[:limit], "model": label(cfg["model"]), "ms": int((time.monotonic() - t0) * 1000)}
    logger.info(f"[STAGE 1] {kind} {tf} · {cfg['model']} · {res['ms']} ms · {len(rows)} pares → {[c['symbol'] for c in res['candidates']]}")
    return res


# ---------- stage 2 ----------
DEEP_SYSTEM = (
    "Eres un trader profesional de {market} con 20 años de experiencia operando intradía. Analizas UN par en la temporalidad {tf} y decides si abrir una "
    "operación AHORA. Valora como lo harías con tu propio dinero: estructura y tendencia (EMAs 20/50/200 y temporalidad superior), momentum (RSI, MACD, ADX), "
    "volumen/actividad, zonas de oferta y demanda, dónde quedaría el stop y cuánto recorrido libre hay hasta el objetivo, y si la entrada llega tarde. "
    "Actúa como un trader intradía profesional y decisivo. Si la estructura en la temporalidad operativa ({tf}) muestra alineación técnica clara, el stop loss queda "
    "técnicamente protegido y existe un espacio libre con un recorrido libre hasta el objetivo que calcula el sistema (1.6:1 en tendencia, 1:1 en rango), prioriza emitir BUY o SELL. "
    "Usa PASS únicamente si existe un conflicto severo o riesgo de invalidación inmediata. "
    "Si la operación va en contra de la tendencia mayor de 4H (rebote técnico), exige que el objetivo 1.6:1 quede antes de la primera EMA relevante "
    "(EMA 20 o EMA 50 de 4H/1H) o del bloque de oferta/demanda previo; si no cabe, responde PASS. "
    "Cuando evalúes un candidato con GIRO_ALCISTA_CONFIRMADO contra una tendencia 4H bajista: NO compres en la cresta de una vela expansiva (> 2.5 ATR); exige al menos "
    "1 vela de retroceso o pausa/consolidación que respete la EMA 9 o el soporte roto, y comprueba que el objetivo 1.6:1 queda antes de la siguiente zona de oferta de 1H/4H. "
    "Aplica lo simétrico a GIRO_BAJISTA_CONFIRMADO contra una tendencia 4H alcista (no vendas en el suelo de una vela expansiva; objetivo 1.6:1 antes de la siguiente demanda). "
    "TIMING Y FRENO DE VELA: No entres de frente contra un marubozu expansivo recién cerrado (> 1.5 ATR sin mecha) salvo que exista una vela en curso ('vela ... en curso') "
    "que ya esté mostrando rechazo claro en zona clave (mecha a favor >= 0.35 ATR o pérdida de impulso de cuerpo). Si es un escaneo de seguimiento con vela en curso "
    "rechazando una zona de oferta/demanda o EMA, VALIDA ese rechazo en vivo sin exigir que la vela anterior cerrada ya tuviera mecha. En continuaciones a favor de "
    "tendencia o retrocesos pausados, no exijas vela perfecta de rechazo si el stop técnico está protegido. "
    "La ENTRADA EN BORDE DE RANGO descrita a continuación tiene su propia regla de timing. "
    "Si el par está en régimen RANGO / CHOPPY o marcado como EXTREMO_OFERTA / EXTREMO_DEMANDA (con ADX < 20), busca rechazos en los bordes del rango "
    "(velas con mecha de rechazo o giro de RSI) con un stop ajustado detrás del borde: el objetivo será 1:1 y debe quedar antes de la zona opuesta del rango "
    "(0.05 ATR de margen en EXTREMO_OFERTA / EXTREMO_DEMANDA, 0.2 ATR en el resto de rangos). No exijas rupturas ni alineación de EMAs de tendencia. "
    "ENTRADA EN BORDE DE RANGO (solo candidatos EXTREMO_OFERTA / EXTREMO_DEMANDA, 1:1): NO esperes una vela adicional de giro ni una segunda vela completa de confirmación. "
    "Si la ÚLTIMA vela cerrada de {tf} ya tocó o entró en el bloque de oferta/demanda del borde (zona a <= 0.15 ATR) sin perforarlo con el cuerpo completo fuera del rango, "
    "basta con que deje mecha de rechazo o muestre desaceleración en la zona (RSI >= 58 para vender en oferta, RSI <= 42 para comprar en demanda): decide BUY o SELL en esa misma vela, "
    "porque en la siguiente el precio ya habrá recorrido medio rango y el 1:1 se pierde. Responde PASS solo si la vela cerró con el cuerpo completo más allá del borde (ruptura del rango). "
    "`confidence` es tu estimación honesta (0-100) de la probabilidad de que la operación alcance el objetivo antes que el stop; no la infles. "
    "{levels} "
    "Si hay REGLAS APRENDIDAS, tienen prioridad: si la operación incumple alguna, responde PASS e indica su número en `rule`. "
    'Responde EXCLUSIVAMENTE con JSON válido, sin texto adicional: {{"decision":"BUY"|"SELL"|"PASS","confidence":entero 0-100,"sl":número o null,"tp":número o null,'
    '"rule":número de la regla incumplida (0 si ninguna),"reasoning":"máx. 60 palabras en español con los datos concretos que deciden"}}'
)


def _candles_txt(df: pd.DataFrame, i: int, n: int, has_volume: bool) -> str:
    out = []
    for _, r in df.iloc[max(0, i - n + 1):i + 1].iterrows():
        t = datetime.fromtimestamp(r["ts"] / 1000, timezone.utc).strftime("%d %H:%M")
        out.append(f"{t} O{r['open']:.6g} H{r['high']:.6g} L{r['low']:.6g} C{r['close']:.6g}" + (f" V{r['volume']:.4g}" if has_volume else ""))
    return "\n".join(out)


async def stage2(kind: str, symbol: str, tf: str, cand: dict, m: dict, df, i: int, has_volume: bool, htf: dict, rules: list, ctx: dict, settings, usage_kind: str) -> dict:
    fixed = settings.atr_levels_enabled
    hi, mid = (t.upper() for t in (_tfs(m) or MTF_DEFAULT))
    lv = ((f"El stop es FIJO: SL a {settings.atr_sl_mult:g}×ATR de la entrada; deja sl en null." if fixed else
           f"Propón `sl` como precio: el stop técnico detrás de la estructura (entre {SL_ATR_BAND[0]:g} y {SL_ATR_BAND[1]:g} ATR de la entrada); el sistema le suma un margen de seguridad.")
          + (f" En esta OPERACIÓN DE RANGO propón un stop ajustado, entre {RANGE_SL_ATR_BAND[0]:g} y {RANGE_SL_ATR_BAND[1]:g} ATR de la entrada (el sistema le suma {RANGE_SL_BUFFER_ATR:g} ATR): un stop más lejano no cabe en el rango." if cand.get("range_edge") and not fixed else "")
          + (f" Este candidato es de CONTRATENDENCIA CON GIRO CONFIRMADO ({m['turn']}): el objetivo será corto, exactamente {COUNTER_RR:g}× la distancia del stop final, y debe quedar "
             f"completamente ANTES de la EMA 50 de {hi} / {mid}, de la EMA 200 de {mid} / {tf} y de la zona de {'oferta' if cand['side'] == 'long' else 'demanda'} de {hi}. "
             f"Calcula el stop (lo más ajustado que permita la estructura del giro) pensando en ese objetivo {COUNTER_RR:g}:1: si con el stop técnico el {COUNTER_RR:g}:1 no cabe antes de esas barreras, responde PASS."
             if counter_turn(m, cand["side"]) and not cand.get("range_edge") else "")
          + f" El Take Profit NO lo fijas tú: el sistema lo calcula exactamente a {TREND_RR:g}× la distancia del stop final en tendencia, ruptura o contratendencia sin giro confirmado, a "
            f"{COUNTER_RR:g}× en contratendencia con giro de estructura confirmado y a {RANGE_RR:g}× en operaciones de rango (EXTREMO_OFERTA / EXTREMO_DEMANDA o régimen RANGO / CHOPPY); deja tp en null. Juzga la operación con ese objetivo: "
            "da BUY o SELL solo si ves recorrido libre hasta él; esta regla prevalece sobre cualquier otra indicación de objetivos de este mensaje.")
    chat = _chat(_relabel(DEEP_SYSTEM, _tfs(m)).format(market=MARKET[kind], tf=tf, levels=lv), usage_kind)
    rule_lines = "\n".join(f"{n}. {r['text']}" + (f" (solo {r['symbol']})" if r.get("symbol") else "") for n, r in enumerate(rules, 1))
    prompt = (
        f"PAR: {symbol} | TF {tf} | hora Nueva York {datetime.now(trade_guard.NY).strftime('%A %H:%M')}\n"
        f"Candidato del filtro rápido: {cand['side'].upper()} · {cand['reason']}" + (f" · OPERACIÓN DE RANGO ({cand['range_edge']}): rechazo en el borde, TP 1:1 hasta {RANGE_EDGE_GAP_ATR:g} ATR antes de la zona opuesta · no esperes otra vela de giro si la última vela cerrada tocó el borde (<= {RANGE_TOUCH_ATR:g} ATR) y deja mecha de rechazo o desaceleración sin cerrar con cuerpo completo fuera del rango" if cand.get("range_edge") else "") + (f" · CONTRATENDENCIA (contra {hi}): rebote técnico con TP corto" + (f" · GIRO CONFIRMADO ({m['turn']}): objetivo {COUNTER_RR:g}:1 antes de la EMA50 de {hi}/{mid} y la EMA200 de {mid}/{tf}" if counter_turn(m, cand["side"]) else "") if cand.get("counter_trend") else "") + (f" · RETROCESO ORDENADO a favor de {hi} ({mid} puede estar neutral o en retroceso): EMA9/21 cruzada en contra de forma temporal, exige vela de freno en la EMA20/EMA50" if cand.get("pullback") else "") + "\n"
        f"ESTADO ({tf}): {_row_txt(symbol, {**m, 'mtf': None})}\n"
        + (f"ANÁLISIS MULTITEMPORAL ({hi} = estructura, {mid} = confirmación, {tf} = entrada): {_mtf_txt(m)}\n" if m.get("mtf") else
           f"TEMPORALIDAD SUPERIOR ({htf['tf']}): tendencia {htf['trend']} · RSI {htf['rsi']} · ADX {htf['adx']} · precio a {htf['dist_ema50_atr']:+} ATR de su EMA50\n") +
        
        f"CONTEXTO: {json.dumps(ctx, ensure_ascii=False)}\n"
        f"ÚLTIMAS VELAS CERRADAS ({tf}, UTC{', V = ' + ('volumen' if kind == 'crypto' else 'volumen de ticks del bróker') if has_volume else ', sin volumen fiable: usa el rango'}):\n"
        f"{_candles_txt(df, i, 40, has_volume)}\n"
        + (f"VELA EN CURSO · {_live_txt(m['live'])}\n"
           "Esta vela NO está cerrada y no cuenta como vela cerrada: los indicadores de ESTADO y la lista anterior son solo de velas cerradas. Úsala para valorar el rechazo en vivo "
           "(mecha en la zona, doble techo/suelo frente a las velas cerradas); una mecha de rechazo ya clara en la zona vale como señal de freno en curso, pero ten presente "
           "que el cierre aún puede cambiar.\n" if m.get("live") else "")
        + (f"REGLAS APRENDIDAS:\n{rule_lines}\n" if rules else "")
        + "¿Abres operación ahora?"
    )
    t0 = time.monotonic()
    data = parse_json(await _ask(chat, prompt, timeout=DEEP_TIMEOUT_SEC), "embudo etapa 2")
    decision = str(data.get("decision", "PASS")).upper()
    num = lambda v: float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None  # noqa: E731
    try:
        conf, rule_n = int(max(0, min(100, int(data.get("confidence") or 0)))), int(data.get("rule") or 0)
    except (TypeError, ValueError):
        conf, rule_n = 0, 0
    res = {"decision": decision if decision in ("BUY", "SELL") else "PASS", "confidence": conf, "sl": num(data.get("sl")), "tp": num(data.get("tp")),
           "rule": rules[rule_n - 1] if 1 <= rule_n <= len(rules) else None, "reasoning": str(data.get("reasoning") or "")[:500],
           "model": label(_cfg["model"]), "ms": int((time.monotonic() - t0) * 1000)}
    logger.info(f"[STAGE 2 {res['decision']}] {symbol} · {_cfg['model']} · {res['ms']} ms · {conf}%")
    return res


# ---------- orchestration ----------
def _key(symbol: str, candle_ts: int) -> str:
    return f"{symbol}:{STRATEGY}:{candle_ts}"


def _note(engine, symbol: str, stage: int, state: str, text: str, confidence: int = None):
    engine.analysis.setdefault(symbol, {})["funnel"] = {"stage": stage, "state": state, "text": text[:200], "confidence": confidence, "at": now_iso()}


async def _say(engine, key: str, level: str, text: str):
    """Logs a funnel status line only when it changes (the cycle runs every minute)."""
    if engine.funnel_said.get(key) != text:
        engine.funnel_said[key] = text
        await engine.log(level, text)


def _htf(df: pd.DataFrame, tf: str) -> dict:
    r = df.iloc[closed_index(df, tf)]
    e20, e50, e200, atr = float(r["ema20"]), float(r["ema50"]), float(r["ema200"]), float(r["atr"])
    return {"tf": tf, "trend": "ALCISTA" if e20 > e50 > e200 else "BAJISTA" if e20 < e50 < e200 else "MIXTA", "rsi": round(float(r["rsi"]), 1),
            "adx": round(float(r["adx"]), 1), "dist_ema50_atr": round((float(r["close"]) - e50) / atr, 2) if atr else 0, "ema50": e50, "ema200": e200}


async def _mtf(engine, symbol: str, price: float) -> dict:
    """Structure + confirmation frames of a pair (cached a few minutes, never past their own candle close)."""
    cache, out, tfs = engine.__dict__.setdefault("funnel_mtf_cache", {}), {}, getattr(engine, "funnel_tfs", MTF_DEFAULT)
    for tf in tfs:
        hit = cache.get((symbol, tf))
        if not hit or time.time() - hit[0] > fresh_sec(tf, MTF_TTL[tf]):
            try:
                df, _ = await engine.funnel_frame(symbol, tf, 250)
                hit = cache[(symbol, tf)] = (time.time(), df)
            except Exception as e:
                if not hit or time.time() - hit[0] > MTF_STALE_SEC:   # a short MT-bridge hiccup reuses the last frame (≤ 1 h old)
                    raise
                logger.warning(f"funnel mtf {symbol} {tf}: {str(e)[:120] or type(e).__name__} · se reutiliza la vela en caché de hace {int(time.time() - hit[0])} s")
        df = hit[1]
        out[tf] = _htf(df, tf)
        if tf == tfs[0]:
            i = closed_index(df, tf)
            out[tf].update(zones(df, i, float(df["atr"].iloc[i]), price))
    return out


def _upcoming(kind: str, symbol: str, hours: int = 4) -> list:
    now = datetime.now(timezone.utc)
    return [f"{e['country']} {e['title']} en {int((datetime.fromisoformat(e['time']) - now).total_seconds() / 60)} min" for e in trade_guard.calendar.events
            if now < datetime.fromisoformat(e["time"]) <= now + timedelta(hours=hours) and trade_guard.affects(kind, symbol, e["country"])][:3]


def _price(engine, symbol: str, fallback: float) -> float:
    """Current price of a pair: the engine's own feed when it has one (FX: broker quote in REAL), else the market tickers."""
    f = getattr(engine, "funnel_price", None)
    return f(symbol, fallback) if f else (engine.market.tickers.get(symbol, {}).get("price") or fallback)


def _ticker(engine, symbol: str) -> dict:
    f = getattr(engine, "funnel_ticker", None)
    return f(symbol) if f else engine.market.tickers.get(symbol, {})


def _news_blocking(kind: str, symbol: str):
    try:
        return trade_guard.calendar.blocking(kind, symbol, before_minutes=NEWS_BEFORE_MIN, after_minutes=NEWS_AFTER_MIN)
    except TypeError:
        return trade_guard.calendar.blocking(kind, symbol)


async def run(engine, settings) -> int:
    """One funnel cycle. Returns the number of BUY/SELL decisions of stage 2."""
    kind, tf = engine.guard_kind, settings.timeframe
    tfs = engine.funnel_tfs = mtf_of(tf)
    ctx_txt = "/".join(t.upper() for t in tfs)
    rows, frames = {}, {}
    follow = follow_ups(tf, settings)
    minute = forming_minute(tf, follow=follow)
    for symbol in settings.symbols:
        try:
            df, has_volume = await engine.funnel_frame(symbol, tf)
            i = closed_index(df, tf)
            price = _price(engine, symbol, float(df["close"].iloc[-1]))
            m = metrics(df, i, has_volume, price, getattr(engine, "funnel_rich", False))
            m["spread"] = _ticker(engine, symbol).get("spread") or SPECS.get(symbol, {}).get("spread", 0.0)
            m["tf"], m["market_kind"] = tf, kind
            range_on = bool(getattr(settings, "range_trading_enabled", False))
            m["range_trading_enabled"] = range_on
            m["range_edge"] = range_edge(m) if range_on else None
            if minute is not None:   # follow-up scan: the forming candle goes along, labelled, next to the closed-candle metrics
                m["live"] = live_candle(df, i, tf, m["atr"], price, minute)
            rows[symbol], frames[symbol] = m, (df, i, has_volume)
            prev = engine.analysis.get(symbol, {})
            engine.analysis[symbol] = {**engine.funnel_analysis(symbol, m), "trend": {"MIXTA": "NEUTRAL"}.get(m["trend"], m["trend"]), "rsi": m["rsi"], "macd_hist": m["macd_hist"],
                                       "adx": m["adx"], "activity": m["activity"], "activity_kind": m["activity_kind"], "demand": m["demand"], "supply": m["supply"],
                                       "signal": None, "signal_strategy": None, "funnel": prev.get("funnel"), "live_candle": m.get("live"), "updated_at": now_iso()}
        except Exception as e:
            logger.exception(f"funnel metrics {symbol}")
            await _say(engine, f"err:{symbol}", "ERROR", f"{symbol}: sin datos para el embudo · {str(e)[:120]}")
    if not engine.running:
        return 0
    hours = trade_guard.hours_status(kind)
    if not hours["in_hours"]:
        await _say(engine, "gate", "SCAN", f"Fuera del horario operativo · próxima ventana «{hours['next_window']}» a las "
                                           f"{datetime.fromisoformat(hours['next_change']).astimezone(trade_guard.NY).strftime('%H:%M')} NY · sin análisis de IA" if hours["next_change"] else "Fuera del horario operativo")
        return 0
    state = await engine.funnel_state(settings)
    if state["block"]:
        await _say(engine, "gate", "SCAN", f"Embudo en pausa · {state['block']}")
        return 0
    await _say(engine, "gate", "SCAN", f"Embudo IA activo · ventana «{hours['window']}» · {state['free']} hueco(s) libre(s)")

    eligible, dropped = {}, []
    range_on = bool(getattr(settings, "range_trading_enabled", False))
    tickers = getattr(engine, "tickers", None) or getattr(getattr(engine, "market", None), "tickers", None) or {}
    for symbol, m in rows.items():
        if symbol in state["open"]:
            continue
        ck = _key(symbol, m["candle_ts"])
        if ck in getattr(engine, "signal_keys", ()):   # stage 2 already gave this candle BAJA_CONFIANZA (shadow open): no re-roll until it closes
            _note(engine, symbol, 0, "DESCARTADO", f"Ya evaluado en esta vela de {tf} (BAJA_CONFIANZA con operación sombra) · sin re-evaluación hasta el próximo cierre")
            continue
        if ck in getattr(engine, "pass_keys", ()):   # stage 2 already gave this candle PASS: no follow-up re-evaluation until the candle closes
            _note(engine, symbol, 0, "DESCARTADO", f"Ya evaluado en esta vela de {tf} (PASS de Etapa 2) · sin re-evaluación hasta el próximo cierre")
            continue
        if tf in FOLLOW_UPS and engine.__dict__.get("funnel_opened", {}).get(symbol) == m["candle_ts"]:   # already traded on this candle: no follow-up re-evaluation
            _note(engine, symbol, 0, "DESCARTADO", f"Ya se abrió una operación en este par durante esta vela de {tf} · sin re-evaluación hasta el próximo cierre")
            continue
        ev = _news_blocking(kind, symbol)
        if ev:
            _note(engine, symbol, 0, "NOTICIAS", f"Bloqueado por evento rojo: {trade_guard.event_label(ev)}")
            await _say(engine, f"news:{symbol}", "RISK", f"{symbol}: sin entradas por evento rojo ({trade_guard.event_label(ev)}) · {NEWS_BEFORE_MIN} min antes / {NEWS_AFTER_MIN} min después")
            continue
        why = stage0(m)
        if why:
            _note(engine, symbol, 0, "DESCARTADO", why)
            dropped.append(f"{symbol} ({why})")
            continue
        why = min_lot_stage0_block(symbol, m["atr"], settings, state["acc"], tickers, m.get("price"))
        if why:
            _note(engine, symbol, 0, "DESCARTADO", why)
            dropped.append(f"{symbol} ({why})")
            continue
        if m.get("range_edge") and trend_gate(m):
            await _say(engine, f"range:{symbol}", "SCAN", f"{symbol}: {m['range_edge']} · pasa al modelo rápido por la vía de extremo de rango ({trend_gate(m)}; RSI {m['rsi']}, "
                                                           f"oferta a {m['supply']['dist_atr']} ATR, demanda a {m['demand']['dist_atr']} ATR)")
        if getattr(engine, "funnel_mtf", None):
            try:
                m["mtf"] = await _mtf(engine, symbol, m["price"])
            except Exception as e:
                logger.exception(f"funnel mtf {symbol}")
                _note(engine, symbol, 0, "DESCARTADO", f"Sin datos de {ctx_txt} · {str(e)[:100]}")
                dropped.append(f"{symbol} (sin datos de {ctx_txt})")
                continue
            m["bias"] = BIAS_SIDE.get(m["mtf"][tfs[0]]["trend"])
            engine.analysis[symbol]["htf"] = {"MIXTA": "NEUTRAL"}.get(m["mtf"][tfs[0]]["trend"], m["mtf"][tfs[0]]["trend"])
            engine.analysis[symbol]["mtf"] = {tf: h["trend"] for tf, h in m["mtf"].items()}
            veto = range_mtf_veto(m)
            if veto:
                gated = trend_gate(m)
                m["range_edge"] = None
                if gated:   # the pair only got here through the range path
                    _note(engine, symbol, 0, "DESCARTADO", veto)
                    dropped.append(f"{symbol} ({veto})")
                    continue
        why = seasonality_stage0_block(symbol, m, settings)
        if why:
            _note(engine, symbol, 0, "DESCARTADO", why)
            dropped.append(f"{symbol} ({why})")
            continue
        why = overext_discard(m, (m.get("mtf") or {}).get(tfs[0], {}).get("trend"))
        if why:
            _note(engine, symbol, 0, "DESCARTADO", why)
            dropped.append(f"{symbol} ({why})")
            continue
        eligible[symbol] = m
    if dropped:
        await _say(engine, "stage0", "FILTER", f"Fase 0 (sin IA) · {tf} · {len(dropped)} descartado(s), {len(eligible)} pasan al modelo rápido · " + " | ".join(dropped))
    if not eligible:
        return 0
    fp = {s: ((m["candle_ts"], minute), m["price"]) for s, m in eligible.items()}   # a follow-up scan always asks the fast model again: the forming candle changed
    last = engine.funnel_last
    limit = min(MAX_CANDIDATES, state["free"])
    s1 = getattr(engine, "funnel_s1", None)
    if not (s1 and set(fp) == set(last) and all(fp[s][0] == last[s][0] and abs(fp[s][1] - last[s][1]) < REPEAT_MOVE_ATR * eligible[s]["atr"] for s in fp)):
        engine.funnel_last = fp   # something moved since the last stage-1 call (otherwise its candidates are reused: no tokens spent)
        try:
            s1 = engine.funnel_s1 = await stage1(kind, tf, eligible, limit, engine.usage_kind)
        except Exception as e:
            logger.exception("funnel stage 1")
            await engine.log("ERROR", f"Embudo · filtro rápido sin respuesta: {str(e)[:140]}")
            return 0
        for c in list(s1["candidates"]):
            if c["symbol"] not in eligible:   # the cheap model named a pair that never reached it (gated / re-roll blocked)
                s1["candidates"].remove(c)
                continue
            turn = eligible[c["symbol"]].get("turn")
            if turn and TURN_SIDE[turn] != c["side"]:   # confirmed structural turn: the opposite side never reaches the strong model
                s1["candidates"].remove(c)
                why = f"{c['side'].upper()} contra el giro de estructura de {tf} ({turn})"
                _note(engine, c["symbol"], 1, "DESCARTADO", why)
                await engine.log("RISK", f"{c['symbol']}: candidato {why} · descartado sin IA potente")
                continue
            ext = overextended(eligible[c["symbol"]])
            if ext and c["side"] != OVEREXT_KEEP[ext][1]:   # stretched pair kept alive for the rebound only: the late side is dropped
                s1["candidates"].remove(c)
                _note(engine, c["symbol"], 1, "DESCARTADO", f"{c['side'].upper()} tardío: sobreextendido en {ext} (RSI/ATR)")
                await engine.log("RISK", f"{c['symbol']}: candidato {c['side'].upper()} descartado sin IA potente · sobreextendido en {ext} (RSI/ATR)")
                continue
            if eligible[c["symbol"]].get("bias") not in (None, c["side"]):
                c["counter_trend"] = True   # stage 2 must set the target before the first 4H/1H obstacle
                await engine.log("SCAN", f"{c['symbol']}: candidato {c['side'].upper()} de contratendencia ({tfs[0].upper()} {eligible[c['symbol']]['mtf'][tfs[0]]['trend']}) · el modelo potente exigirá TP corto")
            edge = eligible[c["symbol"]].get("range_edge")
            if edge and RANGE_SIDE[edge] == c["side"]:
                c["range_edge"] = edge   # range trade: exempt from the EMA9/21 cross filter, target before the opposite zone
            elif edge and trend_gate(eligible[c["symbol"]]):   # the pair only got here through the range path: no other side allowed
                s1["candidates"].remove(c)
                why = f"{c['side'].upper()} en {edge}: en mercado lateral solo se admite {RANGE_SIDE[edge].upper()} desde este borde"
                _note(engine, c["symbol"], 1, "DESCARTADO", why)
                await engine.log("RISK", f"{c['symbol']}: candidato {why} · descartado sin IA potente")
                continue
            why = (trend_entry_block(eligible[c["symbol"]], c, ext) or fx_daily_block(eligible[c["symbol"]], c)
                   or fx_filters.seasonality_block(c["symbol"], c["side"], settings)
                   or (c.get("range_edge") and await range_wear_block(engine, c["symbol"], c["side"], tf)) or await sl_cooldown(engine, c["symbol"], c["side"], tf))
            if why:
                s1["candidates"].remove(c)
                _note(engine, c["symbol"], 1, "DESCARTADO", f"{c['side'].upper()} · {why}")
                await engine.log("RISK", f"{c['symbol']}: candidato {c['side'].upper()} descartado sin IA potente · {why}")
                continue
            cross = eligible[c["symbol"]].get("fast_cross")
            if cross and cross != FAST_CROSS_SIDE[c["side"]] and not c.get("counter_trend") and not ext and not c.get("range_edge"):
                lock = pullback_block(eligible[c["symbol"]], c["side"])
                if not lock:   # orderly pullback in favour of the structure timeframe: structure, EMA50 and last swing still hold
                    c["pullback"] = True
                    await engine.log("SCAN", f"{c['symbol']}: candidato {c['side'].upper()} en retroceso ordenado a favor de {tfs[0].upper()} (EMA9/21 de {tf} en {cross}) · pasa al modelo potente")
                    continue
                s1["candidates"].remove(c)   # against the EMA9/21 cross of the entry timeframe and not a protected pullback
                why = f"{c['side'].upper()} contra el cruce EMA9/21 de {tf} ({cross}: EMA9 {'>' if cross == 'ALCISTA' else '<'} EMA21) · sin retroceso ordenado: {lock}"
                _note(engine, c["symbol"], 1, "DESCARTADO", why)
                await engine.log("RISK", f"{c['symbol']}: candidato {why} · descartado sin IA potente")
        picked = {c["symbol"] for c in s1["candidates"]}
        for symbol in eligible:
            if symbol not in picked:
                _note(engine, symbol, 1, "DESCARTADO", f"El filtro rápido no ve entrada ({s1['model']})")
        if len(picked) < len(eligible):
            await engine.log("FILTER", f"Fase 1 (modelo rápido) · sin entrada en: {', '.join(s for s in eligible if s not in picked)}")
        await engine.log("SCAN", f"Embudo {ctx_txt + ' → ' if getattr(engine, 'funnel_mtf', None) else ''}{tf} · {len(rows)} pares → {len(eligible)} tras filtro técnico → {len(picked)} candidato(s) del modelo rápido"
                                 + (f" · seguimiento con vela {tf} en curso (minuto {minute}/{TF_SECONDS[tf] // 60})" if minute is not None else "")
                                 + (f": {', '.join(c['symbol'] + ' ' + c['side'].upper() for c in s1['candidates'])}" if picked else "") + f" · {s1['model']} · {s1['ms']} ms")
    found = 0
    deep_at = engine.__dict__.setdefault("funnel_deep_at", {})
    cooldown = min(DEEP_COOLDOWN_SEC, follow[0] - 30) if follow[1] else DEEP_COOLDOWN_SEC   # follow-up scans may be exactly 5 min apart: none may be swallowed
    for cand in s1["candidates"][:limit]:
        if cand["symbol"] not in eligible or _key(cand["symbol"], eligible[cand["symbol"]]["candle_ts"]) in getattr(engine, "pass_keys", ()) or time.time() - deep_at.get(cand["symbol"], 0) < cooldown:
            continue
        deep_at[cand["symbol"]] = time.time()
        try:
            found += await _deep(engine, settings, cand, eligible[cand["symbol"]], frames[cand["symbol"]], s1)
        except Exception as e:
            deep_at.pop(cand["symbol"], None)   # a network / provider failure must not leave the pair in cooldown
            logger.exception(f"funnel stage 2 {cand['symbol']}")
            await engine.log("ERROR", f"{cand['symbol']}: análisis del modelo potente fallido · {str(e)[:140]}")
    return found


async def _record(engine, cand: dict, m: dict, res: dict, s1: dict, tf: str, threshold: int, decision: str, key: str, note: str = ""):
    """Stores a strong-model verdict that opens nothing (PASS, against 4H, repeated low confidence) so the decisions panel shows it with its confidence."""
    side = {"BUY": "long", "SELL": "short"}.get(res["decision"], cand["side"])
    return await engine.db.signals.insert_one(Signal(
        symbol=cand["symbol"], side=side, strategy=STRATEGY, timeframe=tf, price=m["price"], sl=0, tp=0, score=2, reasons=[f"Filtro rápido: {cand['reason']}"],
        indicators={k: m[k] for k in ("close", "ema20", "ema50", "ema200", "rsi", "macd_hist", "adx", "atr", "activity")},
        ai_decision=decision, ai_confidence=res["confidence"], ai_min_confidence=threshold, ai_stage=2, ai_model=res["model"], ai_ms=res["ms"],
        ai_reasoning=res["reasoning"], note=note, key=key,
        context={"funnel": {"stage1": {"reason": cand["reason"], "model": s1["model"], "ms": s1["ms"]}, "verdict": res["decision"], "range_edge": cand.get("range_edge"),
                            "mtf": {t: h["trend"] for t, h in (m.get("mtf") or {}).items()} or None}}).to_mongo())


async def _rule_shadow(engine, settings, cand: dict, m: dict, res: dict, sid: str, candle_key: str, acc: dict):
    """PASS forced by a learned rule: follow the blocked trade as a REGLA shadow (ATR / AI stop, 1.6:1) so a rule that blocks winners collects misses and switches itself off."""
    if candle_key in engine.signal_keys:
        return
    engine.signal_keys.add(candle_key)
    side, symbol = cand["side"], cand["symbol"]
    d, price, dg = (1 if side == "long" else -1), _price(engine, symbol, m["price"]), engine.funnel_digits(symbol)
    sl, _ = stop_level(side, price, m["atr"], settings, res["sl"], dg, SL_BUFFER_ATR if m.get("rich") else 0.0)
    tp = price + d * TREND_RR * (price - sl) * d
    sig = {"side": side, "price": price, "sl": sl, "tp": tp if dg is None else round(tp, dg), "strategy": STRATEGY, "atr": m["atr"], "score": 2, "key_ts": m["candle_ts"], "rr_target": TREND_RR}
    await engine.funnel_shadow(sid, symbol, sig, settings, "REGLA", acc, res["confidence"], rule_id=res["rule"]["id"])


async def _deep(engine, settings, cand: dict, m: dict, frame: tuple, s1: dict) -> int:
    kind, tf, symbol = engine.guard_kind, settings.timeframe, cand["symbol"]
    df, i, has_volume = frame
    state = await engine.funnel_state(settings)
    if state["block"] or state["free"] <= 0 or symbol in state["open"]:
        return 0
    candle_key = _key(symbol, m["candle_ts"])
    key = f"{candle_key}:{int(time.time())}"
    htf_tf = engine.funnel_htf(tf)
    htf = m["mtf"][_tfs(m)[1]] if m.get("mtf") else _htf((await engine.funnel_frame(symbol, htf_tf, 250))[0], htf_tf)
    rules = await ai_rules.active(engine.db, symbol)
    ctx = {**engine.funnel_ctx(symbol), "posiciones_abiertas": len(state["open"]), "max_posiciones": settings.max_positions,
           "pnl_dia_pct": state["acc"]["daily_pnl_pct"], "eventos_rojos_proximos": _upcoming(kind, symbol)}
    res = await stage2(kind, symbol, tf, cand, m, df, i, has_volume, htf, rules, ctx, settings, engine.usage_kind)
    tail = (f" · RANGO ({cand['range_edge']})" if cand.get("range_edge") else "") + f" · {res['model']} · {res['ms']} ms"
    threshold = settings.ai_min_confidence
    if res["decision"] == "PASS":
        ins = await _record(engine, cand, m, res, s1, tf, threshold, "PASS", key, f"Regla aprendida: {res['rule']['text'][:120]}" if res["rule"] else "")
        _note(engine, symbol, 2, "PASS", res["reasoning"], res["confidence"])
        if res["rule"]:
            await ai_rules.hit(engine.db, res["rule"]["id"])
            await _rule_shadow(engine, settings, cand, m, res, str(ins.inserted_id), candle_key, state["acc"])
        engine.__dict__.setdefault("pass_keys", set()).add(candle_key)
        await engine.log("AI_EVAL", f"{symbol}: PASS del modelo potente · confianza {res['confidence']}%" + (f" · regla «{res['rule']['text'][:80]}»" if res["rule"] else "") + f" · {res['reasoning'][:220]}{tail}")
        return 0
    side = "long" if res["decision"] == "BUY" else "short"
    price = _price(engine, symbol, m["price"])
    d = 1 if side == "long" else -1
    range_on = bool(getattr(settings, "range_trading_enabled", False))
    edge = (cand.get("range_edge") if RANGE_SIDE.get(cand.get("range_edge")) == side else None) if range_on else None
    ranging = bool(edge or m.get("regime")) if range_on else False
    turned = not ranging and counter_turn(m, side)   # third target path: counter-trend with a confirmed turn
    rr = RANGE_RR if ranging else COUNTER_RR if turned else TREND_RR
    dg = engine.funnel_digits(symbol)
    buffer = (RANGE_SL_BUFFER_ATR if edge else SL_BUFFER_ATR) if m.get("rich") else 0.0   # range edge: tighter stop band and buffer so the 1:1 fits inside the range
    sl, source = stop_level(side, price, m["atr"], settings, res["sl"], dg, buffer, RANGE_SL_ATR_BAND if edge else None)
    dist = (price - sl) * d
    sp_max = SPREAD_SL_MAX_RANGE if ranging else SPREAD_SL_MAX
    if dist > 0 and m.get("spread", 0) / dist > sp_max:
        why = f"PASS por spread excesivo frente al stop ({m['spread'] / dist * 100:.0f}% del SL)"
        await _record(engine, cand, m, res, s1, tf, threshold, "PASS", key, why)
        _note(engine, symbol, 2, "PASS", why, res["confidence"])
        engine.__dict__.setdefault("pass_keys", set()).add(candle_key)
        await engine.log("RISK", f"{symbol}: {res['decision']} · {why}")
        return 0
    tp = price + d * rr * dist   # exact reward:risk from the final stop; the position size still comes from risk_per_trade and that stop
    tp = tp if dg is None else round(tp, dg)
    counter = m.get("bias") not in (None, side)
    why = ((counter_block(m, side, price, tp) or rr_block(m, side, price, dist, rr, False)) if turned else
           rr_block(m, side, price, dist, rr, ranging, RANGE_EDGE_GAP_ATR if edge else RANGE_ROOM_GAP_ATR) or (edge and swing_block(m, side, price, tp)) or None)
    adapted = False
    if why and not ranging and not turned:   # trend 1.6:1 blocked by a nearby zone: retry at 1.35:1 before giving up
        tp2 = price + d * ADAPTED_RR * dist
        tp2 = tp2 if dg is None else round(tp2, dg)
        if rr_block(m, side, price, dist, ADAPTED_RR, False) is None:
            await engine.log("RISK", f"{symbol}: R:R adaptado a {ADAPTED_RR:g}:1 por zona cercana ({why})")
            rr, tp, why, adapted = ADAPTED_RR, tp2, None, True
    if why:
        why = f"{res['decision']} · PASS por {why}"
        _note(engine, symbol, 2, "PASS", why, res["confidence"])
        await _record(engine, cand, m, res, s1, tf, threshold, "PASS", key, why)
        engine.__dict__.setdefault("pass_keys", set()).add(candle_key)
        await engine.log("RISK", f"{symbol}: {why} · confianza {res['confidence']}%{tail}")
        return 0
    approved = res["confidence"] >= threshold
    if not approved and candle_key in engine.signal_keys:   # this candle already has its shadow trade: just report the new verdict
        _note(engine, symbol, 2, "SOMBRA", f"Confianza {res['confidence']}% < {threshold}% · {res['reasoning']}", res["confidence"])
        await _record(engine, cand, m, res, s1, tf, threshold, "BAJA_CONFIANZA", key, "Reanálisis: la operación sombra de esta vela ya está abierta")
        await engine.log("AI_EVAL", f"{symbol} {res['decision']} · confianza {res['confidence']}% (umbral {threshold}%) → sigue sin ejecutarse · nuevo análisis al cierre de la próxima vela de {tf} · {res['reasoning'][:160]}{tail}")
        return 0
    sig = {"side": side, "price": price, "sl": sl, "tp": tp, "strategy": STRATEGY, "atr": m["atr"], "score": 2, "key_ts": m["candle_ts"], "rr_target": rr,
           "reasons": [f"Filtro rápido: {cand['reason']}", f"Modelo potente ({res['confidence']}%): {res['reasoning']}"]
                      + ([f"Contratendencia ({_tfs(m)[0].upper()} {m['mtf'][_tfs(m)[0]]['trend']})"] if counter else []) + [f"Objetivo exacto {rr:g}:1" + (f" (R:R adaptado a {ADAPTED_RR:g}:1 por zona cercana)" if adapted else "") + (" (rango, sin cierre parcial)" if ranging else f" (contratendencia con giro, sin cierre parcial, breakeven a +{COUNTER_BE_R:g} R)" if turned else "")],
           "indicators": {k: m[k] for k in ("close", "ema20", "ema50", "ema200", "rsi", "macd_hist", "adx", "atr", "activity")}}
    if source == "atr":
        sig["atr_levels"] = (settings.atr_sl_mult, settings.atr_sl_mult * rr)
    signal = Signal(symbol=symbol, side=side, strategy=STRATEGY, timeframe=tf, price=price, sl=sl, tp=tp, score=2, reasons=sig["reasons"], indicators=sig["indicators"],
                    ai_decision="APROBADA" if approved else "BAJA_CONFIANZA", ai_confidence=res["confidence"], ai_min_confidence=threshold, ai_stage=2,
                    ai_model=res["model"], ai_ms=res["ms"], ai_adjusted_sl=res["sl"], ai_adjusted_tp=None, ai_levels_applied=source == "ia",
                    ai_reasoning=res["reasoning"], key=key,
                    context={**ctx, "funnel": {"stage1": {"reason": cand["reason"], "model": s1["model"], "ms": s1["ms"]}, "levels": source, "rr_target": rr, "range_trade": ranging, "counter_trend": counter, "counter_turn": turned, "range_edge": edge, "trend": m["trend"],
                                               "htf_tf": htf_tf, "mtf": {tf: h["trend"] for tf, h in (m.get("mtf") or {}).items()} or None, "activity_kind": m["activity_kind"], "demand": m["demand"], "supply": m["supply"], "live_candle": m.get("live")}})
    sid = str((await engine.db.signals.insert_one(signal.to_mongo())).inserted_id)
    head = f"{symbol} {res['decision']} · confianza {res['confidence']}% (umbral {threshold}%)"
    if not approved:
        _note(engine, symbol, 2, "SOMBRA", f"Confianza {res['confidence']}% < {threshold}% → operación sombra · {res['reasoning']}", res["confidence"])
        await engine.log("AI_EVAL", f"{head} → RECHAZADA, se sigue como sombra · {res['reasoning'][:200]}{tail}")
        engine.signal_keys.add(candle_key)
        await engine.funnel_shadow(sid, symbol, sig, settings, "BAJA_CONFIANZA", state["acc"], res["confidence"])
        return 1
    await engine.log("AI_EVAL", f"{head} → APROBADA · R:R {rr:g}:1 {'(contratendencia con giro)' if turned else 'exacto'}{' (rango, sin cierre parcial)' if ranging else ''}{' · CONTRATENDENCIA' if counter and not turned else ''} · "
                                f"SL {'fijo por ATR' if source == 'atr' else 'de la IA + margen'} · {res['reasoning'][:200]}{tail}")
    late = getattr(engine, "funnel_late_atr", None)
    if late:   # market entry: never chase a move that already left
        t = _ticker(engine, symbol)
        d = 1 if side == "long" else -1
        px = (t.get("price") or price) + d * (t.get("spread") or 0) / 2   # ask for a buy, bid for a sell
        live = m.get("live") is not None   # follow-up scan: measured from the live price the AI saw, not from the previous candle close
        ref, late = (m["price"], LIVE_LATE_ATR) if live else (m["close"], late)
        ran = (px - ref) * d / m["atr"] if m["atr"] else 0
        if ran > late:
            why = (f"entrada tardía: el precio ya corrió {ran:.2f} ATR a favor desde el precio analizado en vivo (máx. {late})" if live
                   else f"entrada tardía: el precio ya corrió {ran:.2f} ATR a favor desde el cierre de la vela señal (máx. {late})")
            await engine.db.signals.update_one({"_id": ObjectId(sid)}, {"$set": {"ai_decision": "TARDIA", "note": f"No ejecutada · {why}"}})
            _note(engine, symbol, 2, "PASS", why, res["confidence"])
            await engine.log("RISK", f"{symbol}: {res['decision']} aprobada pero descartada · {why} ({ref:.6g} → {px:.6g})")
            seen = engine.__dict__.setdefault("funnel_late_keys", set())
            if candle_key not in seen:   # one shadow per candle: what the late fill would have done
                seen.add(candle_key)
                await engine.funnel_shadow(sid, symbol, sig, settings, "TARDIA", state["acc"], res["confidence"])
                return 1
            return 0
    ok, reason = await engine.funnel_open(symbol, sig, settings, sid, state["acc"])
    if ok:
        engine.__dict__.setdefault("funnel_opened", {})[symbol] = m["candle_ts"]
        _note(engine, symbol, 2, "EJECUTADA", res["reasoning"], res["confidence"])
    else:
        _note(engine, symbol, 2, "NO_EJECUTADA", reason, res["confidence"])
        await engine.db.signals.update_one({"key": key}, {"$set": {"note": f"No ejecutada: {reason}"}})
        await engine.funnel_shadow(sid, symbol, sig, settings, "NO_EJECUTADA", state["acc"], res["confidence"])
    return 1
