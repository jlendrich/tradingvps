"""/api/fx2/v2/* — Hotforex V2 panel: sessions, live state of every pair/setup and the Time Machine runs."""
from fastapi import HTTPException
from bson import ObjectId
from fx.v2 import sessions, setups

V2_KEYS = ("v2_sessions", "v2_target_r", "v2_edge_min", "v2_replays", "v2_or_minutes", "v2_max_trades_day", "v2_trend_filter", "v2_asia_range")


def _run(d: dict, full: bool) -> dict:
    d["id"] = str(d.pop("_id"))
    if not full:
        d.get("mc", {}).pop("bands", None)
        d.get("history", {}).pop("rows", None)
    return d


def register(router, engine):
    @router.get("/v2/state")
    async def v2_state():
        s = await engine.get_settings()
        runs = await engine.db.timemachine.find({}).sort("_id", -1).limit(20).to_list(20)
        return {"sessions": sessions.schedule(), "pairs": engine.v2["pairs"], "updated_at": engine.v2["updated_at"], "setups": setups.SETUPS,
                "settings": {k: getattr(s, k) for k in V2_KEYS}, "trades_today": await engine._v2_trades_today(),
                "runs": [_run(r, i == 0) for i, r in enumerate(runs)]}

    @router.get("/v2/runs/{run_id}")
    async def v2_run(run_id: str):
        try:
            d = await engine.db.timemachine.find_one({"_id": ObjectId(run_id)})
        except Exception:
            d = None
        if not d:
            raise HTTPException(404, "Simulación no encontrada")
        return _run(d, True)
