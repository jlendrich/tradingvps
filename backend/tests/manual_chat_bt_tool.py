"""Manual check: chat AI run_backtest tool waits for the 4-year job (crypto + fx)."""
import asyncio
import sys

sys.path.insert(0, "/app/backend")


async def main():
    from chat import tools
    for bot, sym, tf in (("crypto", "BTCUSDT", "1h"), ("fx", "EURUSD", "1h"), ("pepper", "EURUSD", "1h")):
        try:
            r = await tools._backtest(bot, sym, tf, "ema_test")
            print(bot, "OK", {k: r.get(k) for k in ("error", "total_trades", "period_start", "candles")})
        except Exception as e:
            print(bot, "EXC", type(e).__name__, e)

asyncio.run(main())
