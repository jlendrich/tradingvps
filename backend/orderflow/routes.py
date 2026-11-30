"""/api/of/* — Order Flow AI bot (paper)."""
import time
from typing import Optional
from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, Field
from deps import protected_router
from orderflow import context
from orderflow.engine import clean

SORT_DESC = -1


class OfResetRequest(BaseModel):
    initial: float = Field(ge=100, le=1_000_000)


class OfSettingsUpdate(BaseModel):
    running: Optional[bool] = None
    risk_pct: Optional[float] = Field(default=None, ge=0.1, le=3.0)
    min_confidence: Optional[int] = Field(default=None, ge=0, le=100)
    max_positions: Optional[int] = Field(default=None, ge=1, le=4)
    order_ttl_bars: Optional[int] = Field(default=None, ge=1, le=8)


def build_router(bot):
    r = protected_router()

    @r.get("/of/state")
    async def of_state():
        return await bot.state()

    @r.get("/of/overview")
    async def of_overview():
        st = await bot.state()
        a = st["account"]
        return {"running": st["settings"]["running"], "equity": a["equity"], "total_return_pct": round((a["equity"] / a["initial"] - 1) * 100, 2),
                "open_positions": len(st["positions"])}

    @r.put("/of/settings")
    async def of_settings(body: OfSettingsUpdate):
        patch = body.model_dump(exclude_none=True)
        if patch:
            await bot.db.of_settings.update_one({"_id": "main"}, {"$set": patch})
            if "running" in patch:
                await bot.log("INFO", "Bot iniciado (paper)" if patch["running"] else "Bot detenido")
        return (await bot.state())["settings"]

    @r.post("/of/reset")
    async def of_reset(body: OfResetRequest):
        acc = await bot.reset(round(body.initial, 2))
        return clean(acc)

    @r.get("/of/signals")
    async def of_signals(limit: int = 30):
        rows = await bot.db.of_signals.find({"archived": {"$ne": True}}, {"context.gamma.strikes": 0, "context.cot.weeks": 0}).sort("_id", SORT_DESC).limit(min(limit, 100)).to_list(100)
        return [clean(x) for x in rows]

    @r.get("/of/signals/{sid}")
    async def of_signal(sid: str):
        try:
            d = await bot.db.of_signals.find_one({"_id": ObjectId(sid)})
        except Exception:
            d = None
        if not d:
            raise HTTPException(404, "Señal no encontrada")
        return clean(d)

    @r.get("/of/trades")
    async def of_trades(limit: int = 100):
        return [clean(x) for x in await bot.db.of_trades.find({"archived": {"$ne": True}}).sort("_id", SORT_DESC).limit(min(limit, 500)).to_list(500)]

    @r.get("/of/logs")
    async def of_logs(limit: int = 60):
        return [clean(x) for x in await bot.db.of_logs.find().sort("_id", SORT_DESC).limit(min(limit, 200)).to_list(200)]

    @r.post("/of/positions/{pid}/close")
    async def of_close(pid: str):
        try:
            ok = await bot.close_manual(pid)
        except Exception:
            ok = False
        if not ok:
            raise HTTPException(404, "Posición no encontrada")
        return {"ok": True}

    @r.post("/of/revalidate")
    async def of_revalidate():
        if bot.revalidating:
            raise HTTPException(409, "El walk-forward ya está en marcha")
        import asyncio
        bot.revalidating = True
        asyncio.create_task(bot.revalidate(force=True))
        return {"started": True}

    @r.get("/of/context/{symbol}")
    async def of_context(symbol: str):
        st = bot.feed.state.get(symbol.upper())
        if not st:
            raise HTTPException(404, "Par no operado por el bot")
        ctx = await context.full(st.sym, st)
        ctx["heatmap"] = list(st.heat)[-120:]
        ctx["tape"] = list(st.tape)[:30]
        b = st.frame(time.time() // 60 * 60)
        ctx["bars"] = [{"t": int(t), "o": x.o, "h": x.h, "l": x.l, "c": x.c, "delta": round(x.delta, 2), "cvd": round(x.cvd_d, 2), "vwap": None if x.vwap != x.vwap else round(x.vwap, 4),
                        "stb": int(x.stb), "sts": int(x.sts)} for t, x in b.tail(48).iterrows()] if len(b) else []
        last = b.iloc[-1] if len(b) else None
        ctx["profile"] = {"poc": last.poc, "vah": last.vah, "val": last.val} if last is not None and last.poc == last.poc else None
        return ctx

    return r
