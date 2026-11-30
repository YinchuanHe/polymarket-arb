"""Read-only clients for Polymarket's public market-data APIs. No credentials are used."""

from __future__ import annotations

import json
import time
from typing import Iterator

import requests

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
BOOK_BATCH = 100


class Api:
    def __init__(self, pause: float = 0.1, timeout: float = 30.0):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "pmarb-scanner/0.1"
        self.pause = pause
        self.timeout = timeout

    def _request(self, method: str, url: str, **kw):
        last = None
        for attempt in range(4):
            try:
                r = self.s.request(method, url, timeout=self.timeout, **kw)
                if r.status_code == 429 or r.status_code >= 500:
                    last = RuntimeError(f"{r.status_code} from {url}")
                else:
                    r.raise_for_status()
                    time.sleep(self.pause)
                    return r.json()
            except requests.RequestException as e:  # network error or 4xx
                if getattr(e.response, "status_code", 500) < 500 and e.response is not None:
                    raise
                last = e
            time.sleep(2**attempt)
        raise RuntimeError(f"giving up on {url}: {last}")

    def active_events(self) -> Iterator[dict]:
        """Every open event, with its markets embedded."""
        cursor = None
        while True:
            params = {"closed": "false", "active": "true", "limit": 100}
            if cursor:
                params["after_cursor"] = cursor
            page = self._request("GET", f"{GAMMA}/events/keyset", params=params)
            events = page.get("events") or []
            yield from events
            cursor = page.get("next_cursor")
            if not events or not cursor:
                return

    def books(self, token_ids: list[str]) -> dict[str, dict]:
        """Order books keyed by token id. Bids and asks come back best price first."""
        out: dict[str, dict] = {}
        for i in range(0, len(token_ids), BOOK_BATCH):
            chunk = token_ids[i : i + BOOK_BATCH]
            body = [{"token_id": t} for t in chunk]
            for b in self._request("POST", f"{CLOB}/books", json=body):
                out[b["asset_id"]] = {
                    "bids": _ladder(b.get("bids"), reverse=True),
                    "asks": _ladder(b.get("asks"), reverse=False),
                    "ts": int(b.get("timestamp") or 0),
                }
        return out


def _ladder(levels, reverse: bool) -> list[tuple[float, float]]:
    rows = [(float(x["price"]), float(x["size"])) for x in (levels or [])]
    return sorted((r for r in rows if r[1] > 0), key=lambda r: r[0], reverse=reverse)


def token_ids(market: dict) -> tuple[str, str] | None:
    """(YES token, NO token) for a binary market, or None if it is not tradable."""
    try:
        ids = json.loads(market.get("clobTokenIds") or "[]")
    except (TypeError, ValueError):
        return None
    return (ids[0], ids[1]) if len(ids) == 2 else None
