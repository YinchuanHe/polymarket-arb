"""Read-only views of paper services and pipeline artifacts."""

from __future__ import annotations

import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError, URLError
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


def combined(series: list[list[dict]]) -> list[dict]:
    """Total live equity at each snapshot once every strategy has reported one; the newest 300 points."""
    series = [rows for rows in series if rows]
    if len(series) < 2:
        return series[0] if series else []
    latest, total = {}, []
    for ts, index, equity in sorted((row["ts"], i, row["equity"]) for i, rows in enumerate(series) for row in rows):
        latest[index] = equity
        if len(latest) == len(series):
            if total and total[-1]["ts"] == ts:
                total.pop()
            total.append({"ts": ts, "equity": round(sum(latest.values()), 6)})
    return total[-300:]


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

    def paper_run(self, key: str, run: str, view: str, aliases=()) -> dict:
        """One paper run. A service on code older than the registry knows a record only by its aliases."""
        service, url, token = self.paper[key]
        result = {"key": key, "service": service, "run": run, "status": "unconfigured",
                  "latest": None, "equity": [], "fills": [], "positions": []}
        if not url or not token:
            return result
        result["status"] = "unavailable"
        try:
            names = [run, *aliases]
            for n, name in enumerate(names):
                try:
                    snapshot = self.paper_request(url, token, "status", name)
                    break
                except HTTPError as error:
                    if error.code != 404 or n == len(names) - 1:
                        raise
            latest = snapshot["latest"]
            result.update(version=snapshot.get("version"), strategy=snapshot.get("strategy"),
                          registry=snapshot.get("registry"), latest=latest, started=snapshot.get("started"),
                          status=status_for(latest["ts"], int(self.clock()), snapshot["halted"]) if latest else "waiting")
            if view == "equity":
                result["equity"] = self.paper_request(url, token, "equity", name, limit=300)
            if view == "activity":
                result["fills"] = self.paper_request(url, token, "fills", name, limit=30)
                result["positions"] = [b for b in snapshot.get("books", []) if abs(b.get("pos") or 0) > 1e-9][:40]
        except (URLError, OSError, ValueError, KeyError, TypeError):
            result["feed_warning"] = "Paper data could not be refreshed."
        return result

    def registry(self, key: str) -> dict | None:
        """The registry snapshot a paper service runs, or None when it cannot be read."""
        service, url, token = self.paper[key]
        if not url or not token:
            return None
        try:
            view = self.paper_request(url, token, "registry", "")
            return view if isinstance(view, dict) and isinstance(view.get("records"), list) else None
        except (URLError, OSError, ValueError, KeyError, TypeError):
            return None

    def trials(self, selected: str, run: str | None, view: str, trial_id: str | None = None) -> dict:
        with ThreadPoolExecutor(max_workers=4) as pool:
            views = dict(zip(self.paper, pool.map(self.registry, self.paper)))
            primary = views.get("original") or views.get("isolated") or {}
            records = primary.get("records") or []
            trials = primary.get("trials") or []
            trial = next((t for t in trials if t.get("id") == trial_id), trials[-1] if trials else None)
            names = {name: r["id"] for r in records for name in (r["id"], *(r.get("aliases") or []))}
            run = names.get(run, run) if run is not None else trial["run"] if trial else "options"
            known = {r["id"]: [a for a in r.get("aliases") or [] if a] for r in records}

            def aliases(key: str, name: str) -> list[str]:  # only for a service that serves no registry yet
                return [] if views.get(key) else known.get(name, [])

            pending = [pool.submit(self.paper_run, key, run, view if selected == key else "summary", aliases(key, run))
                       for key in self.paper]
            trial_key = next((k for k, (service, *_) in self.paper.items() if trial and service == trial.get("service")), None)
            observed = (pool.submit(self.paper_run, trial_key, trial["run"], "summary", aliases(trial_key, trial["run"]))
                        if trial_key and trial["run"] != run else None)
            results = [job.result() for job in pending]
            trial_run = observed.result() if observed else next((r for r in results if r["key"] == trial_key), None)
        report = (primary.get("reports") or {}).get(trial["id"]) if trial else None
        evidence = None
        if report:
            evidence = {k: report.get(k) for k in ("status", "net_pnl", "max_drawdown", "reasons")}
            evidence["pnl"] = (report.get("opened_in_window") or {}).get("pnl", report.get("net_pnl"))
        services = {key: {"service": self.paper[key][0], "commit": v.get("commit"), "error": v.get("error"),
                          "running": v.get("running") or [], "refused": v.get("refused") or {}}
                    for key, v in views.items() if v}
        try:
            worker = self.live().get("worker") or {}
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            worker = {}
        return {"runs": results, "run": run, "trial_run": trial_run, "trial": trial,
                "trials": [t["id"] for t in trials], "evidence": evidence,
                "approval": (primary.get("approvals") or {}).get(trial["id"]) if trial else None,
                "records": records, "services": services, "log": (primary.get("log") or [])[-10:][::-1],
                "venue": worker.get("preflight") if worker.get("fresh") else None, "now": int(self.clock())}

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

    def journals(self) -> list[tuple[str, Path]]:
        """Live journals: one per strategy at live/<id>/options.sqlite, and the first layout's single journal."""
        found = [("Options", self.data / "options-live" / "options.sqlite")]
        found += [(path.parent.name, path) for path in sorted((self.data / "live").glob("*/options.sqlite"))]
        return [(name, path) for name, path in found if path.is_file()]

    def local_live(self, orders: bool = False) -> dict:
        journals = self.journals()
        if not journals:
            return {"status": "unconfigured", "strategies": [], "equity": [], "orders": []}
        strategies, series, activity = [], [], []
        for name, path in journals:
            read = self.journal(name, path, orders)
            if read is not None:
                strategies.append(read[0])
                series.append(read[1])
                activity += read[2]
        if not strategies:
            return {"status": "waiting", "strategies": [], "equity": [], "orders": []}
        states = {strategy["status"] for strategy in strategies}
        status = next(state for state in ("halted", "reconciling", "stale", "running", "waiting") if state in states)
        activity.sort(key=lambda event: event["ts"], reverse=True)
        return {"status": status, "equity": combined(series), "orders": activity[:35], "strategies": strategies}

    def journal(self, name: str, path: Path, orders: bool):
        """One strategy's summary, equity rows (oldest first) and recent order activity, or None before activation."""
        uri = path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            state = db.execute("SELECT body FROM state WHERE id = 1").fetchone()
            if not state:
                return None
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
            return ({"name": name, "run": state["run"], "status": status, "pnl": pnl, "exposure": exposure,
                     "drawdown": drawdown, "last_fill": last_fill, "latest": latest, "tier": state["plan"]["tier"]},
                    rows[::-1], activity)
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
