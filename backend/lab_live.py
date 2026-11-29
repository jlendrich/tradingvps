"""Bybit Lab (1h) REAL mode: its own Bybit connection (a separate sub-account), stored encrypted in the lab's own config, with a paper ⇄ REAL switch."""
import time
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from bybit import BybitClient, BybitError
from config import _enc, _dec, mask, BYBIT_ENVS
from models import BybitTestRequest, ModeRequest, now_iso

ENC = ("bybit_api_key", "bybit_api_secret")


class LabBybitConfig(BaseModel):
    """Same field names as AppConfig so TradingEngine.apply_config works unchanged."""
    model_config = ConfigDict(extra="ignore")
    trading_mode: str = "paper"
    bybit_api_key: str = ""
    bybit_api_secret: str = ""
    bybit_env: str = "mainnet"
    bybit_base_url: str = ""
    bybit_alert_after_sec: int = 180
    bybit_verified_at: Optional[str] = None
    bybit_verified_equity: Optional[float] = None
    live_since: Optional[str] = None


class LabBybitUpdate(BaseModel):
    bybit_api_key: Optional[str] = Field(default=None, max_length=120)
    bybit_api_secret: Optional[str] = Field(default=None, max_length=200)
    bybit_env: Optional[str] = None
    bybit_base_url: Optional[str] = Field(default=None, max_length=200)
    bybit_alert_after_sec: Optional[int] = Field(default=None, ge=10, le=3600)
    clear_bybit: bool = False


class LabBybitStore:
    def __init__(self, db):
        self.db, self.cfg = db, LabBybitConfig()

    async def load(self) -> LabBybitConfig:
        doc = await self.db.config.find_one({"_id": "bybit"}) or {}
        self.cfg = LabBybitConfig.model_validate({k: (_dec(v) if k in ENC else v) for k, v in doc.items()})
        return self.cfg

    async def update(self, patch: dict) -> LabBybitConfig:
        self.cfg = LabBybitConfig.model_validate({**self.cfg.model_dump(), **patch})
        await self.db.config.update_one({"_id": "bybit"}, {"$set": {k: (_enc(v) if k in ENC else v) for k, v in patch.items()}}, upsert=True)
        return self.cfg

    def public(self) -> dict:
        d = self.cfg.model_dump()
        for k in ENC:
            d[k] = mask(d[k])
        return {**d, "bybit_envs": BYBIT_ENVS, "bybit_configured": bool(self.cfg.bybit_api_key and self.cfg.bybit_api_secret)}


def add_live_routes(r: APIRouter, lab):
    """/config, /bybit/test and /mode for a live-capable lab (same contract as the main Bybit bot)."""
    store = lab.live_store

    @r.get("/config")
    async def get_config():
        return store.public()

    @r.put("/config")
    async def put_config(body: LabBybitUpdate):
        patch = {k: (v.strip() if isinstance(v, str) else v) for k, v in body.model_dump(exclude={"clear_bybit"}).items()
                 if v is not None and not (k in ENC and (v == "" or v.startswith("••")))}
        if body.clear_bybit:
            if store.cfg.trading_mode == "live":
                raise HTTPException(409, "Vuelve a modo PAPER antes de borrar las claves de Bybit")
            patch.update(bybit_api_key="", bybit_api_secret="", bybit_verified_at=None, bybit_verified_equity=None)
        if "bybit_env" in patch and patch["bybit_env"] not in BYBIT_ENVS:
            raise HTTPException(422, "Entorno de Bybit inválido")
        if store.cfg.trading_mode == "live" and any(k in patch for k in ("bybit_api_key", "bybit_api_secret", "bybit_env", "bybit_base_url")):
            raise HTTPException(409, "Vuelve a modo PAPER antes de cambiar la conexión de Bybit")
        if any(k in patch for k in ("bybit_api_key", "bybit_api_secret", "bybit_env", "bybit_base_url")):
            patch.update(bybit_verified_at=None, bybit_verified_equity=None)
        if patch:
            await store.update(patch)
            await lab.apply_live()
            await lab.log("INFO", f"Conexión Bybit del laboratorio actualizada: {', '.join(k for k in patch if not k.startswith('bybit_verified'))}")
        return store.public()

    @r.post("/bybit/test")
    async def bybit_test(body: BybitTestRequest = None):
        c = store.cfg
        typed = body and body.api_key and body.api_secret and not body.api_key.startswith("••")
        key, secret = (body.api_key.strip(), body.api_secret.strip()) if typed else (c.bybit_api_key, c.bybit_api_secret)
        if not key or not secret:
            raise HTTPException(400, "Introduce la API key y el secret de Bybit de la subcuenta del laboratorio")
        client = BybitClient(key, secret, body.env if body and body.env else c.bybit_env, body.base_url if body and body.base_url is not None else c.bybit_base_url)
        try:
            t0 = time.time()
            srv = await client.server_time()
            wallet, positions = await client.wallet(), await client.positions()
        except BybitError as e:
            raise HTTPException(424, f"Bybit rechazó la conexión ({e.code}): {e.msg}")
        except Exception as e:
            raise HTTPException(424, f"No se pudo conectar con Bybit: {str(e)[:160]}")
        finally:
            await client.aclose()
        if not typed:
            await store.update({"bybit_verified_at": now_iso(), "bybit_verified_equity": wallet["equity"]})
            await lab.log("INFO", f"Conexión Bybit {client.env} del laboratorio verificada · equidad ${wallet['equity']:,.2f}")
        return {"ok": True, "env": client.env, "base_url": client.base_url, "server_offset_ms": int((srv - t0) * 1000) if srv else None,
                "wallet": wallet, "open_positions": len(positions), "positions": positions, "saved_credentials": not typed}

    @r.get("/exchange")
    async def exchange():
        """REAL panel: sub-account wallet, positions and open orders straight from Bybit + connection health."""
        c = store.cfg
        base = {"mode": c.trading_mode, "env": c.bybit_env, "configured": bool(c.bybit_api_key and c.bybit_api_secret), "verified_at": c.bybit_verified_at,
                "health": lab.broker_health(), "exchange_error": lab.exchange_error if lab.live else None}
        if not (lab.live and lab.broker):
            return {**base, "connected": False}
        try:
            wallet, positions, orders = await lab.broker.wallet(), await lab.broker.positions(), await lab.broker.client.open_orders()
        except Exception as e:
            return {**base, "connected": False, "error": str(e)[:200]}
        return {**base, "connected": True, "wallet": wallet, "positions": positions, "orders": orders, "fetched_at": now_iso()}

    async def checks() -> dict:
        c = store.cfg
        open_pos = await lab.db.positions.count_documents({})
        items = [
            {"key": "keys", "label": "API key y secret de la subcuenta guardados", "ok": bool(c.bybit_api_key and c.bybit_api_secret), "required": True},
            {"key": "verified", "label": f"Conexión verificada con Bybit {c.bybit_env}", "ok": bool(c.bybit_verified_at), "required": True,
             "detail": f"equidad ${c.bybit_verified_equity:,.2f}" if c.bybit_verified_equity is not None else None},
            {"key": "stopped", "label": "Laboratorio detenido", "ok": not lab.running, "required": True},
            {"key": "flat", "label": "Sin posiciones abiertas", "ok": open_pos == 0, "required": True, "detail": f"{open_pos} abiertas" if open_pos else None},
        ]
        return {"mode": c.trading_mode, "env": c.bybit_env, "live_since": c.live_since, "checks": items,
                "can_go_live": all(x["ok"] for x in items if x["required"]), "verified_equity": c.bybit_verified_equity}

    @r.get("/mode")
    async def get_mode():
        return await checks()

    @r.post("/mode")
    async def set_mode(body: ModeRequest):
        if body.mode not in ("paper", "live"):
            raise HTTPException(400, "Modo inválido")
        cur = await checks()
        if body.mode == cur["mode"]:
            return cur
        blocked = [x["label"] for x in cur["checks"] if x["required"] and not x["ok"] and x["key"] in ("stopped", "flat")]
        if blocked:
            raise HTTPException(409, "Antes de cambiar de modo: " + " · ".join(blocked))
        if body.mode == "live":
            if body.confirm.strip().upper() != "REAL":
                raise HTTPException(400, "Escribe REAL para confirmar el cambio a modo real")
            if not cur["can_go_live"]:
                raise HTTPException(409, "Faltan requisitos: " + " · ".join(x["label"] for x in cur["checks"] if x["required"] and not x["ok"]))
            await store.update({"trading_mode": "live", "live_since": now_iso()})
            await lab.apply_live()
            if body.reset_stats:
                await lab.reset_account(store.cfg.bybit_verified_equity or None)
            await lab.log("RISK", f"MODO REAL ACTIVADO · Bybit {store.cfg.bybit_env} (subcuenta del laboratorio) · operará con dinero real al iniciarse")
            await lab.tg(f"🚨 <b>MODO REAL ACTIVADO</b> · Bybit {store.cfg.bybit_env}\nEquidad ${store.cfg.bybit_verified_equity or 0:,.2f}. El laboratorio operará con dinero real cuando lo inicies.", "orders")
        else:
            await store.update({"trading_mode": "paper", "live_since": None})
            await lab.apply_live()
            if body.reset_stats:
                await lab.reset_account()
            await lab.log("INFO", "Vuelta a modo PAPER · simulación con precios reales")
            await lab.tg("📄 <b>Vuelta a modo PAPER</b> · simulación con precios reales", "orders")
        return await checks()
