"""Bybit lot specs for PAPER (instruments.py): public V5 load + Mongo snapshot, clean fallback on HTTP 403, Decimal rounding and safe partial skip."""
import asyncio

import httpx
import pytest

import backtest
import bot_export
import instruments
import risk
from models import AVAILABLE_SYMBOLS


def _row(symbol, step, min_qty, max_qty, notional="5", tick="0.0001"):
    """One instrument exactly as GET /v5/market/instruments-info?category=linear returns it."""
    return {"symbol": symbol, "contractType": "LinearPerpetual", "status": "Trading", "baseCoin": symbol[:-4], "quoteCoin": "USDT", "launchTime": "1700000000000",
            "deliveryTime": "0", "deliveryFeeRate": "", "priceScale": "4", "leverageFilter": {"minLeverage": "1", "maxLeverage": "50.00", "leverageStep": "0.01"},
            "priceFilter": {"minPrice": tick, "maxPrice": "1999.9998", "tickSize": tick},
            "lotSizeFilter": {"maxOrderQty": max_qty, "minOrderQty": min_qty, "qtyStep": step, "postOnlyMaxOrderQty": max_qty, "maxMktOrderQty": max_qty,
                              **({"minNotionalValue": notional} if notional else {})},
            "unifiedMarginTrade": True, "fundingInterval": 480, "settleCoin": "USDT", "copyTrading": "both", "upperFundingRate": "0.005", "lowerFundingRate": "-0.005"}


ROWS = [_row("ENAUSDT", "1", "1", "1800000"), _row("UNIUSDT", "0.1", "0.1", "60000", tick="0.001"), _row("ZECUSDT", "0.01", "0.01", "6000", tick="0.01"),
        _row("HYPEUSDT", "0.01", "0.01", "30000", tick="0.001"), _row("ONDOUSDT", "1", "1", "900000", notional=None),
        _row("BTCUSDT", "0.001", "0.001", "1190", tick="0.1"), _row("FOOUSDT", "5", "5", "100"), _row("BARUSDT", "5", "5", "100")]


def _payload(rows, cursor=""):
    return {"retCode": 0, "retMsg": "OK", "result": {"category": "linear", "list": rows, "nextPageCursor": cursor}, "retExtInfo": {}, "time": 1765000000000}


class _Col:
    def __init__(self, doc=None, values=()):
        self.doc, self.values, self.saved = doc, list(values), None

    async def find_one(self, *a, **k):
        return self.doc

    async def distinct(self, key):
        return self.values

    async def update_one(self, q, u, upsert=False):
        self.saved = {**q, **u["$set"]}
        self.doc = self.saved


class _DB(dict):
    def __getattr__(self, k):
        return self.setdefault(k, _Col())

    __getitem__ = __getattr__


@pytest.fixture(autouse=True)
def clean_specs(monkeypatch):
    monkeypatch.setattr(instruments, "SPECS", {})
    monkeypatch.setattr(instruments, "STATE", {"source": instruments.STATIC, "updated_at": None})


def _mock_httpx(monkeypatch, handler):
    calls = []
    real = httpx.AsyncClient

    def wrapped(request):
        calls.append(str(request.url))
        return handler(request)
    monkeypatch.setattr(instruments.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(wrapped), **kw))
    return calls


def test_load_from_public_api_saves_snapshot(monkeypatch):
    def handler(req):  # two pages: the loader follows nextPageCursor
        return httpx.Response(200, json=_payload(ROWS[4:]) if req.url.params.get("cursor") == "p2" else _payload(ROWS[:4], "p2"))
    calls = _mock_httpx(monkeypatch, handler)
    db = _DB(settings=_Col({"symbols": ["BTCUSDT"], "ema_test_symbols": ["BARUSDT"]}))  # BARUSDT: active in a bot although not in AVAILABLE_SYMBOLS
    state = asyncio.run(instruments.refresh(db, "", risk.LOT_SIZES))
    assert state["source"] == "bybit_v5_public" and state["updated_at"]
    assert len(calls) == 2 and calls[0].startswith("https://api.bybit.com/v5/market/instruments-info") and "category=linear" in calls[0] and "limit=1000" in calls[0]
    assert set(instruments.SPECS) == {"ENAUSDT", "UNIUSDT", "ZECUSDT", "HYPEUSDT", "ONDOUSDT", "BTCUSDT", "BARUSDT"}  # FOOUSDT (not tradable here) is not kept in memory
    assert instruments.SPECS["ENAUSDT"] == {"qty_step": 1.0, "min_qty": 1.0, "max_qty": 1800000.0, "min_notional": 5.0, "tick_size": 0.0001, "source": "bybit_v5_public"}
    assert instruments.SPECS["ONDOUSDT"]["min_notional"] == 5.0  # Bybit sent no minNotionalValue
    assert instruments.SPECS["UNIUSDT"]["qty_step"] == 0.1 and instruments.SPECS["ZECUSDT"]["min_qty"] == 0.01 and instruments.SPECS["HYPEUSDT"]["tick_size"] == 0.001
    saved = db["meta"].saved
    assert saved["_id"] == "bybit_instruments_linear" and saved["source"] == "bybit_v5_public" and saved["updated_at"] == state["updated_at"]
    assert set(saved["specs"]) == set(instruments.SPECS) and "source" not in saved["specs"]["ENAUSDT"]
    assert risk.lot_spec("HYPEUSDT")["source"] == "bybit_v5_public" and risk.lot_spec("SOLUSDT")["source"] == "static_fallback"  # not sent by Bybit → static table


def test_base_url_order_and_second_host(monkeypatch):
    calls = _mock_httpx(monkeypatch, lambda req: httpx.Response(200, json=_payload(ROWS)) if req.url.host == "api.bytick.com" else httpx.Response(403, text="<html>blocked</html>"))
    asyncio.run(instruments.refresh(_DB(), "https://proxy.example.com", risk.LOT_SIZES))
    assert [c.split("/v5")[0] for c in calls] == ["https://proxy.example.com", "https://api.bybit.com", "https://api.bytick.com"]
    assert instruments.STATE["source"] == "bybit_v5_public" and "ENAUSDT" in instruments.SPECS


def test_http_403_falls_back_to_mongo_snapshot(monkeypatch, caplog):
    _mock_httpx(monkeypatch, lambda req: httpx.Response(403, text="<html>The Amazon CloudFront distribution is configured to block access from your country.</html>"))
    snap = {"_id": "bybit_instruments_linear", "source": "bybit_v5_public", "updated_at": "2026-12-01T00:00:00+00:00",
            "specs": {"ENAUSDT": {"qty_step": 1.0, "min_qty": 1.0, "max_qty": 1800000.0, "min_notional": 5.0, "tick_size": 0.0001}}}
    db = _DB(meta=_Col(snap))
    with caplog.at_level("INFO", logger="instruments"):
        state = asyncio.run(instruments.refresh(db, "", risk.LOT_SIZES))
    assert state == {"source": "mongo_cache", "updated_at": "2026-12-01T00:00:00+00:00"} and db["meta"].saved is None  # the snapshot is not rewritten
    assert risk.lot_spec("ENAUSDT")["source"] == "mongo_cache" and risk.lot_qty("ENAUSDT", 12.7) == 12.0
    lines = [r.getMessage() for r in caplog.records if r.levelname in ("INFO", "WARNING", "ERROR")]
    assert len(lines) == 1 and "mongo_cache: 1" in lines[0] and "bybit_v5_public: 0" in lines[0] and f"static_fallback: {len(AVAILABLE_SYMBOLS) - 1}" in lines[0]


def test_http_403_without_snapshot_uses_static_table(monkeypatch, caplog):
    _mock_httpx(monkeypatch, lambda req: httpx.Response(403, text="blocked"))
    with caplog.at_level("INFO", logger="instruments"):
        state = asyncio.run(instruments.refresh(_DB(), "", risk.LOT_SIZES))
    assert state == {"source": "static_fallback", "updated_at": None} and instruments.SPECS == {}
    assert risk.lot_spec("SUIUSDT") == {"qty_step": 10, "min_qty": 10, "min_notional": 5.0, "source": "static_fallback"}
    assert risk.lot_spec("HYPEUSDT")["qty_step"] == 0.001  # no verified value: the previous default, nothing invented
    assert len([r for r in caplog.records if r.levelname in ("INFO", "WARNING", "ERROR")]) == 1


def test_bad_payload_and_network_error_never_raise(monkeypatch):
    def boom(req):
        raise httpx.ConnectError("no route")
    _mock_httpx(monkeypatch, boom)
    assert asyncio.run(instruments.refresh(_DB(), "", risk.LOT_SIZES))["source"] == "static_fallback"
    _mock_httpx(monkeypatch, lambda req: httpx.Response(200, json={"retCode": 10001, "retMsg": "params error", "result": {}}))
    assert asyncio.run(instruments.refresh(_DB(), "", risk.LOT_SIZES))["source"] == "static_fallback"


def test_failed_refresh_keeps_live_specs_in_memory(monkeypatch):
    _mock_httpx(monkeypatch, lambda req: httpx.Response(200, json=_payload(ROWS)))
    db = _DB()
    asyncio.run(instruments.refresh(db, "", risk.LOT_SIZES))
    _mock_httpx(monkeypatch, lambda req: httpx.Response(403, text="blocked"))
    state = asyncio.run(instruments.refresh(db, "", risk.LOT_SIZES))
    assert state["source"] == "bybit_v5_public" and risk.lot_spec("ZECUSDT")["source"] == "bybit_v5_public"


def _live(specs):
    instruments.SPECS.update({s: {**v, "source": "bybit_v5_public"} for s, v in instruments.parse(ROWS, set(specs)).items()})


def test_decimal_rounding_down_on_entry():
    assert instruments.floor_step(0.1 + 0.2, 0.1) == 0.3  # 0.30000000000000004 → 0.3, no float residue
    assert instruments.floor_step(1.15, 0.1) == 1.1 and instruments.floor_step(57.999, 1) == 57.0 and instruments.floor_step(0.29, 0.01) == 0.29
    _live(["UNIUSDT", "ENAUSDT", "HYPEUSDT"])
    assert risk.lot_qty("UNIUSDT", 0.1 * 3) == 0.3 and risk.lot_qty("UNIUSDT", 12.39) == 12.3 and risk.lot_qty("ENAUSDT", 0.9) == 0.0  # under min_qty
    # 1 % of 1000 = 10 USDT of risk over a 0.03 stop → 333.33 ENA → 333 (step 1)
    qty, margin = risk.position_size(1000, 1000, 1.0, 0.5, 0.47, 5, "ENAUSDT")
    assert qty == 333.0 and margin == pytest.approx(333 * 0.5 / 5)
    qty, _ = risk.position_size(1000, 1000, 1.0, 25.0, 24.3, 5, "HYPEUSDT")
    assert qty == 14.28  # 14.2857… → step 0.01, exact
    assert str(qty) == "14.28"


def test_entry_validates_min_qty_and_min_notional():
    _live(["ENAUSDT"])
    instruments.SPECS["ENAUSDT"]["min_notional"] = 20.0
    assert risk.position_size(100, 100, 1.0, 0.5, 0.4, 5, "ENAUSDT") == (0.0, 0.0)  # 10 ENA × 0.5 = 5 USDT < 20
    assert risk.position_size(1000, 1000, 1.0, 0.5, 0.4, 5, "ENAUSDT")[0] == 100.0  # 50 USDT ≥ 20
    assert risk.position_size(10, 10, 1.0, 0.5, 0.2, 5, "ENAUSDT") == (0.0, 0.0)  # 0.33 ENA < min_qty 1
    assert backtest._fixed_qty(0.5, 1000, 5, "ENAUSDT", 15) == 0.0 and backtest._fixed_qty(0.5, 1000, 5, "ENAUSDT", 100) == 200.0  # Cripto Bot 2 fixed size


def test_partial_skipped_when_min_lot_cannot_split():
    _live(["ENAUSDT", "ZECUSDT", "UNIUSDT"])
    assert risk.partial_qty("ENAUSDT", 1, 50) == 0.0  # 0.5 → 0: the part is under min_qty
    assert risk.partial_qty("ENAUSDT", 3, 80) == 2.0 and risk.partial_qty("ENAUSDT", 3, 50) == 1.0
    assert risk.partial_qty("ZECUSDT", 0.01, 50) == 0.0 and risk.partial_qty("ZECUSDT", 0.03, 50) == 0.01
    assert risk.partial_qty("UNIUSDT", 0.1, 90) == 0.0  # remainder would be under min_qty
    assert risk.partial_qty("UNIUSDT", 0.7, 50) == 0.3 and round(0.7 - risk.partial_qty("UNIUSDT", 0.7, 50), 8) == 0.4
    assert risk.partial_qty("ENAUSDT", 3, 50, lot=(0.1, 0.1)) == 1.5  # REAL: the lot read from the exchange always wins


def test_export_all_instrument_specs():
    from types import SimpleNamespace
    _live(["ENAUSDT", "HYPEUSDT"])
    instruments.STATE.update(source="bybit_v5_public", updated_at="2026-12-06T12:00:00+00:00")
    engine = SimpleNamespace(db=_DB(positions=_Col(values=["BTCUSDT"])))
    settings = SimpleNamespace(symbols=["ENAUSDT"], ema_test_symbols=["ENAUSDT", "HYPEUSDT"], ema_test_enabled=True)
    out = asyncio.run(bot_export._instrument_specs(engine, settings))
    assert out["source"] == "bybit_v5_public" and out["updated_at"] == "2026-12-06T12:00:00+00:00" and list(out["active_symbols"]) == ["ENAUSDT", "HYPEUSDT", "BTCUSDT"]
    assert out["active_symbols"]["ENAUSDT"] == {"qty_step": 1.0, "min_qty": 1.0, "min_notional": 5.0, "source": "bybit_v5_public"}
    assert out["active_symbols"]["BTCUSDT"] == {"qty_step": 0.001, "min_qty": 0.001, "min_notional": 5.0, "source": "static_fallback"}
