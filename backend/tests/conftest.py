

import os as _os
from pathlib import Path as _Path
from dotenv import load_dotenv as _load

# Ad-hoc shells don't get the supervisor environment: load the same files the services use (never overriding what is set).
for _f in ("/dev/shm/emergent/app.env", _Path(__file__).parents[1] / ".env", _Path(__file__).parents[2] / "frontend" / ".env"):
    if _os.path.isfile(_f) and _os.access(_f, _os.R_OK):
        _load(_f, override=False)


def _pick_backend():
    """Integration suites hit the preview URL; when the public ingress is down, fall back to the local backend on :8001."""
    import urllib.request
    url = (_os.environ.get("REACT_APP_BACKEND_URL") or "").rstrip("/")
    for base in ([url] if url else []) + ["http://localhost:8001"]:
        try:
            with urllib.request.urlopen(f"{base}/api/", timeout=8) as r:
                if r.status == 200:
                    return base
        except Exception:
            continue
    return url


_os.environ["REACT_APP_BACKEND_URL"] = _pick_backend()

# In-process suites (TestClient(server.app)) run their own engines: bind them to a scratch database, never the preview's one.
INPROC_DB = f"pytest_inproc_{_os.getpid()}"
_real_db = _os.environ.get("DB_NAME")
if _os.environ.get("MONGO_URL") and _os.environ.get("JWT_SECRET"):
    _os.environ["DB_NAME"] = INPROC_DB
    import deps as _deps  # noqa: F401,E402
    _os.environ["DB_NAME"] = _real_db
import pytest as _pytest


@_pytest.fixture(scope="session")
def app_client():
    """One in-process app (single event loop) shared by every TestClient suite, logged in."""
    import server
    from fastapi.testclient import TestClient
    with TestClient(server.app) as c:
        r = c.post("/api/auth/login", json={"password": _os.environ.get("INITIAL_PASSWORD")})
        assert r.status_code == 200, r.text
        c.headers.update({"Authorization": f"Bearer {r.json()['token']}"})
        yield c


def pytest_sessionfinish(session, exitstatus):
    if _os.environ.get("MONGO_URL") and not hasattr(session.config, "workerinput"):
        from pymongo import MongoClient
        cl = MongoClient(_os.environ["MONGO_URL"])
        for name in cl.list_database_names():
            if name.startswith("pytest_inproc_"):
                cl.drop_database(name)


@_pytest.fixture(autouse=True)
def _free_path_to_target(request, monkeypatch):
    """The synthetic frames of the older funnel tests have zones 0.5 ATR away: the exact-R:R room check is tested on its own in test_iter110 and test_iter111."""
    if not any(k in request.module.__name__ for k in ("iter110", "iter111", "iter113", "iter114", "iter119", "iter127", "iter128")):
        import funnel
        monkeypatch.setattr(funnel, "rr_block", lambda *a, **k: None)


@_pytest.fixture
def no_trend_entry_lock(monkeypatch):
    """Suites written before iter138 test other filters with MIXTA higher frames: switch off the RSI / MTF-alignment lock there (covered by test_iter138)."""
    import funnel
    monkeypatch.setattr(funnel, "trend_entry_block", lambda m, c, ext: None)
