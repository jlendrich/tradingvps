"""Order Flow bot · REAL mode on its own Bybit sub-account (keys only from the environment: BYBIT_OF_API_KEY / BYBIT_OF_API_SECRET)."""
import os
import asyncio
from bybit import BybitClient
from live import LiveBroker

SUB_KEYS = ("BYBIT_OF_API_KEY", "BYBIT_OF_API_SECRET")
ENVS = ("mainnet", "demo", "testnet")


def keys() -> tuple:
    return tuple(os.environ.get(k) or "" for k in SUB_KEYS)


def has_keys() -> bool:
    return all(keys())


class OfLive:
    """One cached LiveBroker per (keys, env, endpoint); rebuilt when any of them changes."""

    def __init__(self):
        self.broker, self.sig = None, None

    def get(self, s: dict) -> LiveBroker:
        key, secret = keys()
        if not (key and secret):
            raise RuntimeError("faltan las claves API de la subcuenta (BYBIT_OF_API_KEY / BYBIT_OF_API_SECRET)")
        sig = (key, secret, s.get("live_env") or "mainnet", s.get("live_base_url") or "")
        if sig != self.sig:
            if self.broker:
                asyncio.create_task(self.broker.aclose())
            self.broker, self.sig = LiveBroker(BybitClient(key, secret, sig[2], sig[3])), sig
        return self.broker
