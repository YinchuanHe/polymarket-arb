"""Read-only views of paper services and pipeline artifacts."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import telemetry


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, destination):
        return None


def json_lines(path: Path):
    with path.open() as stream:
        for line in stream:
            if line.strip():
                yield json.loads(line)


def status_for(stamp: int, now: int, halted: bool = False) -> str:
    return "halted" if halted else "running" if -30 <= now - stamp <= 120 else "stale"


class Sources:
    def __init__(self, data: Path, env=None, clock=time.time):
        self.data = data
        self.env = os.environ if env is None else env
        self.clock = clock
        self.paper = {
            "original": ("paper-trials", self.env.get("PORTAL_ORIGINAL_URL"), self.env.get("PORTAL_ORIGINAL_TOKEN")),
            "isolated": ("paper-validation", self.env.get("PORTAL_ISOLATED_URL"), self.env.get("PORTAL_ISOLATED_TOKEN")),
        }
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.trial = json.loads(self.env.get("PORTAL_TRIAL", "null"))

    def paper_request(self, origin: str, token: str, route: str, run: str, **query):
        address = urlsplit(origin)
        if address.username or address.password or address.path not in ("", "/") or address.query or address.fragment:
            raise ValueError("expected a status origin")
        private = address.hostname and address.hostname.endswith(".railway.internal")
        local = address.hostname in {"localhost", "127.0.0.1", "::1"}
        if not address.hostname or not (address.scheme == "https" or (address.scheme == "http" and (private or local))):
            raise ValueError("expected a private or HTTPS status origin")
        url = f"{origin.rstrip('/')}/{route}?{urlencode({'run': run, **query})}"
        request = Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        with self.opener.open(request, timeout=6) as response:
            payload = response.read(2_000_001)
        if len(payload) > 2_000_000:
            raise ValueError("status response too large")
        return json.loads(payload)

    def paper_run(self, key: str, run: str, view: str) -> dict:
        service, url, token = self.paper[key]
        result = {"key": key, "service": service, "run": run, "status": "unconfigured",
                  "latest": None, "equity": [], "fills": [], "positions": []}
        if not url or not token:
            return result
        result["status"] = "unavailable"
        try:
            snapshot = self.paper_request(url, token, "status", run)
            latest = snapshot["latest"]
            result.update(version=snapshot.get("version"), latest=latest, started=snapshot.get("started"),
                          status=status_for(latest["ts"], int(self.clock()), snapshot["halted"]) if latest else "waiting")
            if view == "equity":
                result["equity"] = self.paper_request(url, token, "equity", run, limit=300)
            if view == "activity":
                result["fills"] = self.paper_request(url, token, "fills", run, limit=30)
                result["positions"] = [b for b in snapshot.get("books", []) if abs(b.get("pos") or 0) > 1e-9][:40]
        except (URLError, OSError, ValueError, KeyError, TypeError):
            result["feed_warning"] = "Paper data could not be refreshed."
        return result

    def trials(self, selected: str, run: str, view: str) -> dict:
        with ThreadPoolExecutor(max_workers=3) as pool:
            pending = [pool.submit(self.paper_run, key, run, view if selected == key else "summary") for key in self.paper]
            original = pool.submit(self.paper_run, "original", "options", "summary") if run != "options" else None
            results = [job.result() for job in pending]
            original_options = original.result() if original else results[0]
        evidence = None
        if self.trial:
            path = self.data / "trials" / "options-report.json"
            if path.is_file():
                report = json.loads(path.read_text())
                trial = report.get("trial", {})
                if (trial.get("start_ts") == self.trial["start_ts"] and trial.get("version") == self.trial["version"]
                        and trial.get("run") == self.trial["run"]):
                    evidence = {k: report.get(k) for k in ("status", "net_pnl", "max_drawdown", "reasons")}
        return {"runs": results, "original": original_options, "trial": self.trial, "evidence": evidence, "now": int(self.clock())}

    def live(self, orders: bool = False) -> dict:
        worker = self.env.get("PORTAL_WORKER_ID")
        snapshot = telemetry.read(self.data / "worker-telemetry.sqlite", worker, int(self.clock())) if worker else None
        if snapshot is None:
            return self.local_live(orders)
        result = snapshot["live"]
        if not snapshot["fresh"]:
            if result["status"] in {"running", "reconciling"}:
                result["status"] = "stale"
                for strategy in result["strategies"]:
                    strategy["status"] = "stale"
            else:
                result["status"] = "waiting"
        if not orders:
            result["orders"] = []
        result["worker"] = {k: snapshot[k] for k in ("worker", "sent_at", "preflight", "fresh")}
        return result

    def local_live(self, orders: bool = False) -> dict:
        path = self.data / "options-live" / "options.sqlite"
        if not path.is_file():
            return {"status": "unconfigured", "strategies": [], "equity": [], "orders": []}
        uri = path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            state = db.execute("SELECT body FROM state WHERE id = 1").fetchone()
            if not state:
                return {"status": "waiting", "strategies": [], "equity": [], "orders": []}
            state = json.loads(state[0])
            rows = [json.loads(row[0]) for row in db.execute(
                "SELECT body FROM events WHERE kind = 'equity' ORDER BY rowid DESC LIMIT 300")]
            latest = rows[0] if rows else None
            exposure = sum(p["cost"] for p in state["positions"].values()) / 1_000_000
            equity = latest["equity"] if latest else None
            status = status_for(latest["ts"], int(self.clock()), bool(state["halt"])) if latest else "waiting"
            if state["pending"] and status == "running":
                status = "reconciling"
            pnl = round(equity - state["funding"] / 1_000_000, 2) if equity is not None else None
            drawdown = round(max(0, state["peak"] / 1_000_000 - equity), 2) if equity is not None else None
            activity = []
            last_fill = None
            for kind, raw in db.execute("SELECT kind, body FROM events WHERE kind IN ('order_intent', 'order_outcome') ORDER BY rowid DESC"):
                event = json.loads(raw)
                filled = kind == "order_outcome" and event.get("shares_delta") and event.get("side") in {"BUY", "SELL"}
                if filled and last_fill is None:
                    last_fill = event["ts"]
                if orders and len(activity) < 35:
                    activity.append({"ts": event["ts"], "market": event.get("condition"), "side": event["side"],
                                     "status": event.get("status", "submitted"), "price": event["price"],
                                     "shares": abs(event.get("shares_delta", 0)) / 1_000_000})
                if last_fill is not None and (not orders or len(activity) >= 35):
                    break
            return {"status": status, "equity": rows[::-1], "orders": activity, "strategies": [
                {"name": "Options", "run": state["run"], "status": status, "pnl": pnl, "exposure": exposure,
                 "drawdown": drawdown, "last_fill": last_fill, "latest": latest, "tier": state["plan"]["tier"]}
            ]}
        finally:
            db.close()

    def discovery(self) -> dict:
        paths = sorted(self.data.glob("scans-*.jsonl"))
        if not paths:
            return {"status": "unconfigured", "scan": None}
        latest = None
        for latest in json_lines(paths[-1]):
            pass
        if latest:
            latest = {k: latest.get(k) for k in ("ts", "events", "markets", "candidates", "opportunities",
                                                 "unsafe_flags", "maker_watchlist")}
        return {"status": "available" if latest else "waiting", "scan": latest}

    def backtests(self) -> dict:
        results = []
        paths = sorted((self.data / "replay").glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for path in paths[:20]:
            rows = fills = 0
            kind = "unknown"
            for row in json_lines(path):
                rows += 1
                if "fills" in row:
                    kind = "maker"
                    fills += len(row["fills"])
                elif "res" in row:
                    kind = "complete-set"
            results.append({"name": path.stem, "kind": kind, "rows": rows,
                            "fills": fills if kind == "maker" else None, "updated": int(path.stat().st_mtime)})
        return {"status": "available" if results else "unconfigured", "results": results}
