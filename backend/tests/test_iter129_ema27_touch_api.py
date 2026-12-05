"""Iter 129 · EMA27-touch exits, Lab SL N×ATR, Lab sessions, /lab/exchange panel over the PUBLIC URL. Restores every setting it touches."""
import os
import pytest
import requests

BASE = os.environ.get("REACT_APP_BACKEND_URL", "").rstrip("/")
if not BASE:
    for line in open("/app/frontend/.env"):
        if line.startswith("REACT_APP_BACKEND_URL="):
            BASE = line.split("=", 1)[1].strip().rstrip("/")
TOUCH = ("ema27_touch_close_on", "ema27_touch_close_atr", "ema27_touch_partial_on", "ema27_touch_partial_pct")
LAB_KEYS = TOUCH + ("ema_sl_atr", "sessions_allowed")
ALL4 = ["sydney", "tokyo", "london", "newyork"]


@pytest.fixture(scope="module")
def s():
    ss = requests.Session()
    t = ss.post(f"{BASE}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
    ss.headers["Authorization"] = f"Bearer {t}"
    snap = {}
    for p, keys in (("lab", LAB_KEYS), ("lab4h", LAB_KEYS), ("pepper", TOUCH), ("fx", TOUCH)):
        d = ss.get(f"{BASE}/api/{p}/settings").json()
        snap[p] = {k: d[k] for k in keys if k in d}
    yield ss
    for p, body in snap.items():  # restore previous values
        r = ss.put(f"{BASE}/api/{p}/settings", json=body)
        assert r.status_code == 200, (p, r.text)


def _get(s, p):
    r = s.get(f"{BASE}/api/{p}/settings")
    assert r.status_code == 200
    return r.json()


# Lab settings: new fields exist with valid types
@pytest.mark.parametrize("p", ["lab", "lab4h"])
def test_lab_fields_present(s, p):
    d = _get(s, p)
    for k in LAB_KEYS:
        assert k in d, k
    assert 0.5 <= d["ema_sl_atr"] <= 10
    assert isinstance(d["sessions_allowed"], list)
    assert 0 < d["ema27_touch_partial_pct"] < 100


# Lab: PUT + GET persistence of all new fields
@pytest.mark.parametrize("p", ["lab", "lab4h"])
def test_lab_put_persist(s, p):
    body = {"ema_sl_atr": 2.5, "sessions_allowed": ["london", "newyork"], "ema27_touch_close_on": True, "ema27_touch_close_atr": 1.25,
            "ema27_touch_partial_on": True, "ema27_touch_partial_pct": 30}
    r = s.put(f"{BASE}/api/{p}/settings", json=body)
    assert r.status_code == 200, r.text
    d = _get(s, p)
    for k, v in body.items():
        assert d[k] == v, (k, d[k])


# Lab: invalid session ids filtered, duplicates removed
def test_lab_sessions_filtered(s):
    r = s.put(f"{BASE}/api/lab/settings", json={"sessions_allowed": ["tokyo", "mars", "tokyo", "sydney"]})
    assert r.status_code == 200, r.text
    assert _get(s, "lab")["sessions_allowed"] == ["tokyo", "sydney"]


# Validation bounds
@pytest.mark.parametrize("body", [{"ema_sl_atr": 0.4}, {"ema_sl_atr": 10.5}, {"ema27_touch_partial_pct": 0}, {"ema27_touch_partial_pct": 100},
                                  {"ema27_touch_close_atr": -1}, {"ema27_touch_close_atr": 11}])
def test_lab_validation(s, body):
    assert s.put(f"{BASE}/api/lab/settings", json=body).status_code == 422


# Pepperstone + HotForex: 4 EMA27 fields, persist
@pytest.mark.parametrize("p", ["pepper", "fx"])
def test_fx_touch_fields(s, p):
    d = _get(s, p)
    for k in TOUCH:
        assert k in d, k
    body = {"ema27_touch_close_on": True, "ema27_touch_close_atr": 0.75, "ema27_touch_partial_on": True, "ema27_touch_partial_pct": 40}
    assert s.put(f"{BASE}/api/{p}/settings", json=body).status_code == 200
    d = _get(s, p)
    for k, v in body.items():
        assert d[k] == v
    assert s.put(f"{BASE}/api/{p}/settings", json={"ema27_touch_partial_pct": 100}).status_code == 422


# Lab meta: session_list and NOT 'sessions'
@pytest.mark.parametrize("p", ["lab", "lab4h"])
def test_meta_session_list(s, p):
    m = s.get(f"{BASE}/api/{p}/meta").json()
    assert "sessions" not in m
    assert [x["id"] for x in m["session_list"]] == ALL4
    assert [x["name"] for x in m["session_list"]] == ["Sídney", "Tokio", "Londres", "Nueva York"]


# /lab/exchange paper state; lab4h has no such route
def test_exchange_paper(s):
    r = s.get(f"{BASE}/api/lab/exchange")
    assert r.status_code == 200, r.text
    d = r.json()
    if d["mode"] == "paper":
        assert d["connected"] is False
    assert isinstance(d["configured"], bool)
    assert "health" in d and "env" in d


def test_exchange_lab4h_live_capable(s):
    assert s.get(f"{BASE}/api/lab4h/exchange").status_code == 200


def test_exchange_requires_auth():
    assert requests.get(f"{BASE}/api/lab/exchange").status_code in (401, 403)
