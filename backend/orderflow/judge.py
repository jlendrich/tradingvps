"""Order Flow bot · the AI as final judge: gets the order-flow read of the last bars, the setup's backtest and the full context; answers BUY / SELL / PASS."""
import json, logging
import ai_advisor
from llm_json import parse_llm_json

logger = logging.getLogger("orderflow")
SYSTEM = (
    "Eres un trader profesional de order flow (Auction Market Theory, footprint, delta, CVD, VWAP, perfil de volumen, liquidez del libro, "
    "exposición gamma de opciones y posicionamiento institucional). Juzgas UNA señal de un sistema cuantitativo ya validado en backtest; "
    "tu trabajo es vetar las que el contexto contradice, no inventar operaciones. Responde SOLO un JSON: "
    '{"decision": "BUY" | "SELL" | "PASS", "confidence": 0-100, "reasoning": "3-5 frases en español", "risks": ["..."]}. '
    "La decisión debe coincidir con la dirección propuesta o ser PASS. Penaliza: muro de liquidez grande entre la entrada y el objetivo, "
    "gamma positiva fuerte con el precio pegado a un muro de calls/puts en contra, evento rojo próximo, fondos apalancados y gestores con "
    "cambios fuertes en contra, absorción contraria en las últimas velas."
)


def _bars(b, n=8) -> list:
    rows = []
    for t, r in b.tail(n).iterrows():
        rows.append({"t": int(t), "o": r.o, "h": r.h, "l": r.l, "c": r.c, "delta": round(r.delta, 2), "cvd_dia": round(r.cvd_d, 1),
                     "vwap": round(r.vwap, 4), "big_buy_usd": round(r.bigb), "big_sell_usd": round(r.bigs), "imb_compra_apilados": int(r.stb), "imb_venta_apilados": int(r.sts)})
    return rows


def prompt(sig: dict, b, ctx: dict, combo: dict) -> str:
    last = b.iloc[-1]
    g = ctx.get("gamma", {})
    payload = {
        "señal": {"par": sig["symbol"], "dirección": "BUY" if sig["side"] == 1 else "SELL", "setup": sig["setup_name"], "entrada_límite": sig["entry"],
                  "stop": sig["sl"], "objetivo": sig["tp"], "R": combo["R"]},
        "backtest_90_días": combo.get("stats"),
        "perfil_ayer": {"POC": last.poc, "VAH": last.vah, "VAL": last.val, "máximo": last.pdh, "mínimo": last.pdl},
        "velas_15m": _bars(b),
        "libro": ctx.get("book"),
        "gamma": {k: g.get(k) for k in ("spot", "net_gex", "flip", "call_wall", "put_wall", "regime", "error")},
        "instituciones_cot": {k: ctx.get("cot", {}).get(k) for k in ("latest", "change", "error")},
        "calendario": ctx.get("calendar"),
    }
    return "Evalúa esta señal y responde solo el JSON.\n" + json.dumps(payload, ensure_ascii=False, default=float)


async def judge(sig: dict, b, ctx: dict, combo: dict) -> dict:
    """{decision, confidence, reasoning, risks, model} — fails closed (PASS) when the AI is unavailable."""
    try:
        chat = ai_advisor._chat(SYSTEM, "of-judge")
        text = await ai_advisor._ask(chat, prompt(sig, b, ctx, combo))
        d = parse_llm_json(text) or {}
        dec = str(d.get("decision", "PASS")).upper()
        want = "BUY" if sig["side"] == 1 else "SELL"
        return {"decision": dec if dec in (want, "PASS") else "PASS", "confidence": max(0, min(100, int(float(d.get("confidence") or 0)))),
                "reasoning": str(d.get("reasoning") or "")[:1200], "risks": [str(x)[:200] for x in (d.get("risks") or [])][:5], "model": ai_advisor.label()}
    except Exception as e:
        logger.warning(f"orderflow judge: {e}")
        return {"decision": "PASS", "confidence": 0, "reasoning": f"IA no disponible: {ai_advisor.friendly_error(e)}", "risks": [], "model": ai_advisor.label(), "error": True}
