"""Manual check: Lab backtest with EMA27-touch exits off/on (restores the lab settings afterwards)."""
import requests
from collections import Counter
B = [l.split("=", 1)[1].strip() for l in open("/app/frontend/.env") if l.startswith("REACT_APP_BACKEND_URL=")][0].rstrip("/")
s = requests.Session()
s.headers["Authorization"] = "Bearer " + s.post(f"{B}/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
K = ("ema27_touch_close_on", "ema27_touch_close_atr", "ema27_touch_partial_on", "ema27_touch_partial_pct")
snap = {k: v for k, v in s.get(f"{B}/api/lab/settings").json().items() if k in K}


def bt(tag):
    r = s.post(f"{B}/api/lab/backtest", json={"symbol": "BTCUSDT", "timeframe": "1h"})
    d = r.json()
    trades = d.get("trades") or []
    print(tag, r.status_code, "n=", d.get("total_trades", len(trades)), "ret=", d.get("total_return_pct"), Counter(t.get("reason") for t in trades))


try:
    bt("OFF")
    s.put(f"{B}/api/lab/settings", json={"ema27_touch_close_on": True, "ema27_touch_close_atr": 0.5})
    bt("CLOSE")
    s.put(f"{B}/api/lab/settings", json={"ema27_touch_close_on": False, "ema27_touch_partial_on": True, "ema27_touch_partial_pct": 50})
    bt("PARTIAL")
finally:
    print("restore", s.put(f"{B}/api/lab/settings", json=snap).status_code, snap)
