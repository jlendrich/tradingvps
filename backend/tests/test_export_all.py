"""GET /export-all on the 6 bots: 200 + valid JSON with every section, BSON-safe, never a raw credential."""
import json

import pytest
import requests
from bson import ObjectId
from datetime import datetime, timezone

import bot_export

API = "http://localhost:8001"
BOTS = {"": "bybit", "/fx": "hfm", "/pepper": "pepperstone", "/lab": "lab", "/lab4h": "lab4h", "/cripto2": "cripto2"}
SECTIONS = {"meta_export", "settings", "config_public", "account", "positions", "trades", "performance", "signals", "shadows", "learned_rules",
            "evolution", "cash_flows", "equity_curve", "logs", "extras"}


@pytest.fixture(scope="module")
def h():
    t = requests.post(f"{API}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    return {"Authorization": f"Bearer {t}"}


def _walk(v, key=""):
    if isinstance(v, dict):
        for k, x in v.items():
            yield from _walk(x, k)
    elif isinstance(v, list):
        for x in v:
            yield from _walk(x, key)
    else:
        yield key, v


def _raw_secrets():
    """Every credential value stored in the bots' config docs (decrypted when encrypted)."""
    import os
    from pymongo import MongoClient
    from dotenv import load_dotenv
    from lab_live import _dec
    load_dotenv(os.path.join(os.path.dirname(__file__), "..", ".env"))
    db = MongoClient(os.environ["MONGO_URL"])[os.environ["DB_NAME"]]
    out = set()
    for name in db.list_collection_names():
        if not name.endswith("config"):
            continue
        for doc in db[name].find():
            for k, v in doc.items():
                if isinstance(v, str) and bot_export.SECRET.search(k) and k not in ("password_hash",):
                    out.add(v)
                    try:
                        out.add(_dec(v))
                    except Exception:
                        pass
    return {x for x in out if x and len(x) > 8}


@pytest.mark.parametrize("prefix,key", list(BOTS.items()))
def test_export_all_bot(h, prefix, key):
    r = requests.get(f"{API}/api{prefix}/export-all", headers=h, timeout=120)
    assert r.status_code == 200, r.text[:300]
    d = r.json()
    assert SECTIONS <= set(d)
    m = d["meta_export"]
    assert m["bot_key"] == key and m["mode"] in ("PAPER", "REAL") and datetime.fromisoformat(m["exported_at"]).tzinfo
    assert isinstance(d["trades"], list) and isinstance(d["signals"], list) and len(d["signals"]) <= 1000 and len(d["logs"]) <= 1000
    assert {"open", "pending_entries", "pending_orders"} <= set(d["positions"]) and {"open", "closed"} <= set(d["shadows"])
    assert "summary" in d["account"] and "pair_ranking_30d" in d["performance"]
    assert "hist_candles" not in r.text
    text = r.text
    assert "password_hash" not in text and "token_version" not in text
    for k, v in _walk(d):
        if isinstance(v, str) and bot_export.SECRET.search(k or "") and v and not k.endswith(("_set", "_configured")):
            assert v.startswith(("•", "*")), f"{prefix}: {k} not masked"
    for secret in _raw_secrets():
        assert secret not in text, f"{prefix}: a raw credential leaked"
    if prefix in ("", "/fx", "/pepper", "/lab", "/cripto2"):
        assert isinstance(d["config_public"], dict)
    trades = d["trades"]
    assert all("id" in t and "_id" not in t for t in trades)
    assert [t["closed_at"] for t in trades] == sorted((t["closed_at"] for t in trades), reverse=True)


def test_clean_is_bson_and_secret_safe():
    oid = ObjectId()
    out = bot_export.clean({"_id": oid, "when": datetime(2026, 1, 1, tzinfo=timezone.utc), "password_hash": "x", "token_version": 3,
                            "nested": [{"bybit_api_secret": "abcdefghijklmnop", "token_set": True, "telegram_bot_token": "••••1234", "note": "token ok"}]})
    json.dumps(out)
    assert out["id"] == str(oid) and out["when"].startswith("2026-01-01") and "password_hash" not in out and "token_version" not in out
    n = out["nested"][0]
    assert n["bybit_api_secret"] == "••••••••mnop" and n["token_set"] is True and n["telegram_bot_token"] == "••••1234" and n["note"] == "token ok"
