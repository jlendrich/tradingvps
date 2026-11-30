"""Hotforex V2 · session-breakout setups (adapted from trader-scanner / trader-entry / trader-exit of the day-trader-skill pack).

The same pure functions drive the live scan and the Time Machine history, so the history really is «the same rule on every past session»:
  orb         first closed 5m candle that CLOSES beyond the session's opening range (first `or_bars` candles); a wick is not a trigger
  asia_range  London only: first closed 5m candle after the London open that CLOSES beyond the Tokyo-open → London-open range
Stop = range midpoint (rounded away from the entry), target = entry ± R × risk. Filters: no chase (close ≤ ½ range past the level),
1H trend (close vs EMA50) and a stop wide enough to survive the spread."""
import math
import numpy as np
from fx.v2.sessions import bounds, BAR_SEC

SETUPS = {"orb": "Ruptura del rango de apertura", "asia_range": "Ruptura del rango asiático"}
STRATEGY = {k: f"v2_{k}" for k in SETUPS}
INFO = {
    "v2_orb": {"name": "V2 · Ruptura de apertura de sesión",
               "rules": "Rango de los primeros minutos de Tokio, Londres o Nueva York; entrada con la primera vela de 5m que CIERRA fuera del rango, a favor de la EMA50 de 1H. "
                        "Stop en la mitad del rango, objetivo a R fijo, cierre al final de la sesión. Solo se ejecuta si la Máquina del tiempo da ventaja clara.",
               "basis": "Opening-range breakout (day-trader-skill: trader-scanner + trader-entry + trader-exit + trader-timemachine) adaptado a forex."},
    "v2_asia_range": {"name": "V2 · Ruptura del rango asiático",
                      "rules": "En Londres: primera vela de 5m que CIERRA fuera del rango de Tokio (09:00 Tokio → apertura de Londres), a favor de la EMA50 de 1H. Mismo stop, objetivo y Máquina del tiempo.",
                      "basis": "Ruptura del rango asiático en la apertura de Londres, validada con 10.000 simulaciones y el historial real del par."},
}
CHASE_FRAC = 0.5
MIN_RISK_PCT = 0.0002
MIN_RISK_SPREADS = 3


class Bars:
    """5-minute candles as numpy arrays (ts = bar start, unix seconds)."""

    def __init__(self, rows: list):
        a = np.asarray([r[:5] for r in rows], dtype=float).reshape(-1, 5)
        self.ts = (a[:, 0] // 1000).astype(np.int64)
        self.o, self.h, self.l, self.c = a[:, 1], a[:, 2], a[:, 3], a[:, 4]
        self._hours = None

    def __len__(self):
        return len(self.ts)

    def window(self, start: int, end: int) -> tuple:
        """Indices [i0, i1) of the candles that start in [start, end)."""
        return int(np.searchsorted(self.ts, start, "left")), int(np.searchsorted(self.ts, end, "left"))

    def hourly(self):
        """(hour start, hourly close, EMA50 of the hourly closes) built from the 5m candles."""
        if self._hours is None:
            hrs = self.ts // 3600 * 3600
            last = np.r_[np.nonzero(np.diff(hrs))[0], len(hrs) - 1] if len(hrs) else np.array([], int)
            closes = self.c[last]
            ema = np.empty_like(closes)
            k = 2 / 51
            for i, v in enumerate(closes):
                ema[i] = v if i == 0 else ema[i - 1] + k * (v - ema[i - 1])
            self._hours = (hrs[last], closes, ema)
        return self._hours

    def trend_at(self, t: int) -> tuple | None:
        """(1H close, EMA50) of the last hour fully closed at `t` (needs 50 hours of warm-up)."""
        hs, cl, ema = self.hourly()
        j = int(np.searchsorted(hs + 3600, t, "right")) - 1
        return (float(cl[j]), float(ema[j])) if j >= 50 else None


def levels(bars: Bars, setup: str, sid: str, day, or_bars: int) -> tuple | None:
    """(range high, range low, first candle start allowed to trigger) of `setup` on `day`, None when the range is incomplete."""
    o, _, _ = bounds(sid, day)
    if setup == "orb":
        i0, i1 = bars.window(o, o + or_bars * BAR_SEC)
        if i1 - i0 < or_bars:
            return None
        return float(bars.h[i0:i1].max()), float(bars.l[i0:i1].min()), o + or_bars * BAR_SEC
    if setup == "asia_range" and sid == "london":
        a0 = bounds("asia", day)[0]
        i0, i1 = bars.window(a0, o)
        if i1 - i0 < 0.8 * (o - a0) / BAR_SEC:
            return None
        return float(bars.h[i0:i1].max()), float(bars.l[i0:i1].min()), o
    return None


def first_break(bars: Bars, frm: int, until: int, hi: float, lo: float, last: int = None) -> tuple | None:
    """(index, side) of the first candle (closed by `until`) whose CLOSE is beyond the range; a close exactly on the level is not a break."""
    i0, i1 = bars.window(frm, until - BAR_SEC + 1)
    if last is not None:
        i1 = min(i1, last + 1)
    for i in range(i0, i1):
        if bars.c[i] > hi:
            return i, "long"
        if bars.c[i] < lo:
            return i, "short"
    return None


def chase_block(side: str, close: float, hi: float, lo: float) -> str | None:
    ext = close - hi if side == "long" else lo - close
    width = hi - lo
    if width > 0 and ext > CHASE_FRAC * width:
        return f"entrada tardía: el cierre quedó {ext / width:.0%} del rango más allá del nivel (máx. {CHASE_FRAC:.0%})"
    return None


def trend_block(side: str, trend: tuple | None) -> str | None:
    if not trend:
        return "sin 50 horas de datos para la EMA50 de 1H"
    close, ema = trend
    if (side == "long" and close <= ema) or (side == "short" and close >= ema):
        return f"contra la tendencia de 1H (cierre {'≤' if side == 'long' else '≥'} EMA50)"
    return None


def _round_away(v: float, digits: int, down: bool) -> float:
    f = 10 ** digits
    x = round(v * f, 6)
    return (math.floor(x) if down else math.ceil(x)) / f


def plan(side: str, entry: float, hi: float, lo: float, target_r: float, spread: float, digits: int) -> tuple:
    """({entry, sl, tp, risk}, None) or (None, reason): stop at the range midpoint, target at `target_r` × risk."""
    long = side == "long"
    sl = _round_away((hi + lo) / 2, digits, long)
    risk = entry - sl if long else sl - entry
    if risk <= 0:
        return None, "el stop queda al otro lado de la entrada"
    floor = max(MIN_RISK_SPREADS * spread, MIN_RISK_PCT * entry)
    if risk < floor:
        return None, f"stop demasiado ajustado para el spread ({risk:.{digits}f} < {floor:.{digits}f})"
    tp = round(entry + (1 if long else -1) * target_r * risk, digits)
    return {"entry": entry, "sl": sl, "tp": tp, "risk": risk}, None


def rule(bars: Bars, setup: str, sid: str, day, or_bars: int, target_r: float, spread: float, digits: int, trend_at=None, last: int = None) -> dict:
    """The whole setup on one session day: {state, ...}. state = forming | waiting | blocked | triggered (+ side, index, plan).
    `trend_at(t)` → (1H close, EMA50) at time t, None disables the 1H filter."""
    lv = levels(bars, setup, sid, day, or_bars)
    if not lv:
        return {"state": "forming"}
    hi, lo, frm = lv
    _, until, _ = bounds(sid, day)
    fb = first_break(bars, frm, until, hi, lo, last)
    out = {"hi": hi, "lo": lo, "from": frm, "until": until}
    if not fb:
        return {**out, "state": "waiting"}
    i, side = fb
    close = float(bars.c[i])
    out.update(side=side, index=i, close=close, bar_ts=int(bars.ts[i]))
    why = chase_block(side, close, hi, lo) or (trend_block(side, trend_at(int(bars.ts[i]) + BAR_SEC)) if trend_at else None)
    if why:
        return {**out, "state": "blocked", "reason": why}
    p, why = plan(side, close, hi, lo, target_r, spread, digits)
    if not p:
        return {**out, "state": "blocked", "reason": why}
    return {**out, "state": "triggered", "plan": p}
