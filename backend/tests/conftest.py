import pytest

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
