"""Downloadable diagnostic (.txt, compact Markdown) of one bot — Bybit TradingEngine or FxEngine (HotForex / Pepperstone) — for external quant audits."""
import re
import json
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from fastapi import Query
from fastapi.responses import PlainTextResponse
import ai_rules
from ai_advisor import current as ai_current
from performance import excursion_stats, confidence_calibration, by_setup, maker_stats

NY = ZoneInfo("America/New_York")
HOURS = Query(48, ge=6, le=336)
DISCARDS = (  # (label, regex) — first match wins
    ("ADX débil", r"\bADX\b"), ("volumen débil", r"volumen"), ("sobreextensión", r"sobreextend"),
    ("EMA200 / retroceso", r"EMA200|EMA50|retroceso|testeando|swing"), ("sin datos 1D/4H", r"sin datos de 1D|sin datos de 4H|1D/4H"),
    ("evento rojo", r"evento rojo|noticia"), ("fuera de horario", r"fuera de horario|mercado cerrado|fin de semana"),
    ("puente MT / desconexión", r"puente|bridge|desconect|ReadTimeout"), ("R:R / recorrido", r"R:R|recorrido|zona cercana|objetivo"),
    ("cruce EMA9/21", r"cruce EMA9"), ("entrada tardía", r"tard[ií]a|se movió"), ("confianza", r"confianza"), ("spread", r"spread"),
)


def _j(v) -> str:
    return json.dumps(v, ensure_ascii=False, default=str, separators=(", ", ": "))


def _kv(d: dict, skip=()) -> str:
    return "\n".join(f"- {k}: {_j(v) if isinstance(v, (dict, list)) else v}" for k, v in (d or {}).items() if k not in skip) or "- (vacío)"


def _f(v, n=2):
    return "-" if v is None else (f"{v:.{n}f}" if isinstance(v, float) else str(v))


def _stats(rows: list) -> dict:
    n = len(rows)
    pnl = [float(r.get("pnl") or 0) for r in rows]
    gw, gl = sum(p for p in pnl if p > 0), sum(p for p in pnl if p <= 0)
    wins, losses = [p for p in pnl if p > 0], [p for p in pnl if p <= 0]
    return {"trades": n, "win_rate_pct": round(len(wins) / n * 100, 1) if n else 0, "pnl_net": round(sum(pnl), 2),
            "fees": round(sum(float(r.get("fees") or 0) for r in rows), 2), "profit_factor": round(gw / abs(gl), 2) if gl else None,
            "avg_win": round(sum(wins) / len(wins), 2) if wins else 0, "avg_loss": round(sum(losses) / len(losses), 2) if losses else 0,
            "avg_hold_min": round(sum(float(r.get("hold_min") or 0) for r in rows) / n, 1) if n else 0}


def _group(rows: list, key) -> str:
    keys = sorted({key(r) for r in rows}, key=str)
    return "\n".join(f"- {k}: {_j(_stats([r for r in rows if key(r) == k]))}" for k in keys) or "- (sin operaciones)"


def _discard_label(msg: str) -> str:
    return next((lab for lab, rx in DISCARDS if re.search(rx, msg, re.I)), "otros")


def _stage(level: str, msg: str) -> str | None:
    if level == "RISK":
        return "RISK"
    if level == "FILTER":
        return "FASE 1" if re.search(r"fase 1|modelo rápido", msg, re.I) else "FASE 0"
    return None


def _trade_card(t: dict, s: dict | None) -> str:
    s = s or {}
    ind, f = s.get("indicators") or {}, ((s.get("context") or {}).get("funnel") or {})
    lines = [f"## {t.get('closed_at', '')[:16]} · {t['symbol']} {t['side'].upper()} · {t.get('reason')} · PnL {_f(t.get('pnl'))} ({_f(t.get('pnl_pct'))} %)",
             f"- entrada {_f(t.get('entry_price'), 6)} → salida {_f(t.get('exit_price'), 6)} · SL inicial {_f(t.get('initial_sl'), 6)} · SL final {_f(t.get('sl'), 6)} · TP {_f(t.get('tp'), 6)}"
             f" · rr_target {_f(t.get('rr_target'))} · qty {_f(t.get('qty'), 4)} · pips {_f(t.get('pips'), 1)} · duración {_f(t.get('hold_min'), 0)} min · entry_type {t.get('entry_type', 'market')}",
             f"- recorrido: MFE {_f(t.get('mfe_r'))} R · MAE {_f(t.get('mae_r'))} R · {_f(t.get('mfe_tp_pct'), 0)} % hacia TP · breakeven {bool(t.get('breakeven'))} · parcial {bool(t.get('partial_tp'))}"]
    if s:
        lines.append(f"- al abrir: IA {s.get('ai_confidence')} % (mín {s.get('ai_min_confidence')}) · niveles IA aplicados {s.get('ai_levels_applied')} · "
                     f"RSI {_f(ind.get('rsi'), 1)} · ADX {_f(ind.get('adx'), 1)} · ATR {_f(ind.get('atr'), 6)} · actividad {_f(ind.get('activity'))} · mtf {_j(f.get('mtf'))}")
        if f.get("stage1_reason") or f.get("reason"):
            lines.append(f"- Etapa 1: {f.get('stage1_reason') or f.get('reason')}")
        if s.get("ai_reasoning"):
            lines.append(f"- Etapa 2: {s['ai_reasoning'][:600]}")
    rv = t.get("ai_review")
    if rv:
        lines.append(f"- post-mortem: {rv.get('verdict')} · {rv.get('verdict_reason', '')[:300]} · mejor decisión: {rv.get('better_decision', '')[:300]}")
    return "\n".join(lines)


async def build(engine, *, bot_name: str, slug: str, hours: int, shadow_fn, usage, crypto: bool) -> str:
    db, now = engine.db, datetime.now(timezone.utc)
    since = (now - timedelta(hours=hours)).isoformat()
    settings = await engine.get_settings()
    acc = await engine.account_summary()
    out = [f"# DIAGNÓSTICO · {bot_name}", ""]

    out += ["# 1. CABECERA, ESTADO Y AJUSTES ACTIVOS",
            _kv({"bot": bot_name, "slug": slug, "modo": "REAL" if engine.live else "PAPER", "mode_label": engine.mode_label,
                 "generado_utc": now.strftime("%Y-%m-%d %H:%M:%S"), "generado_ny": now.astimezone(NY).strftime("%Y-%m-%d %H:%M:%S"),
                 "ventana_horas": hours, "desde_utc": since[:19], "running": engine.running, "broker_health": engine.broker_health(),
                 "proveedor_datos": getattr(engine, "data_provider", None) or ("broker" if engine.live else ("bybit" if crypto else "yahoo")),
                 "ia": ai_current(), "uso_ia_hoy": usage}),
            "## Ajustes", _kv(settings.model_dump()), ""]

    win = await db.trades.find({"closed_at": {"$gte": since}}).sort("closed_at", -1).to_list(5000)
    allt = await db.trades.find({}, {"pnl": 1, "fees": 1, "hold_min": 1, "reason": 1, "symbol": 1}).to_list(50000)
    out += [f"# 2. RESUMEN DE CUENTA Y RENDIMIENTO (GLOBAL VS ÚLTIMAS {hours}H)", "## Cuenta", _kv(acc),
            f"## Cerradas últimas {hours}h", _kv(_stats(win)), "## Histórico total", _kv(_stats(allt)),
            "## Por setup (histórico)", "\n".join(f"- {r['key']}: {_j(r)}" for r in await by_setup(db)) or "- (sin datos)",
            f"## Por motivo de cierre ({hours}h)", _group(win, lambda r: r.get("reason")), f"## Por par ({hours}h)", _group(win, lambda r: r.get("symbol"))]
    if crypto:
        out += ["## Órdenes maker", _kv(await maker_stats(db))]
    out.append("")

    out += ["# 3. ANÁLISIS DE EXCURSIÓN MFE / MAE (¿SE PUDIERON EVITAR PÉRDIDAS O MEJORAR SALIDAS?)",
            "## Global", _kv(await excursion_stats(db)), f"## Últimas {hours}h", _kv(await excursion_stats(db, since)), ""]

    shown = win[:100]
    sigs = {}
    from bson import ObjectId
    ids = [ObjectId(t["signal_id"]) for t in shown if t.get("signal_id") and ObjectId.is_valid(t["signal_id"])]
    async for s in db.signals.find({"_id": {"$in": ids}}):
        sigs[str(s["_id"])] = s
    out += [f"# 4. DETALLE DE OPERACIONES CERRADAS EN LA VENTANA (MÁS RECIENTES PRIMERO, HASTA 100) · {len(win)} en total",
            "\n\n".join(_trade_card(t, sigs.get(t.get("signal_id"))) for t in shown) or "(sin operaciones cerradas en la ventana)", ""]

    pos = await db.positions.find().sort("_id", -1).to_list(200)
    out += ["# 5. POSICIONES ABIERTAS ACTUALMENTE Y ÓRDENES LÍMITE PENDIENTES"]
    out += [f"- {p['symbol']} {p['side'].upper()} · entrada {_f(p.get('entry_price'), 6)} · mark {_f(p.get('mark_price'), 6)} · SL {_f(p.get('sl'), 6)} · TP {_f(p.get('tp'), 6)}"
            f" · PnL flotante {_f(p.get('unrealized_pnl'))} · MFE {_f(p.get('mfe_r'))} R · MAE {_f(p.get('mae_r'))} R · abierta {str(p.get('opened_at', ''))[:16]}"
            + (f" · última revisión IA: {_j(p['ai_review'])[:400]}" if p.get("ai_review") else "") for p in pos] or ["- (sin posiciones abiertas)"]
    if crypto:
        pend = await db.pending_entries.find({}, {"_id": 0}).to_list(100)
        out += ["## Órdenes límite pendientes (maker)"] + ([f"- {_j(p)}" for p in pend] or ["- (ninguna)"])
    out.append("")

    sh = await shadow_fn(db)
    shw = await db.shadow_trades.find({"closed_at": {"$gte": since}}, {"_id": 0}).sort("closed_at", -1).to_list(50)
    out += ["# 6. AUDITORÍA DE OPORTUNIDADES DESPERDICIADAS VS PÉRDIDAS EVITADAS (OPERACIONES SOMBRA Y CALIBRADOR)",
            "filter_value > 0 = el filtro ahorró pérdidas · < 0 = dejó escapar ganancias",
            _kv({k: sh.get(k) for k in ("open", "filter_value", "total", "ai")}),
            "## Por tipo", "\n".join(f"- {r['key']}: {_j(r)}" for r in sh.get("by_kind", [])) or "- (sin sombras)",
            "## Por tramo de confianza", "\n".join(f"- {r['key']}: {_j(r)}" for r in sh.get("by_confidence", [])) or "- (sin datos)",
            "## Calibrador de confianza", _kv(await confidence_calibration(db), skip=("levels",)),
            "\n".join(f"- umbral {r['threshold']} %: trades {r['trades']} · WR {r['win_rate']} % · PnL {r['pnl']} · PF {r['profit_factor']}"
                      for r in (await confidence_calibration(db))["levels"]),
            f"## Últimas 50 sombras cerradas ({hours}h) · abiertas ahora: {await db.shadow_positions.count_documents({})}"]
    out += [f"- {str(r.get('closed_at', ''))[:16]} {r.get('symbol')} {str(r.get('side', '')).upper()} · {r.get('kind')} · IA {r.get('ai_confidence')} % · {r.get('reason')} · PnL {_f(r.get('pnl'))}"
            + (f" · regla {r['rule_id']}" if r.get("rule_id") else "") for r in shw] or ["- (ninguna)"]
    out.append("")

    sq = {"created_at": {"$gte": since}}
    dec = {r["_id"]: r["n"] async for r in db.signals.aggregate([{"$match": sq}, {"$group": {"_id": "$ai_decision", "n": {"$sum": 1}}}])}
    exe = {str(r["_id"]): r["n"] async for r in db.signals.aggregate([{"$match": sq}, {"$group": {"_id": "$executed", "n": {"$sum": 1}}}])}
    st2 = await db.signals.find({**sq, "ai_stage": 2}).sort("created_at", -1).to_list(60)
    logs = await db.logs.find({"ts": {"$gte": since}}, {"_id": 0}).sort("ts", 1).to_list(20000)
    disc = Counter()
    for lg in logs:
        stg = _stage(lg.get("level"), lg.get("message", ""))
        if stg:
            disc[(stg, _discard_label(lg.get("message", "")))] += 1
    out += [f"# 7. EMBUDO DE SEÑALES Y CUELLOS DE BOTELLA (ÚLTIMAS {hours}H)",
            "## Señales por decisión IA", _kv(dec), "## Ejecutadas", f"- ejecutadas: {exe.get('True', 0)} · no ejecutadas: {exe.get('False', 0)}",
            "## Últimas 60 señales de Etapa 2"]
    out += [f"- {s.get('created_at', '')[:16]} {s['symbol']} {s['side'].upper()} · {s.get('ai_decision')} · {s.get('ai_confidence')} % vs {s.get('ai_min_confidence')} % · "
            f"{s.get('ai_model')} · {s.get('ai_ms')} ms · ejecutada {s.get('executed')} · nota: {s.get('note') or '-'} · {str(s.get('ai_reasoning') or '')[:300]}" for s in st2] or ["- (ninguna)"]
    out += ["## Motivos de descarte en logs (FASE 0 / FASE 1 / RISK)"]
    out += [f"- [{k[0]}] {k[1]}: {n}" for k, n in sorted(disc.items(), key=lambda x: (x[0][0], -x[1]))] or ["- (sin descartes registrados)"]
    out.append("")

    rules = await ai_rules.list_rules(db)
    out += ["# 8. REGLAS APRENDIDAS Y AUTO-APRENDIZAJE", f"- rules_auto_learn: {getattr(settings, 'rules_auto_learn', None)} · reglas: {len(rules)}"]
    out += [f"- [{'ACTIVA' if r.get('enabled', True) else 'APAGADA'}] {r.get('text')} · hits {r.get('hits', 0)} · misses {r.get('misses', 0)} · "
            f"blocked_wins {r.get('blocked_wins', 0)}/{r.get('blocked_closed', 0)} · blocked_pnl {_f(r.get('blocked_pnl'))}" for r in rules]
    out += ["## Últimos 15 eventos"] + ([f"- {str(e.get('ts') or e.get('created_at') or '')[:16]} {e.get('action')} · {e.get('text', '')[:200]} · {e.get('reason', '')[:200]}"
                                       for e in await ai_rules.events(db, 15)] or ["- (ninguno)"])
    out.append("")

    tail = logs[-600:]
    out += [f"# 9. REGISTRO CRONOLÓGICO DE LOGS (ÚLTIMAS {hours}H, HASTA 600 LÍNEAS · ascendente · {len(logs)} en la ventana)"]
    out += [f"{lg.get('ts', '')[:19].replace('T', ' ')} [{lg.get('level')}] {lg.get('message')}" for lg in tail] or ["(sin logs)"]
    return "\n".join(out) + "\n"


def response(text: str, slug: str, hours: int) -> PlainTextResponse:
    name = f"diagnostico-{slug}-{hours}h-{datetime.now(timezone.utc).strftime('%Y-%m-%d_%H-%M')}.txt"
    return PlainTextResponse(text, media_type="text/plain; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{name}"'})
