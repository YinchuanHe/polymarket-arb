"""Bounded execution snapshots received from the independently hosted worker."""

from __future__ import annotations

import json
import math
import re
import sqlite3
from contextlib import closing

MAX_BYTES = 96_000
PATH = "/api/worker-telemetry"
FRESH_SECONDS = 120
STRATEGY = re.compile(r"Options|[a-z0-9][a-z0-9-]{0,39}")  # a registry record id, or the first layout's single journal
LIVE_STATES = {"unconfigured", "waiting", "running", "halted", "stale", "reconciling"}


def validate(payload: dict, worker: str, now: int) -> dict:
    def keys(row, names):
        if not isinstance(row, dict) or set(row) != set(names.split()):
            raise ValueError("unexpected monitoring fields")

    def stamp(value, *, nullable=False):
        if nullable and value is None:
            return
        if type(value) is not int or not 0 < value <= now + 30:
            raise ValueError("invalid monitoring timestamp")

    def number(value, *, nullable=False):
        if nullable and value is None:
            return
        if type(value) not in (int, float) or not math.isfinite(value) or abs(value) > 1e12:
            raise ValueError("invalid monitoring value")

    keys(payload, "worker sent_at preflight live")
    stamp(payload["sent_at"])
    if payload["worker"] != worker or abs(payload["sent_at"] - now) > 120:
        raise ValueError("unexpected worker or expired heartbeat")
    preflight = payload["preflight"]
    keys(preflight, "status country")
    if preflight["status"] not in {"eligible", "blocked", "mismatch", "unavailable"}:
        raise ValueError("invalid eligibility result")
    country = preflight["country"]
    if country is not None and (not isinstance(country, str) or not re.fullmatch("[A-Z]{2}", country)):
        raise ValueError("invalid eligibility country")
    live = payload["live"]
    keys(live, "status equity orders strategies")
    if live["status"] not in LIVE_STATES:
        raise ValueError("invalid execution status")
    for name, maximum in (("equity", 300), ("orders", 35), ("strategies", 10)):
        if not isinstance(live[name], list) or len(live[name]) > maximum:
            raise ValueError("too many monitoring rows")
    for row in live["equity"]:
        keys(row, "ts equity")
        stamp(row["ts"])
        number(row["equity"])
    for row in live["orders"]:
        keys(row, "ts market side status price shares")
        stamp(row["ts"])
        if (row["side"] not in {"BUY", "SELL", "REDEEM"} or row["status"] not in {"submitted", "settled", "empty"}
                or not isinstance(row["market"], str) or not re.fullmatch("[A-Za-z0-9_-]{1,100}", row["market"])):
            raise ValueError("invalid order summary")
        number(row["price"])
        number(row["shares"])
    for row in live["strategies"]:
        keys(row, "name run status pnl exposure drawdown last_fill latest tier")
        if (not isinstance(row["name"], str) or not STRATEGY.fullmatch(row["name"]) or row["status"] not in LIVE_STATES or not isinstance(row["run"], str)
                or not re.fullmatch("[A-Za-z0-9_-]{1,100}", row["run"]) or type(row["tier"]) is not int
                or not 1 <= row["tier"] <= 100):
            raise ValueError("invalid strategy summary")
        for metric in ("pnl", "exposure", "drawdown"):
            number(row[metric], nullable=True)
        stamp(row["last_fill"], nullable=True)
        if row["latest"] is not None:
            keys(row["latest"], "ts equity version" if "version" in row["latest"] else "ts equity")
            stamp(row["latest"]["ts"])
            number(row["latest"]["equity"])
            if "version" in row["latest"] and not (isinstance(row["latest"]["version"], str)
                                                   and re.fullmatch("[A-Za-z0-9]{1,64}", row["latest"]["version"])):
                raise ValueError("invalid strategy version")
    return payload


def save(path, payload: dict) -> bool:
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS heartbeat (worker TEXT PRIMARY KEY, ts INTEGER, payload TEXT)")
        result = db.execute(
            "INSERT INTO heartbeat VALUES (?, ?, ?) ON CONFLICT(worker) DO UPDATE "
            "SET ts=excluded.ts, payload=excluded.payload WHERE excluded.ts > heartbeat.ts",
            (payload["worker"], payload["sent_at"], json.dumps(payload, allow_nan=False)),
        )
        return bool(result.rowcount)


def read(path, worker: str, now: int):
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        row = db.execute("SELECT payload FROM heartbeat WHERE worker = ?", (worker,)).fetchone()
    if not row:
        return None
    result = json.loads(row[0])
    result["fresh"] = -30 <= now - result["sent_at"] <= FRESH_SECONDS
    return result
