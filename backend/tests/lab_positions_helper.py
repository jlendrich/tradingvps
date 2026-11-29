# Helper: open/close TEST paper positions on Bybit Lab for responsive UI checks (python lab_positions_helper.py open|close|status)
import os, sys, json, requests
BASE = os.environ.get("REACT_APP_BACKEND_URL") or open("/app/frontend/.env").read().split("REACT_APP_BACKEND_URL=")[1].split()[0]
API = BASE.rstrip("/") + "/api/lab"
STATE = "/tmp/lab_test_positions.json"
tok = requests.post(BASE.rstrip("/") + "/api/auth/login", json={"password": "BlackCat2233@"}).json()["token"]
H = {"Authorization": f"Bearer {tok}"}
cmd = sys.argv[1]
d = requests.get(f"{API}/dashboard", headers=H).json()
if cmd == "status":
    print("positions", len(d["positions"]), "trades", len(d["trades"]), "max_positions", d["settings"].get("max_positions"), "syms", d["settings"].get("ema_test_symbols"))
    print([w["symbol"] for w in d["watchlist"]][:20])
elif cmd == "open":
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 9
    ids = []
    for w in d["watchlist"]:
        if len(ids) >= n:
            break
        p = w.get("price")
        if not p:
            continue
        atr = p * 0.01
        r = requests.post(f"{API}/manual-order", headers=H, json={"symbol": w["symbol"], "side": "long", "sl": p - 3 * atr, "tp": p + 6 * atr, "atr": atr, "risk_pct": 0.1})
        print(w["symbol"], r.status_code, r.text[:120])
        if r.status_code == 200 and r.json().get("id"):
            ids.append(r.json()["id"])
    json.dump(ids, open(STATE, "w"))
    print("opened", ids)
elif cmd == "close":
    ids = json.load(open(STATE))
    for i in ids:
        r = requests.post(f"{API}/positions/{i}/close", headers=H)
        print(i, r.status_code, r.text[:80])
