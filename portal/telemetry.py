"""Bounded execution snapshots received from the independently hosted worker, and the pauses asked of it.

A pause asked on the portal is stored here and sent to the worker in the answer to each heartbeat until a
heartbeat shows that strategy paused by that request. The portal can only ask for pauses: resuming is done
on the operator's machine.
"""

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
LIVE_STATES = {"unconfigured", "waiting", "running", "halted", "stale", "reconciling", "paused"}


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
        keys(row, "name run status pnl exposure drawdown last_fill latest tier" + (" paused" if "paused" in row else ""))
        pause = row.get("paused")
        if pause is not None:
            keys(pause, "by requested_at since")
            if pause["by"] not in {"portal", "operator"}:
                raise ValueError("invalid pause")
            stamp(pause["requested_at"], nullable=True)
            stamp(pause["since"])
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


def request_pause(path, worker: str, strategy: str, now: int) -> int:
    """Ask the worker to pause a strategy. A request it has not applied yet keeps its time; returns that time."""
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS pause (worker TEXT, strategy TEXT, requested_at INTEGER, "
                   "applied_at INTEGER, PRIMARY KEY (worker, strategy))")
        db.execute("INSERT INTO pause VALUES (?, ?, ?, NULL) ON CONFLICT(worker, strategy) DO UPDATE "
                   "SET requested_at=excluded.requested_at, applied_at=NULL WHERE applied_at IS NOT NULL",
                   (worker, strategy, now))
        return db.execute("SELECT requested_at FROM pause WHERE worker = ? AND strategy = ?", (worker, strategy)).fetchone()[0]


def pending(path, worker: str, applied_by: dict | None = None) -> list[dict]:
    """The pauses the worker has not applied yet, oldest first. With a validated heartbeat, first marks those it shows applied."""
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS pause (worker TEXT, strategy TEXT, requested_at INTEGER, "
                   "applied_at INTEGER, PRIMARY KEY (worker, strategy))")
        for row in (applied_by or {}).get("live", {}).get("strategies", []):
            at = (row.get("paused") or {}).get("requested_at")
            if at is not None:
                db.execute("UPDATE pause SET applied_at = ? WHERE worker = ? AND strategy = ? AND requested_at = ? "
                           "AND applied_at IS NULL", (applied_by["sent_at"], worker, row["name"], at))
        rows = db.execute("SELECT strategy, requested_at FROM pause WHERE worker = ? AND applied_at IS NULL "
                          "ORDER BY requested_at", (worker,)).fetchall()
    return [{"strategy": strategy, "requested_at": at} for strategy, at in rows]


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
