import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

# API suites read these at import time; the shell that launches pytest does not always export them
for _env_file, _keys in ((Path(__file__).parents[2] / "frontend" / ".env", ("REACT_APP_BACKEND_URL",)), (Path(__file__).parents[1] / ".env", ("EMERGENT_LLM_KEY",))):
    if _env_file.exists():
        for _line in _env_file.read_text().splitlines():
            _k, _, _v = _line.partition("=")
            if _k.strip() in _keys and _v.strip():
                os.environ.setdefault(_k.strip(), _v.strip().strip('"'))

import retired  # noqa: E402  (tests/retired.py: tests withdrawn from the control suite, with the reason)

ROOT = Path(__file__).parents[1]
BACKEND = "http://localhost:8001"
collect_ignore = list(retired.IGNORED_MODULES)


def _uses_backend(path: Path, _cache={}) -> bool:
    """Modules that talk to the running backend (HTTP) share its state: settings, accounts, modes."""
    if path not in _cache:
        try:
            text = path.read_text()
        except OSError:
            text = ""
        _cache[path] = any(k in text for k in ("requests", "REACT_APP_BACKEND_URL", "localhost:8001", "supervisorctl"))
    return _cache[path]


def pytest_xdist_make_scheduler(config, log):
    """Keeps `-n 2 --dist loadscope` (pytest.ini) but puts every module that uses the shared backend in ONE work unit,
    so they run one after another on the same worker; pure unit modules are spread as usual."""
    from xdist.scheduler.loadscope import LoadScopeScheduling

    class SharedBackendScheduling(LoadScopeScheduling):
        def _split_scope(self, nodeid):
            return "shared-backend" if _uses_backend(ROOT / nodeid.split("::")[0]) else super()._split_scope(nodeid)
    return SharedBackendScheduling(config, log)


def pytest_collection_modifyitems(config, items):
    for item in items:
        reason = retired.reason_for(item.nodeid.split("tests/", 1)[-1])
        if reason:
            item.add_marker(pytest.mark.skip(reason=reason))


def _wait_backend(timeout=90):
    import time
    import requests
    end = time.time() + timeout
    while time.time() < end:
        try:
            if requests.get(f"{BACKEND}/api/meta", timeout=5).status_code in (200, 401):
                return True
        except requests.RequestException:
            pass
        time.sleep(1)
    return False


@pytest.fixture(autouse=True, scope="module")
def _backend_up(request):
    """A previous module may have restarted the backend (supervisorctl) or changed the access password (which closes every session):
    wait until it answers again and renew the tokens the module took at import time."""
    if _uses_backend(Path(str(request.fspath))):
        _wait_backend()
        _renew_import_time_tokens(request.module)
    yield


def _renew_import_time_tokens(module):
    import requests
    fresh = []

    def token():
        if not fresh:
            fresh.append(requests.post(f"{BACKEND}/api/auth/login", json={"password": "BlackCat2233@"}, timeout=20).json().get("token"))
        return fresh[0]
    for name, obj in list(vars(module).items()):
        headers = obj.headers if isinstance(obj, requests.Session) else obj if isinstance(obj, dict) else None
        if headers is not None and str(headers.get("Authorization", "")).startswith("Bearer eyJ") and token():
            headers["Authorization"] = f"Bearer {token()}"
        elif isinstance(obj, str) and obj.startswith("eyJ") and obj.count(".") == 2 and token():
            setattr(module, name, token())


# State guard (controller process only): the suites change settings, modes, passwords and reset the paper accounts of the shared backend.
# The database (candle cache aside) is saved before the run and put back afterwards, then the backend is restarted so the bots reload it.
SNAPSHOT_SKIP = {"hist_candles", "cron_runs", "backup_uploads"}
VOLATILE = ("logs", "equity", "signals", "news", "news_history", "ai_usage", "chat_messages", "chat_sessions", "chat_memory", "meta")
_state = {}


def _db():
    from dotenv import dotenv_values
    from pymongo import MongoClient
    env = dotenv_values(ROOT / ".env")
    return MongoClient(env["MONGO_URL"])[env["DB_NAME"]]


def _dump(db):
    return {n: list(db[n].find({})) for n in db.list_collection_names() if n not in SNAPSHOT_SKIP and not n.startswith("system.")}


def _supervisor(action):
    import subprocess
    try:
        return subprocess.run(["sudo", "supervisorctl", action, "backend"], capture_output=True, timeout=90).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def pytest_sessionstart(session):
    if hasattr(session.config, "workerinput") or session.config.option.collectonly:
        return
    import socket
    import subprocess
    import sys
    try:
        _state["db"] = _db()
        _state["snapshot"] = _dump(_state["db"])
    except Exception as e:  # no database reachable: unit tests can still run
        print(f"\n[state guard] sin copia del estado: {e}")
    with socket.socket() as sock:  # fake MT bridge (HotForex / Pepperstone e2e suites) unless one is already listening
        if sock.connect_ex(("127.0.0.1", 8765)) != 0:
            _state["bridge"] = subprocess.Popen([sys.executable, str(Path(__file__).parent / "fake_bridge_server.py")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, cwd=str(ROOT))


def pytest_sessionfinish(session, exitstatus):
    if hasattr(session.config, "workerinput"):
        return
    if _state.get("bridge"):
        _state["bridge"].terminate()
    snap, db = _state.get("snapshot"), _state.get("db")
    if snap is None:
        return
    now = _dump(db)
    stable = lambda d: {n: sorted(map(repr, docs)) for n, docs in d.items() if not n.endswith(VOLATILE)}  # noqa: E731
    if stable(now) == stable(snap):
        return
    stopped = _supervisor("stop")
    for n in now:
        db[n].delete_many({})
    for n, docs in snap.items():
        if docs:
            db[n].insert_many(docs)
    for n in set(now) - set(snap):
        db[n].drop()
    ok = _supervisor("start") if stopped else False
    print(f"\n[state guard] estado del backend restaurado ({len(snap)} colecciones)" + (" · backend reiniciado" if ok else " · REINICIA el backend para que los bots lo recarguen"))
    if ok:
        _wait_backend()


# Suites written before the EMA-cross candle-colour entry rule build doji / flat candles: they keep testing their own concern
# (cross detection, exits, sizing) with the colour rule neutralised. The rule itself is covered by test_ema27_touch_lab.py.
LEGACY_FLAT_CANDLES = {"test_iter80_ema_test", "test_iter86_ema_confirm", "test_iter82_safety_sl_pips", "test_iter83_fx_ema_test", "test_iter101_pepper_ema_only",
                       "test_iter122_close_beyond_ema21", "test_iter85_extra", "test_iter89_rules_gate_lab"}


@pytest.fixture(autouse=True)
def _legacy_colour_rule(request, monkeypatch):
    if request.module.__name__.rsplit(".", 1)[-1] in LEGACY_FLAT_CANDLES:
        import strategies
        monkeypatch.setattr(strategies, "candle_colour_ok", lambda a, long: True)


@pytest.fixture(autouse=True, scope="session")
def _sync_backtest_jobs():
    """POST /backtest now starts a background job (4 years of candles): API tests written for the old synchronous reply get the finished result."""
    import json as _json
    import time as _time
    import requests

    orig = requests.Session.request

    def request(self, method, url, *a, **kw):
        r = orig(self, method, url, *a, **kw)
        if method.upper() == "POST" and str(url).rstrip("/").endswith("/backtest") and r.status_code == 200:
            try:
                jid = r.json().get("job_id")
            except ValueError:
                jid = None
            if jid:
                poll = str(url).rstrip("/")[: -len("/backtest")] + f"/backtest-jobs/{jid}"
                headers = kw.get("headers")
                for _ in range(600):
                    _time.sleep(1)
                    j = orig(self, "GET", poll, headers=headers).json()
                    if j["status"] != "running":
                        break
                r._content = _json.dumps(j["result"] if j["status"] == "done" else {"detail": j.get("error")}).encode()
                r.status_code = 200 if j["status"] == "done" else 400
        return r
    requests.Session.request = request
    yield
    requests.Session.request = orig
