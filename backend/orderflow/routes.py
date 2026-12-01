"""/api/of/* — Order Flow AI bot (paper + REAL on its own Bybit sub-account)."""
import time
from typing import Literal, Optional
from bson import ObjectId
from fastapi import HTTPException
from pydantic import BaseModel, Field
from deps import protected_router
from orderflow import context
from orderflow.engine import clean, iso
from orderflow.live import has_keys, keys
from bybit import BybitClient

SORT_DESC = -1


class OfResetRequest(BaseModel):
    initial: float = Field(ge=100, le=1_000_000)


class OfLiveTest(BaseModel):
    env: Literal["mainnet", "demo", "testnet"] = "mainnet"
    base_url: str = Field(default="", max_length=200, pattern=r"^(https?://\S+)?$")


class OfModeRequest(BaseModel):
    mode: Literal["paper", "live"]
    confirm: str = ""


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
        return {"running": st["settings"]["running"], "equity": a["equity"], "mode": st["live"]["mode"],
                "total_return_pct": round((a["equity"] / a["initial"] - 1) * 100, 2) if a.get("equity") and a.get("initial") else 0.0,
                "open_positions": len(st["positions"])}

    @r.put("/of/settings")
    async def of_settings(body: OfSettingsUpdate):
        patch = body.model_dump(exclude_none=True)
        s = await bot.settings()
        live = s.get("mode") == "live"
        if patch.get("running") and live and not (has_keys() and s.get("live_verified_at")):
            raise HTTPException(409, "En modo REAL hace falta verificar la conexión con la subcuenta antes de iniciar")
        if patch:
            await bot.db.of_settings.update_one({"_id": "main"}, {"$set": patch})
            if "running" in patch:
                await bot.log("INFO", (f"Bot iniciado ({'REAL · Bybit' if live else 'paper'})") if patch["running"] else "Bot detenido")
        return (await bot.state())["settings"]

    @r.post("/of/live/test")
    async def of_live_test(body: OfLiveTest):
        if not has_keys():
            raise HTTPException(424, "Faltan las claves API de la subcuenta (BYBIT_OF_API_KEY / BYBIT_OF_API_SECRET)")
        c = BybitClient(*keys(), body.env, body.base_url)
        try:
            w = await c.wallet()
        except Exception as e:
            await bot.db.of_settings.update_one({"_id": "main"}, {"$set": {"live_verified_at": None, "live_verified_equity": None}})
            raise HTTPException(424, f"Bybit no respondió: {str(e)[:200]}")
        finally:
            await c.aclose()
        await bot.db.of_settings.update_one({"_id": "main"}, {"$set": {"live_env": body.env, "live_base_url": body.base_url,
                                                                        "live_verified_at": iso(), "live_verified_equity": w["equity"]}})
        await bot.log("INFO", f"Subcuenta Bybit verificada ({body.env}) · equidad {w['equity']:,.2f} USDT")
        return {"ok": True, "wallet": w}

    @r.get("/of/mode")
    async def of_mode():
        return await bot.live_status(await bot.settings())

    @r.post("/of/mode")
    async def of_set_mode(body: OfModeRequest):
        s = await bot.settings()
        st = await bot.live_status(s)
        if body.mode == s.get("mode", "paper"):
            return st
        if body.mode == "live":
            if body.confirm.strip().upper() != "REAL":
                raise HTTPException(400, "Escribe REAL para confirmar")
            if not st["can_go_live"]:
                raise HTTPException(409, "Faltan requisitos: " + ", ".join(c["label"] for c in st["checks"] if not c["ok"]))
            await bot.db.of_settings.update_one({"_id": "main"}, {"$set": {"mode": "live", "live_since": iso(), "live_initial": s.get("live_verified_equity")}})
            await bot.log("INFO", f"Modo REAL activado · subcuenta Bybit ({s.get('live_env')})")
        else:
            if not st["can_go_paper"]:
                raise HTTPException(409, "Detén el bot y cierra las posiciones y órdenes reales antes de volver a paper")
            await bot.db.of_settings.update_one({"_id": "main"}, {"$set": {"mode": "paper"}})
            await bot.log("INFO", "Vuelta a paper")
        return await bot.live_status(await bot.settings())

    @r.post("/of/reset")
    async def of_reset(body: OfResetRequest):
        if (await bot.settings()).get("mode") == "live":
            raise HTTPException(409, "La cuenta paper solo se reinicia en modo paper")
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
