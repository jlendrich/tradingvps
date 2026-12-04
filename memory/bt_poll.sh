API=$(grep REACT_APP_BACKEND_URL /app/frontend/.env | cut -d= -f2)
T=$(curl -s -X POST $API/api/auth/login -H 'Content-Type: application/json' -d '{"password":"BlackCat2233@"}' | python3 -c "import sys,json;print(json.load(sys.stdin)['token'])")
P=$1; BODY=$2; PP=$([ "$P" = main ] && echo "" || echo "/$P")
J=$(curl -s -X POST $API/api$PP/backtest -H "Authorization: Bearer $T" -H 'Content-Type: application/json' -d "$BODY")
ID=$(echo "$J" | python3 -c "import sys,json;print(json.load(sys.stdin).get('job_id',''))")
[ -z "$ID" ] && { echo "NOJOB $J" | cut -c1-300; exit; }
for i in $(seq 1 ${3:-50}); do sleep 4; R=$(curl -s $API/api$PP/backtest-jobs/$ID -H "Authorization: Bearer $T"); S=$(echo "$R" | python3 -c "import sys,json;d=json.load(sys.stdin);print(d['status'],'|',d['progress'],'|',d.get('error'))"); case "$S" in running*) ;; *) echo "$S"; echo "$R" | python3 -c "import sys,json;r=json.load(sys.stdin)['result'] or {};print({k:r.get(k) for k in ('total_trades','return_pct','period_start','period_end','candles')}, len(r.get('equity_curve') or []))"; exit;; esac; done; echo "TIMEOUT $S"
