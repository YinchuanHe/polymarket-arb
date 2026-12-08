"""Bounded execution snapshots received from the independently hosted worker, and what the portal relays to it.

Each heartbeat carries every live strategy's book and its latest equity rows; the rows are kept here at one per
minute, so the dashboard can chart any range.

A pause asked on the portal is stored here and sent to the worker in the answer to each heartbeat until a
heartbeat shows that strategy paused by that request. An action signed with the owner's passkey (promote, resume,
re-activate, open a trial) is stored and sent the same way until a heartbeat reports its result. The portal cannot check or
forge those signatures: the worker checks them against the passkey installed on it over SSH. A passkey registered
here waits for that installation.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing

MAX_BYTES = 160_000
PATH = "/api/worker-telemetry"
FRESH_SECONDS = 120
STRATEGY = re.compile(r"Options|[a-z0-9][a-z0-9-]{0,39}")  # a registry record id, or the first layout's single journal
LIVE_STATES = {"unconfigured", "waiting", "running", "halted", "stale", "reconciling", "paused", "stopped"}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")  # a registry record or trial id
B64URL = re.compile(r"[A-Za-z0-9_-]+")
HEX = re.compile(r"[0-9a-f]{64}")
ACTIONS = {"promote", "resume", "reactivate", "trial"}
RESULTS = ACTIONS | {"score", "reconcile"}  # reconcile was retired, but older results still name it
P256 = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")  # SPKI header of a P-256 public key
MAX_PENDING = 10
SUMMARY = "name run status pnl exposure drawdown last_fill latest tier"
BOOK = {"paused", "funding", "capital", "loss_limit", "cash", "unrealized", "open", "positions", "trades", "since", "recent",
        "reactivate", "halt"}
VERSION = re.compile(r"[0-9a-f]{16}")
MARKET = re.compile(r"[^\x00-\x1f\x7f]{1,120}")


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

    keys(payload, "worker sent_at preflight live" + (" operator" if "operator" in payload else ""))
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
        extra = set(row) - set(SUMMARY.split()) if isinstance(row, dict) else set()
        if not extra <= BOOK:
            raise ValueError("unexpected monitoring fields")
        keys(row, " ".join([SUMMARY, *sorted(extra)]))
        book(row, stamp, number)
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
    operator = payload.get("operator")
    if operator is not None:
        keys(operator, "passkey results")
        if operator["passkey"] is not None:
            keys(operator["passkey"], "credential_id")
            credential = operator["passkey"]["credential_id"]
            if not isinstance(credential, str) or not 16 <= len(credential) <= 1400 or not B64URL.fullmatch(credential):
                raise ValueError("invalid passkey")
        if not isinstance(operator["results"], list) or len(operator["results"]) > 20:
            raise ValueError("too many operator results")
        for row in operator["results"]:
            keys(row, "id kind subject status detail at")
            if (not isinstance(row["id"], str) or not HEX.fullmatch(row["id"]) or row["kind"] not in RESULTS
                    or not isinstance(row["subject"], str) or not (row["subject"] == "-" or NAME.fullmatch(row["subject"]))
                    or row["status"] not in {"done", "failed"} or not isinstance(row["detail"], str)
                    or len(row["detail"]) > 400):
                raise ValueError("invalid operator result")
            stamp(row["at"])
    return payload


def book(row: dict, stamp, number) -> None:
    """Check the optional fields of a strategy's book in a heartbeat."""
    for key in ("funding", "cash"):
        if key in row:
            number(row[key])
    for key in ("capital", "loss_limit", "unrealized"):
        if key in row:
            number(row[key], nullable=True)
    if "since" in row:
        stamp(row["since"], nullable=True)
    if "open" in row and (type(row["open"]) is not int or not 0 <= row["open"] <= 10_000):
        raise ValueError("invalid strategy summary")
    version = row.get("reactivate")
    if version is not None and not (isinstance(version, str) and VERSION.fullmatch(version)):
        raise ValueError("invalid strategy version")
    if row.get("halt") is not None and not (isinstance(row["halt"], str) and MARKET.fullmatch(row["halt"])):
        raise ValueError("invalid strategy summary")
    if "trades" in row:
        counts = row["trades"]
        if (not isinstance(counts, dict) or set(counts) != {"fills", "closed", "won"}
                or any(type(v) is not int or not 0 <= v <= 10_000_000 for v in counts.values())
                or counts["won"] > counts["closed"]):
            raise ValueError("invalid strategy summary")
    if "positions" in row:
        if not isinstance(row["positions"], list) or len(row["positions"]) > 10:
            raise ValueError("too many monitoring rows")
        for position in row["positions"]:
            if (not isinstance(position, dict) or set(position) != {"market", "side", "shares", "cost", "value"}
                    or not isinstance(position["market"], str) or not MARKET.fullmatch(position["market"])
                    or position["side"] not in ("yes", "no")):
                raise ValueError("invalid position summary")
            for key in ("shares", "cost", "value"):
                number(position[key])
    if "recent" in row:
        if not isinstance(row["recent"], list) or len(row["recent"]) > 120:
            raise ValueError("too many monitoring rows")
        for point in row["recent"]:
            if not isinstance(point, list) or len(point) != 3:
                raise ValueError("invalid equity row")
            stamp(point[0])
            number(point[1])
            number(point[2])


def save(path, payload: dict) -> bool:
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS heartbeat (worker TEXT PRIMARY KEY, ts INTEGER, payload TEXT)")
        result = db.execute(
            "INSERT INTO heartbeat VALUES (?, ?, ?) ON CONFLICT(worker) DO UPDATE "
            "SET ts=excluded.ts, payload=excluded.payload WHERE excluded.ts > heartbeat.ts",
            (payload["worker"], payload["sent_at"], json.dumps(payload, allow_nan=False)),
        )
        return bool(result.rowcount)


def _history(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS history (worker TEXT, strategy TEXT, minute INTEGER, ts INTEGER, "
               "equity REAL, pnl REAL, PRIMARY KEY (worker, strategy, minute))")


def record_history(path, payload: dict) -> None:
    """Keep a validated heartbeat's equity rows, the latest of each minute per strategy."""
    rows = [(payload["worker"], strategy["name"], ts // 60, ts, equity, pnl)
            for strategy in payload["live"]["strategies"] for ts, equity, pnl in strategy.get("recent") or []]
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        _history(db)
        db.executemany("INSERT INTO history VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(worker, strategy, minute) DO UPDATE "
                       "SET ts=excluded.ts, equity=excluded.equity, pnl=excluded.pnl WHERE excluded.ts > history.ts", rows)


def history(path, worker: str, since: int | None) -> tuple[dict, dict, list[str]]:
    """Each strategy's equity rows (ts, equity, P&L) from since on, its last row before since, and the strategies in
    the order they first reported, which fixes each one's chart color."""
    if not path.is_file():
        return {}, {}, []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'history'").fetchone():
            return {}, {}, []
        rows, before = {}, {}
        for strategy, ts, equity, pnl in db.execute(
                "SELECT strategy, ts, equity, pnl FROM history WHERE worker = ? AND ts >= ? ORDER BY ts",
                (worker, since or 0)):
            rows.setdefault(strategy, []).append((ts, equity, pnl))
        if since:  # SQLite takes the other columns from the row holding MAX(ts)
            for strategy, ts, equity, pnl in db.execute(
                    "SELECT strategy, MAX(ts), equity, pnl FROM history WHERE worker = ? AND ts < ? GROUP BY strategy",
                    (worker, since)):
                before[strategy] = (ts, equity, pnl)
        order = [name for (name,) in db.execute(
            "SELECT strategy FROM history WHERE worker = ? GROUP BY strategy ORDER BY MIN(ts), strategy", (worker,))]
    return rows, before, order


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
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'heartbeat'").fetchone():
            return None  # nothing received yet: the file holds only what the portal stored
        row = db.execute("SELECT payload FROM heartbeat WHERE worker = ?", (worker,)).fetchone()
    if not row:
        return None
    result = json.loads(row[0])
    result["fresh"] = -30 <= now - result["sent_at"] <= FRESH_SECONDS
    return result


def _tables(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS action (id TEXT PRIMARY KEY, worker TEXT, kind TEXT, strategy TEXT, "
               "body TEXT, assertion TEXT, created_at INTEGER, done_at INTEGER)")
    db.execute("CREATE TABLE IF NOT EXISTS passkey (slot INTEGER PRIMARY KEY CHECK (slot = 1), credential_id TEXT, "
               "public_key TEXT, registered_at INTEGER)")


def decode(value, limit: int) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not B64URL.fullmatch(value):
        raise ValueError("expected base64url text")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def register_passkey(path, credential_id: str, public_key: str, now: int) -> str:
    """Keep a passkey the owner registered in the browser until it is installed on the worker. Returns its fingerprint."""
    if len(decode(credential_id, 1400)) < 16:
        raise ValueError("invalid credential id")
    key = decode(public_key, 200)
    if len(key) != 91 or not key.startswith(P256) or key[26] != 4:
        raise ValueError("the passkey must be a P-256 key")
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        _tables(db)
        db.execute("INSERT OR REPLACE INTO passkey VALUES (1, ?, ?, ?)", (credential_id, public_key, now))
    return fingerprint(public_key)


def fingerprint(public_key: str) -> str:
    return hashlib.sha256(decode(public_key, 200)).hexdigest()[:16]


def store_action(path, worker: str, text: str, assertion: dict, now: int) -> str:
    """Keep a signed action for the worker. Returns its id, the SHA-256 of its text, as the worker computes it."""
    if not isinstance(text, str) or not 0 < len(text) <= 2000:
        raise ValueError("invalid action")
    action = json.loads(text)
    if (not isinstance(action, dict) or action.get("kind") not in ACTIONS or not isinstance(action.get("strategy"), str)
            or not NAME.fullmatch(action["strategy"])):
        raise ValueError("invalid action")
    if (not isinstance(assertion, dict) or set(assertion) != {"credential_id", "authenticator_data", "client_data", "signature"}
            or not all(isinstance(v, str) and 0 < len(v) <= 2048 and B64URL.fullmatch(v) for v in assertion.values())):
        raise ValueError("invalid signature")
    action_id = hashlib.sha256(text.encode()).hexdigest()
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        _tables(db)
        waiting = db.execute("SELECT COUNT(*) FROM action WHERE worker = ? AND done_at IS NULL", (worker,)).fetchone()[0]
        if waiting >= MAX_PENDING:
            raise OverflowError("too many actions are waiting for the worker")
        db.execute("INSERT INTO action VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                   (action_id, worker, action["kind"], action["strategy"], text, json.dumps(assertion), now))
    return action_id


def actions_for(path, worker: str, applied_by: dict | None = None) -> list[dict]:
    """The signed actions the worker has not reported on, oldest first. With a validated heartbeat, first marks the
    ones it reports done."""
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        _tables(db)
        for row in ((applied_by or {}).get("operator") or {}).get("results", []):
            db.execute("UPDATE action SET done_at = ? WHERE worker = ? AND id = ? AND done_at IS NULL",
                       (applied_by["sent_at"], worker, row["id"]))
        rows = db.execute("SELECT id, body, assertion FROM action WHERE worker = ? AND done_at IS NULL "
                          "ORDER BY created_at", (worker,)).fetchall()
    return [{"id": i, "action": body, "assertion": json.loads(assertion)} for i, body, assertion in rows]


def operator_view(path, worker: str) -> dict:
    """The passkey waiting to be installed and the actions waiting for the worker, as the portal's pages show them."""
    with closing(sqlite3.connect(path, timeout=2)) as db, db:
        _tables(db)
        key = db.execute("SELECT credential_id, public_key, registered_at FROM passkey").fetchone()
        rows = db.execute("SELECT id, kind, strategy, created_at FROM action WHERE worker = ? AND done_at IS NULL "
                          "ORDER BY created_at", (worker,)).fetchall()
    registered = key and {"credential_id": key[0], "public_key": key[1], "registered_at": key[2],
                          "fingerprint": fingerprint(key[1])}
    return {"registered": registered or None,
            "pending": [{"id": i, "kind": k, "strategy": s, "created_at": t} for i, k, s, t in rows]}
