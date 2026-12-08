"""Iter141 — risk per trade = N% of the account CAPITAL (balance), never of the floating equity.
Bybit (paper / REAL live_size / maker / funnel shadows / maker NO_EJECUTADA shadow) and HotForex + Pepperstone
(paper / REAL / min-lot rejection / FX shadows). Every fake account has balance != equity. Run with `-n 0`."""
import os
import uuid
import pytest
import pytest_asyncio
from motor.motor_asyncio import AsyncIOMotorClient

import engine as crypto
import maker
import risk as crisk
from fx import risk as fxrisk
from fx import shadow as fxshadow
from fx.engine import FxEngine
from fx.broker import HFM, PEPPERSTONE
from models import Settings
from fx.models import FxSettings


def _sig(strategy="ai_funnel", side="long", price=100.0, sl=98.0, tp=104.0, atr=1.0):
    return {"side": side, "strategy": strategy, "price": price, "sl": sl, "tp": tp, "atr": atr, "score": 0, "reasons": [],
            "indicators": {"atr": atr}, "key_ts": 1, "tp_mode": "fixed"}


FX_BUY = dict(price=1.1, sl=1.095, tp=1.11, atr=0.002)


@pytest_asyncio.fixture
async def db():
    client = AsyncIOMotorClient(os.environ["MONGO_URL"], serverSelectionTimeoutMS=1500)
    try:
        await client.admin.command("ping")
    except Exception:
        pytest.skip("MongoDB no disponible")
    name = f"pytest_iter141_{uuid.uuid4().hex[:8]}"
    yield client[name]
    await client.drop_database(name)


async def _noop(*a, **k):
    return None


class Logs:
    def __init__(self):
        self.lines = []

    async def __call__(self, level, msg, *a, **k):
        self.lines.append((level, msg))


# ======================= Bybit =======================
@pytest_asyncio.fixture
async def bybit(db):
    eng = crypto.TradingEngine(db)
    eng.tg = _noop
    await eng._new_account(10_000.0)
    eng.market.tickers = {"BTCUSDT": {"price": 100.0}, "ETHUSDT": {"price": 100.0}}
    return eng


class TestBybitPaper:
    @pytest.mark.asyncio
    async def test_size_follows_balance_with_a_losing_open_position(self, bybit, db):
        s = Settings(max_positions=5, risk_per_trade=1.0)
        assert await bybit.open_position("ETHUSDT", _sig(), s, None)
        await db.positions.update_one({"symbol": "ETHUSDT"}, {"$set": {"unrealized_pnl": -3000.0}})
        acc = await bybit.account_summary()
        assert acc["equity"] < acc["balance"] - 2900   # equity well below the capital
        logs = Logs()
        bybit.log = logs
        pos = await bybit.open_position("BTCUSDT", _sig(), s, None)
        assert pos
        entry, sl = pos.entry_price, pos.sl
        expected = crisk.lot_qty("BTCUSDT", acc["balance"] * 0.01 / (abs(entry - sl) + crisk.stop_cost(entry, sl)))
        on_equity = crisk.lot_qty("BTCUSDT", acc["equity"] * 0.01 / (abs(entry - sl) + crisk.stop_cost(entry, sl)))
        assert pos.qty == pytest.approx(expected) and pos.qty != pytest.approx(on_equity)
        risk_lines = [m for lv, m in logs.lines if lv == "RISK" and "BTCUSDT: tamaño" in m]
        assert risk_lines and "del capital" in risk_lines[-1] and f"{acc['balance']:.2f}" in risk_lines[-1]
        assert "= 1.00% del capital" in risk_lines[-1] or "= 0.99% del capital" in risk_lines[-1]


class FakeBybitClient:
    async def instrument(self, symbol):
        return {"min_notional": 5}


class FakeBybitBroker:
    def __init__(self, balance=10_000.0, equity=6_000.0, available=9_000.0):
        self.w = {"wallet_balance": balance, "equity": equity, "available": available, "unrealised": equity - balance}
        self.client = FakeBybitClient()
        self.opens, self.limits = [], []

    async def wallet(self, max_age=10):
        return self.w

    async def lot(self, symbol):
        return (0.001, 0.001)

    async def open(self, symbol, side, qty, sl, tp, leverage):
        self.opens.append(qty)
        return {"order_id": "o1", "link_id": "l1", "qty": qty, "entry": 100.0, "fee": 0.1, "filled": True}

    async def open_limit(self, symbol, side, qty, px, sl, tp, leverage):
        self.limits.append(qty)
        return {"order_id": "m1", "link_id": "ml1", "qty": qty}


def _bybit_expected(cap, entry, sl, pct=1.0):
    return crisk.lot_qty(None, cap * pct / 100 / (abs(entry - sl) + crisk.stop_cost(entry, sl)), (0.001, 0.001))


class TestBybitReal:
    @pytest.mark.asyncio
    async def test_live_size_uses_wallet_balance_and_returns_capital(self, bybit):
        bybit.live, bybit.broker = True, FakeBybitBroker()
        size = await bybit.live_size("BTCUSDT", 100.0, 98.0, 1.0, 5)
        assert set(size) == {"qty", "margin", "capital"} and size["capital"] == 10_000.0
        assert size["qty"] == pytest.approx(_bybit_expected(10_000.0, 100.0, 98.0))
        assert size["qty"] != pytest.approx(_bybit_expected(6_000.0, 100.0, 98.0))

    @pytest.mark.asyncio
    async def test_real_open_sends_balance_sized_order_and_logs_capital(self, bybit, db):
        bybit.live, bybit.broker = True, FakeBybitBroker()
        logs = Logs()
        bybit.log = logs
        pos = await bybit.open_position("BTCUSDT", _sig(), Settings(risk_per_trade=1.0), None)
        assert pos and pos.live
        entry = 100.0 * (1 + crisk.SLIPPAGE)
        sl = entry - 2.0
        assert bybit.broker.opens == [pytest.approx(_bybit_expected(10_000.0, entry, sl))]
        line = [m for lv, m in logs.lines if lv == "RISK" and "tamaño" in m][-1]
        assert "del capital 10000.00" in line

    @pytest.mark.asyncio
    async def test_maker_limit_order_sized_on_balance(self, bybit, db):
        bybit.live, bybit.broker = True, FakeBybitBroker()
        bybit.log = _noop
        sig = _sig()
        r = await db.signals.insert_one({"symbol": "BTCUSDT"})
        doc = await maker.queue_entry(bybit, "BTCUSDT", sig, Settings(risk_per_trade=1.0), str(r.inserted_id), 1.0, "-", "short", "15m")
        assert doc
        px = doc["limit_price"]
        assert bybit.broker.limits[0] == pytest.approx(_bybit_expected(10_000.0, px, doc["sl"]))


class TestBybitShadows:
    @pytest.mark.asyncio
    async def test_funnel_shadow_uses_balance(self, bybit, db):
        acc = {"balance": 10_000.0, "equity": 5_000.0, "available": 4_000.0}
        await bybit.funnel_shadow("sig1", "BTCUSDT", _sig(), Settings(risk_per_trade=1.0), "RECHAZADA", acc, 40)
        d = await db.shadow_positions.find_one({})
        assert d
        entry, sl = d["entry_price"], d["sl"]
        exp_bal = crisk.lot_qty("BTCUSDT", 10_000.0 * 0.01 / (abs(entry - sl) + crisk.stop_cost(entry, sl)))
        assert d["qty"] == pytest.approx(exp_bal)

    @pytest.mark.asyncio
    async def test_maker_no_ejecutada_shadow_uses_balance(self, bybit, db, monkeypatch):
        async def no_open(*a, **k):
            return None

        async def summary():
            return {"balance": 10_000.0, "equity": 5_000.0, "available": 4_000.0}
        monkeypatch.setattr(bybit, "open_position", no_open)
        async def settings():
            return Settings(risk_per_trade=1.0)
        monkeypatch.setattr(bybit, "account_summary", summary)
        monkeypatch.setattr(bybit, "get_settings", settings)
        bybit.log = _noop
        r = await db.pending_entries.insert_one({"symbol": "BTCUSDT", "sig": _sig(), "signal_id": "s1", "risk_factor": 1.0, "risk_reason": "-", "horizon": "short"})
        d = await db.pending_entries.find_one({"_id": r.inserted_id})
        assert await maker._finish(bybit, d) is None
        sh = await db.shadow_positions.find_one({"kind": "NO_EJECUTADA"})
        assert sh
        entry, sl = sh["entry_price"], sh["sl"]
        risk_pct = (await bybit.get_settings()).risk_per_trade
        exp_bal = crisk.lot_qty("BTCUSDT", 10_000.0 * risk_pct / 100 / (abs(entry - sl) + crisk.stop_cost(entry, sl)))
        assert sh["qty"] == pytest.approx(exp_bal)


# ======================= HotForex / Pepperstone =======================
TICKS = {"EURUSD": {"price": 1.1, "bid": 1.1, "ask": 1.1001, "spread": 0.0001}, "GBPUSD": {"price": 1.3, "bid": 1.3, "ask": 1.3001, "spread": 0.0001}}


async def _fx(db, profile):
    eng = FxEngine(db, profile)
    eng.tg = _noop
    await eng._new_account(10_000.0)
    eng.market.tickers = {k: dict(v) for k, v in TICKS.items()}
    return eng


def _fx_expected(eng, cap, avail, entry, sl, pct=1.0, lev=30, lot=None, min_lot_max_risk=1.0):
    return fxrisk.position_size(cap, avail, pct, entry, sl, lev, "EURUSD", eng.market.tickers, min_lot_max_risk, lot, costs=eng.costs)


@pytest.mark.parametrize("profile", [HFM, PEPPERSTONE])
class TestFxPaper:
    @pytest.mark.asyncio
    async def test_size_follows_balance_with_a_losing_open_position(self, db, profile):
        eng = await _fx(db, profile)
        s = FxSettings(max_positions=5, risk_per_trade=1.0)
        pos, why = await eng.open_position("GBPUSD", _sig(price=1.3, sl=1.295, tp=1.31, atr=0.002), s, None)
        assert pos, why
        await eng.db.positions.update_one({"symbol": "GBPUSD"}, {"$set": {"unrealized_pnl": -4000.0}})
        acc = await eng.account_summary()
        assert acc["equity"] < acc["balance"] - 3900
        logs = Logs()
        eng.log = logs
        pos, why = await eng.open_position("EURUSD", _sig(**FX_BUY), s, None)
        assert pos, why
        exp = _fx_expected(eng, acc["balance"], acc["available"], pos.entry_price, pos.sl, lev=s.leverage, min_lot_max_risk=s.min_lot_max_risk)
        on_eq = _fx_expected(eng, acc["equity"], acc["available"], pos.entry_price, pos.sl, lev=s.leverage, min_lot_max_risk=s.min_lot_max_risk)
        assert pos.qty == pytest.approx(exp[0]) and pos.qty != pytest.approx(on_eq[0])
        line = [m for lv, m in logs.lines if lv == "RISK" and "EURUSD: tamaño" in m][-1]
        assert f"capital {acc['balance']:.2f}" in line

    @pytest.mark.asyncio
    async def test_min_lot_rejection_quotes_risk_on_balance(self, db, profile, monkeypatch):
        eng = await _fx(db, profile)
        logs = Logs()
        eng.log = logs

        async def summary():
            return {"balance": 200.0, "equity": 100.0, "available": 200.0}
        monkeypatch.setattr(eng, "account_summary", summary)
        s = FxSettings(risk_per_trade=0.1, min_lot_max_risk=0.1)
        pos, why = await eng.open_position("EURUSD", _sig(**FX_BUY), s, None)
        assert pos is None and "lote mínimo" in why
        entry = eng.market.tickers["EURUSD"]["price"]
        need_bal = fxrisk.min_lot_risk_pct(200.0, entry, entry - 0.005, "EURUSD", eng.market.tickers)
        assert f"arriesga el {need_bal}% del capital" in why


class FakeFxBroker:
    def __init__(self, balance=10_000.0, equity=5_000.0, available=9_000.0):
        self.i = {"balance": balance, "equity": equity, "available": available, "unrealised": equity - balance, "margin": 0.0, "leverage": 30, "trade_allowed": True}
        self.opens = []

    async def info(self, max_age=10):
        return self.i

    async def lot(self, symbol):
        return {"min": 0.01, "step": 0.01, "max": 50.0}

    async def open(self, symbol, side, lots, sl, tp):
        self.opens.append(lots)
        return {"entry": 1.1, "lots": lots, "commission": 0.0, "sl": sl, "tp": tp, "position_id": "p1", "link_id": "l1", "filled": True}


@pytest.mark.parametrize("profile", [HFM, PEPPERSTONE])
class TestFxReal:
    @pytest.mark.asyncio
    async def test_real_size_uses_broker_balance(self, db, profile):
        eng = await _fx(db, profile)
        eng.live, eng.broker = True, FakeFxBroker()
        logs = Logs()
        eng.log = logs
        s = FxSettings(risk_per_trade=1.0)
        pos, why = await eng.open_position("EURUSD", _sig(**FX_BUY), s, None)
        assert pos, why
        lot = {"min": 0.01, "step": 0.01, "max": 50.0}
        entry = eng.market.tickers["EURUSD"]["price"]
        exp = _fx_expected(eng, 10_000.0, 9_000.0, entry, entry - 0.005, lev=30, lot=lot, min_lot_max_risk=s.min_lot_max_risk)
        on_eq = _fx_expected(eng, 5_000.0, 9_000.0, entry, entry - 0.005, lev=30, lot=lot, min_lot_max_risk=s.min_lot_max_risk)
        assert eng.broker.opens == [pytest.approx(exp[0])] and exp[0] != pytest.approx(on_eq[0])
        line = [m for lv, m in logs.lines if lv == "RISK" and "EURUSD: tamaño" in m][-1]
        assert "capital 10000.00" in line

    @pytest.mark.asyncio
    async def test_real_min_lot_rejection_on_balance(self, db, profile):
        eng = await _fx(db, profile)
        eng.live, eng.broker = True, FakeFxBroker(balance=200.0, equity=100.0, available=200.0)
        eng.log = _noop
        pos, why = await eng.open_position("EURUSD", _sig(**FX_BUY), FxSettings(risk_per_trade=0.1, min_lot_max_risk=0.1), None)
        assert pos is None
        entry = eng.market.tickers["EURUSD"]["price"]
        need = fxrisk.min_lot_risk_pct(200.0, entry, entry - 0.005, "EURUSD", eng.market.tickers, 0.01)
        assert f"arriesga el {need}% del capital real" in why


@pytest.mark.parametrize("profile", [HFM, PEPPERSTONE])
class TestFxShadows:
    @pytest.mark.asyncio
    async def test_shadow_size_uses_balance(self, db, profile):
        eng = await _fx(db, profile)
        acc = {"balance": 10_000.0, "equity": 5_000.0, "available": 9_000.0}
        s = FxSettings(risk_per_trade=1.0)
        await eng.funnel_shadow("sig1", "EURUSD", _sig(**FX_BUY), s, "RECHAZADA", acc, 40)
        d = await eng.db.shadow_positions.find_one({})
        assert d
        exp = _fx_expected(eng, 10_000.0, 9_000.0, d["entry_price"], d["sl"], lev=s.leverage, min_lot_max_risk=s.min_lot_max_risk)
        assert d["qty"] == pytest.approx(exp[0]) and d["risk_pct"] == pytest.approx(exp[2])

    @pytest.mark.asyncio
    async def test_undersized_shadow_risk_pct_on_balance(self, db, profile):
        eng = await _fx(db, profile)
        acc = {"balance": 200.0, "equity": 100.0, "available": 200.0}
        s = FxSettings(risk_per_trade=0.1, min_lot_max_risk=0.1)
        d = await fxshadow.open_shadow(eng, "sig2", "EURUSD", _sig(**FX_BUY), s, "RECHAZADA", acc)
        assert d["undersized"]
        assert d["risk_pct"] == fxrisk.min_lot_risk_pct(200.0, d["entry_price"], d["sl"], "EURUSD", eng.market.tickers)
