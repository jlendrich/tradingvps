"""Iter 111 · Bybit Lab (1h) own Bybit sub-account: /api/lab/config, /bybit/test, /mode over the PUBLIC URL; lab4h stays paper; main config isolation."""
import os
import pytest
import requests

BASE = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE:
    for line in open("/app/frontend/.env"):
        if line.startswith("REACT_APP_BACKEND_URL="):
            BASE = line.split("=", 1)[1].strip().rstrip("/")
FAKE = {"bybit_api_key": "LABKEY123456789", "bybit_api_secret": "LABSECRET123456789", "bybit_env": "testnet"}


@pytest.fixture(scope="module")
def s():
    ss = requests.Session()
    t = ss.post(f"{BASE}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    ss.headers["Authorization"] = f"Bearer {t}"
    yield ss
    # leave the lab in PAPER without keys
    ss.put(f"{BASE}/api/lab/config", json={"clear_bybit": True, "bybit_env": "mainnet"})


def _main(s):
    c = s.get(f"{BASE}/api/config").json()
    return (c.get("bybit_api_key"), c.get("bybit_api_secret"), c.get("bybit_env"), c.get("trading_mode"), c.get("bybit_verified_at"))


# auth required
def test_requires_auth():
    assert requests.get(f"{BASE}/api/lab/config").status_code in (401, 403)
    assert requests.get(f"{BASE}/api/lab/mode").status_code in (401, 403)


# GET config: only Bybit fields, paper by default
def test_get_config_shape(s):
    d = s.get(f"{BASE}/api/lab/config").json()
    assert d["trading_mode"] == "paper"
    for k in ("bybit_api_key", "bybit_api_secret", "bybit_env", "bybit_base_url", "bybit_alert_after_sec", "bybit_verified_at", "bybit_verified_equity", "bybit_envs", "bybit_configured"):
        assert k in d, k
    for k in ("password_hash", "telegram_bot_token", "openai_api_key", "_id"):
        assert k not in d


# status
def test_dashboard_status(s):
    st = s.get(f"{BASE}/api/lab/dashboard").json()["status"]
    assert st["mode"] == "PAPER" and st["live_capable"] is True and st["paper_only"] is False and st["broker_health"] is None
    st4 = s.get(f"{BASE}/api/lab4h/dashboard").json()["status"]
    assert st4["mode"] == "PAPER" and st4["live_capable"] is False and st4["paper_only"] is True


def test_lab4h_no_live_routes(s):
    for p in ("/api/lab4h/config", "/api/lab4h/mode"):
        assert s.get(f"{BASE}{p}").status_code == 404
    assert s.post(f"{BASE}/api/lab4h/mode", json={"mode": "live", "confirm": "REAL"}).status_code in (404, 405)
    assert s.post(f"{BASE}/api/lab4h/bybit/test", json={}).status_code in (404, 405)


# save keys → masked, unverified, main untouched; invalid env 422; masked re-send ignored
def test_save_keys_masked_and_isolated(s):
    before = _main(s)
    r = s.put(f"{BASE}/api/lab/config", json=FAKE)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["bybit_api_key"] != FAKE["bybit_api_key"] and d["bybit_api_key"].startswith("••") or "•" in d["bybit_api_key"]
    assert "LABSECRET" not in d["bybit_api_secret"]
    assert d["bybit_env"] == "testnet" and d["bybit_configured"] is True and d["bybit_verified_at"] is None
    assert _main(s) == before
    # masked value re-sent must not overwrite
    r2 = s.put(f"{BASE}/api/lab/config", json={"bybit_api_key": d["bybit_api_key"], "bybit_alert_after_sec": 180})
    assert r2.status_code == 200 and r2.json()["bybit_configured"] is True and r2.json()["bybit_alert_after_sec"] == 180
    assert s.put(f"{BASE}/api/lab/config", json={"bybit_env": "bogus"}).status_code == 422
    assert s.put(f"{BASE}/api/lab/config", json={"bybit_alert_after_sec": 5}).status_code == 422
    g = s.get(f"{BASE}/api/lab/config").json()
    assert g["bybit_env"] == "testnet" and g["bybit_configured"] is True


# test connection with fake saved keys → 424 and no verification; typed fake → 424; none typed w/o keys → 400
def test_bybit_test_invalid(s):
    r = s.post(f"{BASE}/api/lab/bybit/test", json={})
    assert r.status_code == 424, r.text
    assert "detail" in r.json()
    r2 = s.post(f"{BASE}/api/lab/bybit/test", json={"api_key": "TYPEDKEY1234", "api_secret": "TYPEDSECRET1234", "env": "testnet"})
    assert r2.status_code == 424
    assert s.get(f"{BASE}/api/lab/config").json()["bybit_verified_at"] is None


# mode: live blocked without verification / without REAL confirm
def test_mode_checks_and_live_blocked(s):
    m = s.get(f"{BASE}/api/lab/mode").json()
    keys = {c["key"]: c for c in m["checks"]}
    assert set(keys) == {"keys", "verified", "stopped", "flat"}
    assert keys["keys"]["ok"] is True and keys["verified"]["ok"] is False and m["can_go_live"] is False and m["mode"] == "paper"
    assert s.post(f"{BASE}/api/lab/mode", json={"mode": "bogus"}).status_code in (400, 422)
    r = s.post(f"{BASE}/api/lab/mode", json={"mode": "live", "confirm": "nope"})
    assert r.status_code in (400, 409), r.text
    r = s.post(f"{BASE}/api/lab/mode", json={"mode": "live", "confirm": "REAL"})
    assert r.status_code == 409, r.text
    assert s.get(f"{BASE}/api/lab/config").json()["trading_mode"] == "paper"
    # paper → paper idempotent
    r = s.post(f"{BASE}/api/lab/mode", json={"mode": "paper"})
    assert r.status_code == 200 and r.json()["mode"] == "paper"


# main config keys change must not touch lab keys (no-op save on main: just read both)
def test_main_and_lab_independent(s):
    lab = s.get(f"{BASE}/api/lab/config").json()
    main = s.get(f"{BASE}/api/config").json()
    assert lab["bybit_env"] == "testnet"
    assert main.get("bybit_api_key") != lab["bybit_api_key"] or not main.get("bybit_api_key")


# clear keys
def test_clear_keys(s):
    before = _main(s)
    r = s.put(f"{BASE}/api/lab/config", json={"clear_bybit": True, "bybit_env": "mainnet"})
    assert r.status_code == 200
    d = r.json()
    assert d["bybit_configured"] is False and d["bybit_api_key"] == "" and d["bybit_verified_at"] is None and d["bybit_env"] == "mainnet"
    assert s.post(f"{BASE}/api/lab/bybit/test", json={}).status_code == 400
    m = s.get(f"{BASE}/api/lab/mode").json()
    assert {c["key"]: c["ok"] for c in m["checks"]}["keys"] is False
    assert _main(s) == before
