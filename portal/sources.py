"""Read-only views of paper services and pipeline artifacts."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from . import funnel, telemetry

UNIT = 1_000_000  # the live journals' collateral and shares, in six-decimal base units
RECENT = 120  # equity rows per strategy in each heartbeat: 40 minutes of 20-second polls, so the portal's history
#               bridges a worker outage of that length
SHOWN_POSITIONS = 10
RANGES = {"1h": 3600, "24h": 86_400, "7d": 7 * 86_400, "30d": 30 * 86_400, "all": None}
POINTS = 300  # per series in a chart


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


def plans(view: dict, strategies: list[dict], now: int) -> dict:
    """What the owner can do next with each paper or live record: the tier it would be promoted to and on what basis
    (an approval already recorded, a qualifying trial, or none, which needs a reason), and whether a trial can open."""
    trials, reports, approvals = view.get("trials") or [], view.get("reports") or {}, view.get("approvals") or {}
    active = {s["name"]: s.get("tier") or 0 for s in strategies}
    result = {}
    for record in view.get("records") or []:
        name = record.get("id")
        if record.get("stage") not in ("paper", "live"):
            continue
        tier = active.get(name, 0)
        bases = []
        if record.get("kind") == "options":  # the only kind with a live runner
            bases = [{"basis": "manual" if a.get("manual") else key, "name": key, "capital": a.get("capital_limit"),
                      "loss_limit": a.get("loss_limit"), "reason": a.get("reason")}
                     for key, a in approvals.items() if a.get("qualified_run") == name and a.get("tier") == tier + 1]
            if not bases:
                bases = [{"basis": t["id"], "name": t["id"]} for t in trials
                         if t.get("run") == name and (t.get("tier") or 0) == tier and t["id"] not in approvals
                         and (reports.get(t["id"]) or {}).get("status") == "eligible"]
                bases.append({"basis": "manual", "name": None})
        open_trial = any(t.get("run") == name and t["id"] not in reports
                         and (t.get("start_ts") or 0) + (t.get("duration_s") or 0) > now for t in trials)
        result[name] = {"tier": tier, "next": tier + 1 if bases else None, "bases": bases, "trial": not open_trial,
                        "live": name in active}
    return result


def book_text(value: str, limit: int = 120) -> str:
    """Journal text as the dashboard may show it: one printable line of at most limit characters."""
    return "".join(c for c in " ".join(str(value).split()) if c.isprintable())[:limit]


def book_position(position: dict) -> dict:
    """An open position as the dashboard shows it: the market, the side held, and its cost and last value."""
    target = position.get("target") or {}
    market = " ".join(str(target.get("question") or target.get("slug") or "Unknown market").split())
    market = "".join(c for c in market if c.isprintable())[:120] or "Unknown market"
    return {"market": market, "side": "yes" if position.get("yes") else "no",
            "shares": round(position.get("shares", 0) / UNIT, 6), "cost": round(position["cost"] / UNIT, 6),
            "value": round(position.get("mark", position["cost"]) / UNIT, 6)}


def trades(db) -> dict:
    """Settled fills, and round trips: a market's position from its first buy until it is sold or redeemed to
    nothing, won when the cash it returned exceeds the cash it took."""
    fills = closed = won = 0
    books: dict[str, list[int]] = {}
    for (raw,) in db.execute("SELECT body FROM events WHERE kind = 'order_outcome' ORDER BY rowid"):
        event = json.loads(raw)
        if event.get("status") != "settled":
            continue
        if event.get("side") in ("BUY", "SELL") and event.get("shares_delta"):
            fills += 1
        book = books.setdefault(event.get("condition"), [0, 0])
        book[0] += event.get("shares_delta") or 0
        book[1] += event.get("cash_delta") or 0
        if book[0] <= 0 and event.get("side") in ("SELL", "REDEEM"):
            closed += 1
            won += book[1] > 0
            del books[event.get("condition")]
    return {"fills": fills, "closed": closed, "won": won}


def charted(rows: dict, before: dict, order: list[str], start: int | None, end: int, points: int = POINTS) -> dict:
    """Each strategy's equity and P&L on one time grid from start (its first row when None) to end, with their total.

    The grid has at most `points` buckets; a strategy shows its last row in each, is carried forward between rows and
    from its last row before start, and is None before its first row. `order` lists strategies in the order they
    first reported, which fixes each one's color whatever the range shows."""
    names = [name for name in order if name in rows or name in before]
    names += sorted((set(rows) | set(before)) - set(names))
    if start is None:
        start = min((series[0][0] for series in rows.values() if series), default=end)
    width = max(60, -(-(end - start) // points))
    buckets: dict[int, dict[str, tuple]] = {}
    for name, series in rows.items():
        for row in series:
            buckets.setdefault((row[0] - start) // width, {})[name] = row
    grid = ([-1] if before else []) + sorted(buckets)  # -1: the start of the range, from the rows before it
    carried, ts = dict(before), []
    lines = {name: {"pnl": [], "equity": []} for name in names}
    for index in grid:
        here = buckets.get(index, {})
        carried.update(here)
        ts.append(max((row[0] for row in here.values()), default=start))
        for name in names:
            row = carried.get(name)
            lines[name]["pnl"].append(None if row is None else round(row[2], 6))
            lines[name]["equity"].append(None if row is None else round(row[1], 6))

    def total(key: str) -> list:
        columns = zip(*(lines[name][key] for name in names)) if names else ()
        return [round(sum(v for v in column if v is not None), 6) if any(v is not None for v in column) else None
                for column in columns]

    return {"start": start, "end": end, "ts": ts, "series": lines, "total": {"pnl": total("pnl"), "equity": total("equity")},
            "order": [*order, *(name for name in names if name not in order)]}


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
        }
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.ideas_url = self.env.get("PORTAL_IDEAS_URL", funnel.DEFAULT_URL)
        self.ideas = None  # the last answer of funnel() and when to ask again
        self.ideas_lock = threading.Lock()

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
            result.update(version=snapshot.get("version"), strategy=snapshot.get("strategy"),
                          registry=snapshot.get("registry"), latest=latest, started=snapshot.get("started"),
                          status=status_for(latest["ts"], int(self.clock()), snapshot["halted"]) if latest else "waiting")
            if view == "equity":
                result["equity"] = self.paper_request(url, token, "equity", run, limit=300)
            if view == "activity":
                result["fills"] = self.paper_request(url, token, "fills", run, limit=30)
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
            primary = views.get("original") or {}
            records = primary.get("records") or []
            trials = primary.get("trials") or []
            trial = next((t for t in trials if t.get("id") == trial_id), trials[-1] if trials else None)
            names = {name: r["id"] for r in records for name in (r["id"], *(r.get("aliases") or []))}
            run = names.get(run, run) if run is not None else trial["run"] if trial else "options"
            pending = [pool.submit(self.paper_run, key, run, view if selected == key else "summary") for key in self.paper]
            trial_key = next((k for k, (service, *_) in self.paper.items() if trial and service == trial.get("service")), None)
            observed = pool.submit(self.paper_run, trial_key, trial["run"], "summary") if trial_key and trial["run"] != run else None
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
            live = self.live()
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            live = {}
        worker = live.get("worker") or {}
        if trial and trial.get("tier"):  # a live tier's trial observes the strategy's journal, through the worker's heartbeat
            summary = next((s for s in live.get("strategies") or [] if s.get("name") == trial["run"]), None)
            latest = (summary or {}).get("latest")
            trial_run = summary and {"key": "live", "service": trial.get("service"), "run": trial["run"],
                                     "status": summary["status"], "latest": latest,
                                     "strategy": {"version": (latest or {}).get("version")}}
        return {"runs": results, "run": run, "trial_run": trial_run, "trial": trial,
                "trials": [t["id"] for t in trials], "evidence": evidence,
                "plans": plans(primary, live.get("strategies") or [], int(self.clock())),
                "approval": (primary.get("approvals") or {}).get(trial["id"]) if trial else None,
                "records": records, "services": services, "log": (primary.get("log") or [])[-10:][::-1],
                "venue": worker.get("preflight") if worker.get("fresh") else None, "now": int(self.clock())}

    def live(self, orders: bool = False, span: str | None = None) -> dict:
        """The live strategies' books as the worker last reported them; with a span (a key of RANGES), also their
        equity and P&L history over it."""
        worker = self.env.get("PORTAL_WORKER_ID")
        snapshot = telemetry.read(self.data / "worker-telemetry.sqlite", worker, int(self.clock())) if worker else None
        result = self.local_live(orders) if snapshot is None else self.reported(snapshot, worker, orders)
        if span is not None:
            result["history"] = self.history(worker if snapshot else None, span, result["strategies"])
        for strategy in result["strategies"]:
            strategy.pop("recent", None)
        return result

    def history(self, worker: str | None, span: str, strategies: list[dict]) -> dict:
        now, seconds = int(self.clock()), RANGES[span]
        since = now - seconds if seconds else None
        if worker:
            rows, before, order = telemetry.history(self.data / "worker-telemetry.sqlite", worker, since)
        else:  # no worker: the rows the local journals hold
            rows = {s["name"]: [tuple(r) for r in s.get("recent") or [] if since is None or r[0] >= since] for s in strategies}
            before, order = {}, [s["name"] for s in strategies]
        return {"range": span, **charted({k: v for k, v in rows.items() if v}, before, order, since, now)}

    def reported(self, snapshot: dict, worker: str, orders: bool) -> dict:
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
        result["pause_requests"] = {r["strategy"]: r["requested_at"]
                                    for r in telemetry.pending(self.data / "worker-telemetry.sqlite", worker)}
        return result

    def operator(self) -> dict:
        """The passkey the worker trusts, one registered here awaiting installation, and the operator's actions:
        those waiting for the worker and the worker's latest results, newest first."""
        worker = self.env.get("PORTAL_WORKER_ID")
        if not worker:
            return {"connected": False, "passkey": None, "registered": None, "pending": [], "results": []}
        path = self.data / "worker-telemetry.sqlite"
        snapshot = telemetry.read(path, worker, int(self.clock()))
        reported = (snapshot or {}).get("operator") or {}
        return {"connected": bool(snapshot and snapshot["fresh"]), "passkey": reported.get("passkey"),
                "results": (reported.get("results") or [])[::-1], **telemetry.operator_view(path, worker)}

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
        """One strategy's book: its summary, equity rows (oldest first) and recent order activity, or None before
        activation. The summary carries its last RECENT equity rows with the P&L of each, against the capital
        allocated to the book when the row was taken."""
        uri = path.resolve().as_uri() + "?mode=ro"
        db = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            state = db.execute("SELECT body FROM state WHERE id = 1").fetchone()
            if not state:
                return None
            state = json.loads(state[0])
            numbered = [(rowid, json.loads(body)) for rowid, body in db.execute(
                "SELECT rowid, body FROM events WHERE kind = 'equity' ORDER BY rowid DESC LIMIT 300")][::-1]
            rows = [row for _, row in numbered]
            latest = rows[-1] if rows else None
            funding = state.get("funding", 0) / UNIT
            allocations = [(rowid, json.loads(body).get("allocated")) for rowid, body in db.execute(
                "SELECT rowid, body FROM events WHERE kind = 'activation' ORDER BY rowid")]
            exact = bool(allocations) and all(type(amount) is int for _, amount in allocations)

            def funded(rowid: int) -> float:
                return sum(a for r, a in allocations if r < rowid) / UNIT if exact else funding

            recent = [[row["ts"], round(row["equity"], 6), round(row["equity"] - funded(rowid), 6)]
                      for rowid, row in numbered[-RECENT:]]
            first = db.execute("SELECT body FROM events WHERE kind = 'equity' ORDER BY rowid LIMIT 1").fetchone()
            held = [book_position(position) for position in state.get("positions", {}).values()]
            held.sort(key=lambda position: -position["cost"])
            exposure = sum(p["cost"] for p in state.get("positions", {}).values()) / UNIT
            equity = latest["equity"] if latest else None
            status = status_for(latest["ts"], int(self.clock()), bool(state["halt"])) if latest else "waiting"
            if state["pending"] and status == "running":
                status = "reconciling"
            pnl = round(equity - funding, 2) if equity is not None else None
            drawdown = round(max(0, state["peak"] / UNIT - equity), 2) if equity is not None else None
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
                                     "shares": abs(event.get("shares_delta", 0)) / UNIT})
                if last_fill is not None and (not orders or len(activity) >= 35):
                    break
            plan = state.get("plan") or {}
            return ({"name": name, "run": state["run"], "status": status, "pnl": pnl, "exposure": exposure,
                     "drawdown": drawdown, "last_fill": last_fill, "latest": latest, "tier": plan.get("tier"),
                     "funding": round(funding, 6), "capital": plan.get("capital_limit"),
                     "loss_limit": plan.get("loss_limit"), "cash": round(state.get("cash", 0) / UNIT, 6),
                     "unrealized": round(sum(p["value"] - p["cost"] for p in held), 6), "open": len(held),
                     "positions": held[:SHOWN_POSITIONS], "trades": trades(db),
                     "since": json.loads(first[0])["ts"] if first else None, "recent": recent,
                     "halt": book_text(state.get("halt") or "") or None},
                    rows, activity)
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

    def fetch_text(self, url: str, limit: int) -> str:
        if urlsplit(url).scheme != "https":
            raise ValueError("expected an HTTPS address")
        with self.opener.open(Request(url, headers={"User-Agent": "polytrading-portal"}), timeout=6) as response:
            data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("response too large")
        return data.decode()

    def funnel(self) -> dict:
        """The idea funnel from the research notes, re-read every five minutes. A failed read keeps the last
        good copy and says so; with none it is unavailable."""
        if not self.ideas_url:
            return {"status": "unconfigured", "stages": [], "pool": {}, "fetched": None}
        now = int(self.clock())
        with self.ideas_lock:
            if self.ideas and now < self.ideas[1]:
                return self.ideas[0]
            previous = self.ideas[0] if self.ideas else None
            try:
                stages = funnel.parse(self.fetch_text(self.ideas_url, funnel.MAX_BYTES))
                if not stages:
                    raise ValueError("no funnel tables")
                result = {"status": "available", "stages": stages, "pool": funnel.pool_states(stages), "fetched": now}
                self.ideas = (result, now + 300)
            except (URLError, OSError, ValueError):
                result = {**previous, "status": "stale"} if previous and previous["stages"] else {
                    "status": "unavailable", "stages": [], "pool": {}, "fetched": None}
                self.ideas = (result, now + 60)
            return result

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
