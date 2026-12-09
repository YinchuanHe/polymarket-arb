"""Read a Polymarket US account with its API key, without trading.

Polymarket US (api.polymarket.us) is the US exchange, separate from polymarket.com and its CLOB. Its API key is
made at polymarket.us/developer after identity verification: a key ID (a UUID) and a base64 Ed25519 secret. Each
request is signed over the millisecond timestamp, the method and the path without its query
(docs.polymarket.us/api-reference/authentication).

    POLYMARKET_US_KEY_ID=... POLYMARKET_US_SECRET_KEY=... python -m pmarb.polymarket_us check

`check` reads the account's balances and prints whether the key works, the cash balance and the buying power.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import sys
import time
from decimal import Decimal, InvalidOperation

import requests
from Crypto.Signature import eddsa

API = "https://api.polymarket.us"
BALANCES = "/v1/account/balances"
KEY_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


class Key:
    """A Polymarket US API key. The secret is a 32-byte Ed25519 seed or, as polymarket.us issues it, 64 bytes:
    the seed followed by its public key, which is checked against the seed."""

    def __init__(self, key_id: str, secret: str):
        if not KEY_ID.fullmatch(key_id or ""):
            raise ValueError("the key ID is not a UUID")
        try:
            raw = base64.b64decode(secret or "", validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("the secret is not base64") from None
        if len(raw) not in (32, 64):
            raise ValueError("the secret is not a 32- or 64-byte Ed25519 key")
        self._key = eddsa.import_private_key(raw[:32])
        self.public = self._key.public_key().export_key(format="raw")
        if len(raw) == 64 and raw[32:] != self.public:
            raise ValueError("the secret's public half does not match its seed")
        self.key_id = key_id

    def headers(self, method: str, path: str, now_ms: int) -> dict:
        path = path.split("?", 1)[0]
        signature = eddsa.new(self._key, "rfc8032").sign(f"{now_ms}{method.upper()}{path}".encode())
        return {"X-PM-Access-Key": self.key_id, "X-PM-Timestamp": str(now_ms),
                "X-PM-Signature": base64.b64encode(signature).decode()}


def from_env(env=os.environ) -> Key:
    return Key(env.get("POLYMARKET_US_KEY_ID", "").strip(), env.get("POLYMARKET_US_SECRET_KEY", "").strip())


def amount(value) -> str | None:
    """A money field as a decimal string, whether the API sends a number or a string."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return str(number) if number.is_finite() else None


def check(key: Key, session=None, clock=time.time) -> dict:
    """Read the account's balances. eligible: the key works; rejected: the API refused it; unavailable: no answer."""
    if any(value and name.lower() in {"all_proxy", "http_proxy", "https_proxy"} for name, value in os.environ.items()):
        raise ValueError("the Polymarket US check needs a direct connection")
    own = session is None
    session = session or requests.Session()
    session.trust_env = False
    try:
        response = session.get(API + BALANCES, headers=key.headers("GET", BALANCES, int(clock() * 1000)),
                               timeout=15, allow_redirects=False)
    except requests.RequestException as error:
        return {"status": "unavailable", "venue": "polymarket-us", "error": type(error).__name__}
    finally:
        if own:
            session.close()
    if response.status_code in (401, 403):
        return {"status": "rejected", "venue": "polymarket-us", "http": response.status_code,
                "message": response.text[:200]}
    if response.status_code != 200:
        return {"status": "unavailable", "venue": "polymarket-us", "http": response.status_code}
    try:
        balances = response.json().get("balances")
    except (ValueError, AttributeError):
        balances = None
    if not isinstance(balances, list):
        return {"status": "unavailable", "venue": "polymarket-us", "http": 200, "error": "unexpected answer"}
    return {"status": "eligible", "venue": "polymarket-us", "balances": [
        {"currency": row.get("currency") if isinstance(row.get("currency"), str) else None,
         "balance": amount(row.get("currentBalance")), "buying_power": amount(row.get("buyingPower"))}
        for row in balances if isinstance(row, dict)]}


def main(argv=sys.argv[1:]) -> None:
    if argv != ["check"]:
        raise SystemExit(__doc__)
    try:
        result = check(from_env())
    except ValueError as error:
        raise SystemExit(f"Polymarket US key: {error}") from None
    print(json.dumps(result))
    if result["status"] != "eligible":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
