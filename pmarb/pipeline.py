"""Move strategies through the pipeline by changing the registry, never the code.

Each command that changes something edits the registry branch (pmarb/source.py) in a temporary git
worktree, checks the whole registry, appends a line to its log and pushes one commit. The paper
services pick the commit up within their sync interval. Nothing here places orders or touches a wallet:
a live tier starts only when the operator activates it on the execution host (pmarb/live_options.py).

    python -m pmarb.pipeline show                                # records, trials, reports, approvals, recent log
    python -m pmarb.pipeline check [--registry DIR]              # check a registry without changing it
    python -m pmarb.pipeline add RECORD.json                     # a new strategy record
    python -m pmarb.pipeline retune opt1 opt2 edge_in=0.06       # a new paper record from another's params
    python -m pmarb.pipeline stage opt2 retired                  # start or stop paper trading a record
    python -m pmarb.pipeline stage opt1 live                     # allow live trading under an activated tier
    python -m pmarb.pipeline trial-start opt1-w3 opt1 --hours 72 --scoring opened_in_window
    python -m pmarb.pipeline trial-score opt1-w3                 # assess a finished trial and record the report
    python -m pmarb.pipeline approve opt1-w3 --capital 100 --loss-limit 20
    python -m pmarb.pipeline promote opt1 --capital 100 --loss-limit 20 --reason "..."   # the owner, without a trial

trial-start and trial-score read the paper service named by --service through its status API at
--status-url (default $STATUS_URL), with $STATUS_TOKEN. With either unset and $RAILWAY_LINKED_DIR naming a
directory linked to the Railway project, they read the service's domain and token from its Railway variables
instead, so an agent can open a paper trial without handling the token. trial-score keeps the evidence it
assessed under data/trials/<trial>/. --dry-run prints the change instead of pushing it.

A live record's next tier rests on a trial of its running tier, read from its journal on the execution
host. `deploy/hk-worker/azure/worker.py export opt1` saves the journal's tier and equity, and --journal
reads that export instead of a paper service:

    python -m pmarb.pipeline trial-start opt1-t1 opt1 --journal data/live-exports/opt1.json --hours 72 --max-drawdown 15
    python -m pmarb.pipeline trial-score opt1-t1 --journal data/live-exports/opt1.json   # export again after the window

A live tier's trial is pinned to the code, tier and capital the journal runs, is scored on equity and fails
at --max-drawdown, which may not exceed the tier's loss limit. Export just before trial-start, which needs
equity recorded in the last two minutes; trial-score assesses through the export's time.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .promotion import SCORING, Trial, assess, digest, journal_window, next_tier
from .registry import PAPER, Record, Registry, parse, records_from
from .source import DEFAULT, LOG, Directory, open_source

PAGE = 500  # the status API's largest page
FRESH_S = 120  # a trial opens only on a run that recorded equity this recently
LIVE_SERVICE = "hk-worker"  # the execution host whose journals live tiers' trials observe


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if done.returncode:
        raise ValueError(f"git {' '.join(args)} failed: {(done.stderr or done.stdout).strip()}")
    return done.stdout


class Checkout:
    """A temporary worktree of the registry branch at the remote's head. commit() pushes a fast-forward."""

    def __init__(self, repo: Path, remote: str = "origin", branch: str = "registry", clock=time.time):
        self.repo, self.remote, self.branch, self.clock = Path(repo), remote, branch, clock

    def __enter__(self) -> Checkout:
        tracking = f"refs/remotes/{self.remote}/{self.branch}"
        git(self.repo, "fetch", "--quiet", self.remote, f"+refs/heads/{self.branch}:{tracking}")
        self.base = git(self.repo, "rev-parse", tracking).strip()
        self.dir = Path(tempfile.mkdtemp(prefix="registry-"))
        git(self.repo, "worktree", "add", "--quiet", "--detach", str(self.dir), self.base)
        return self

    def __exit__(self, *exc) -> None:
        git(self.repo, "worktree", "remove", "--force", str(self.dir))

    def registry(self) -> Registry:
        return parse(dataclasses.replace(Directory(self.dir).read(), commit=self.base))

    def write(self, path: str, value: dict) -> None:
        target = self.dir / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(value, indent=2) + "\n")

    def commit(self, message: str, action: str, subject: str, dry_run: bool = False, **detail) -> str:
        """Log the change, check the whole registry and push it. Returns the new commit, or "" for a dry run."""
        log = self.dir / LOG
        before = log.read_text() if log.exists() else ""
        last = max((json.loads(line)["ts"] for line in before.splitlines() if line.strip()), default=0)
        entry = {"ts": max(int(self.clock()), last), "action": action, "subject": subject, **detail}
        log.write_text(before + json.dumps(entry, sort_keys=True) + "\n")
        parse(Directory(self.dir).read())  # the change must leave a registry the services accept
        git(self.dir, "add", "-A")
        if dry_run:
            print(git(self.dir, "diff", "--cached"))
            return ""
        git(self.dir, "commit", "--quiet", "-m", message)
        git(self.dir, "push", "--quiet", self.remote, f"HEAD:refs/heads/{self.branch}")
        return git(self.dir, "rev-parse", "HEAD").strip()


class Status:
    """A paper service's read-only status API."""

    def __init__(self, url: str, token: str, opener=None):
        if not url or not token:
            raise ValueError("set --status-url (or $STATUS_URL) and $STATUS_TOKEN for the paper service, "
                             "or $RAILWAY_LINKED_DIR to read them from Railway")
        self.url, self.token = url.rstrip("/"), token
        self.opener = opener or build_opener(ProxyHandler())

    def get(self, route: str, **query):
        request = Request(f"{self.url}/{route}?{urlencode(query)}", headers={"Authorization": f"Bearer {self.token}"})
        with self.opener.open(request, timeout=30) as response:
            return json.loads(response.read())

    def rows(self, route: str, run: str, since: int, until: int | None = None) -> list[dict]:
        """Every row after since, oldest first, stopping once a row at or beyond until is in hand."""
        rows = []
        while True:
            page = self.get(route, run=run, since=since, order="asc", limit=PAGE)
            full = len(page) == PAGE
            if full:  # the page may have cut a timestamp in two: drop it and fetch it whole next time
                cut = page[-1]["ts"]
                page = [row for row in page if row["ts"] != cut]
                if not page:
                    raise ValueError(f"more than {PAGE} {route} rows share timestamp {cut}")
            rows.extend(page)
            if not full or (until is not None and rows[-1]["ts"] >= until):
                return rows
            since = page[-1]["ts"]


def record_json(record: Record) -> dict:
    raw = {"id": record.id, "kind": record.kind, "stage": record.stage}
    if record.aliases:
        raw["aliases"] = list(record.aliases)
    if record.params is not None:
        raw["params"] = {k: list(v) if isinstance(v, tuple) else v for k, v in record.params.items()}
    if record.note:
        raw["note"] = record.note
    return raw


def paper_status(url: str, service: str, env=os.environ, run=subprocess.run) -> Status:
    """The paper service's status API, from --status-url and $STATUS_TOKEN, or else from the service's Railway
    variables when $RAILWAY_LINKED_DIR is set. The token stays in this process."""
    token, linked = env.get("STATUS_TOKEN", ""), env.get("RAILWAY_LINKED_DIR", "")
    if not (url and token) and linked:
        done = run(["railway", "variable", "list", "--service", service, "--environment", "production", "--json"],
                   cwd=linked, capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f"could not read the {service} service's variables from Railway: {done.stderr.strip()[-200:]}")
        variables = json.loads(done.stdout)
        url = url or f"https://{variables['RAILWAY_PUBLIC_DOMAIN']}"
        token = token or variables["STATUS_TOKEN"]
    return Status(url, token)


def add(checkout: Checkout, raw: dict, dry_run: bool = False) -> str:
    registry = checkout.registry()
    (record,) = records_from({str(raw.get("id")): json.dumps(raw)})
    if registry.record(record.id):
        raise ValueError(f"{record.id} already exists; a changed strategy needs a new id")
    checkout.write(f"strategies/{record.id}.json", record_json(record))
    return checkout.commit(f"Add strategy {record.id} ({record.kind}, {record.stage})", "record.add", record.id,
                           dry_run, kind=record.kind, stage=record.stage, version=record.version)


def retune(checkout: Checkout, source: str, new_id: str, changes: dict, note: str = "", dry_run: bool = False) -> str:
    base = checkout.registry().record(source)
    if base is None or base.params is None:
        raise ValueError(f"{source} is not a record with params")
    unknown = sorted(set(changes) - set(base.params))
    if unknown:
        raise ValueError(f"{base.kind} has no parameters {unknown}")
    params = {**base.params, **changes}
    if Record(new_id, base.kind, "paper", params).params == base.params:
        raise ValueError("the changes leave the params as they are")
    described = ", ".join(f"{k}={json.dumps(v)}" for k, v in sorted(changes.items()))
    raw = record_json(Record(new_id, base.kind, "paper", params, (), note or f"Retuned from {base.id}: {described}."))
    return add(checkout, raw, dry_run)


def stage(checkout: Checkout, name: str, to: str, dry_run: bool = False) -> str:
    record = checkout.registry().record(name)
    if record is None:
        raise ValueError(f"no record {name}")
    if record.stage == to:
        raise ValueError(f"{record.id} is already {to}")
    moved = Record(record.id, record.kind, to, record.params, record.aliases, record.note)
    checkout.write(f"strategies/{record.id}.json", record_json(moved))
    return checkout.commit(f"Move strategy {record.id} from {record.stage} to {to}", "record.stage", record.id,
                           dry_run, **{"from": record.stage, "to": to})


def opening(registry: Registry, trial_id: str, record: Record, service: str, now: int) -> None:
    if trial_id in registry.trials:
        raise ValueError(f"trial {trial_id} already exists")
    for other in registry.trials.values():
        if other.run == record.id and other.service == service and other.id not in registry.reports and other.end_ts > now:
            raise ValueError(f"trial {other.id} of {record.id} on {service} is still open")


def trial_start(checkout: Checkout, status: Status, trial_id: str, run: str, service: str, hours: float,
                scoring: str, max_gap_s: int, now: int, dry_run: bool = False) -> str:
    """Open a paper trial at the service's latest poll, pinned to the version the service reports."""
    registry = checkout.registry()
    record = registry.record(run)
    if record is None or record.stage != PAPER:
        raise ValueError(f"{run} is not a record the paper service trades; a live record's trials observe its journal")
    opening(registry, trial_id, record, service, now)
    view = status.get("status", run=record.id)
    strategy, latest = view.get("strategy") or {}, view.get("latest") or {}
    if strategy.get("id") != record.id or strategy.get("stage") != PAPER or not strategy.get("version"):
        raise ValueError(f"{service} does not report {record.id} as a paper strategy with a version")
    if view.get("halted") or type(latest.get("ts")) is not int or not 0 <= now - latest["ts"] <= 120:
        raise ValueError(f"{record.id} on {service} is halted or has not polled in the last two minutes")
    trial = Trial(strategy=record.kind, run=record.id, version=strategy["version"], tier=0, start_ts=latest["ts"],
                  duration_s=round(hours * 3600), baseline_equity=latest["equity"], max_gap_s=max_gap_s,
                  scoring=scoring, id=trial_id, service=service)
    checkout.write(f"trials/{trial_id}.json", dataclasses.asdict(trial))
    return checkout.commit(f"Start trial {trial_id} of {record.id} on {service}", "trial.start", trial_id, dry_run,
                           run=record.id, service=service, version=trial.version, start_ts=trial.start_ts,
                           end_ts=trial.end_ts, baseline_equity=trial.baseline_equity, scoring=scoring,
                           registry=view.get("registry"))


def trial_score(checkout: Checkout, status: Status, trial_id: str, now: int, evidence: Path,
                dry_run: bool = False) -> tuple[dict, str]:
    """Assess a trial on the service's complete evidence. A finished assessment is recorded with the evidence digests."""
    registry = checkout.registry()
    trial = registry.trials.get(trial_id)
    if trial is None:
        raise ValueError(f"no trial {trial_id}")
    if trial.tier:
        raise ValueError(f"trial {trial_id} observes live tier {trial.tier}; score it from the journal with --journal")
    if trial_id in registry.reports:
        raise ValueError(f"trial {trial_id} already has a recorded report")
    view = status.get("status", run=trial.run)
    if (view.get("strategy") or {}).get("id") != trial.run:
        raise ValueError(f"the status API does not serve {trial.run}")
    equity = []
    for row in status.rows("equity", trial.run, trial.start_ts - 1, trial.end_ts):
        equity.append(row)
        if row["ts"] >= trial.end_ts:  # the assessment ends at the first poll on or after the window end
            break
    fills = status.rows("fills", trial.run, -1) if trial.scoring == "opened_in_window" else None
    report = assess(trial, equity, now, fills, view if fills is not None else None)
    if report["status"] == "pending":
        return report, ""
    folder = evidence / trial_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "equity.jsonl").write_text("".join(json.dumps(r) + "\n" for r in equity))
    (folder / "status.json").write_text(json.dumps(view, indent=2))
    proof = {"equity_rows": len(equity), "equity_sha256": digest(equity), "status_sha256": digest([view])}
    if fills is not None:
        (folder / "fills.jsonl").write_text("".join(json.dumps(r) + "\n" for r in fills))
        proof.update(fills_rows=len(fills), fills_sha256=digest(fills))
    recorded = {**report, "scored_at": now, "evidence": proof}
    checkout.write(f"reports/{trial_id}.json", recorded)
    pnl = report["opened_in_window"]["pnl"] if "opened_in_window" in report else report["net_pnl"]
    commit = checkout.commit(f"Score trial {trial_id}: {report['status']}", "trial.score", trial_id, dry_run,
                             status=report["status"], pnl=pnl, reasons=report["reasons"])
    return recorded, commit


def close_trial(checkout: Checkout, trial_id: str, reason: str, now: int, dry_run: bool = False) -> tuple[dict, str]:
    """End an open trial before its window does: it is recorded as incomplete, with the reason its evidence stops."""
    registry = checkout.registry()
    trial = registry.trials.get(trial_id)
    if trial is None:
        raise ValueError(f"no trial {trial_id}")
    if trial_id in registry.reports:
        raise ValueError(f"trial {trial_id} already has a recorded report")
    if now >= trial.end_ts:
        raise ValueError(f"trial {trial_id} has ended; score it instead")
    report = {"status": "incomplete", "trial": dataclasses.asdict(trial), "end_ts": trial.end_ts, "closed_at": now,
              "reasons": [reason]}
    checkout.write(f"reports/{trial_id}.json", report)
    commit = checkout.commit(f"Close trial {trial_id}: {reason}", "trial.close", trial_id, dry_run, reason=reason)
    return report, commit


def read_export(path: Path) -> tuple[dict, list[dict], int]:
    """A live journal export written by `pmarb.live_options export` (deploy/hk-worker/azure/worker.py export)."""
    raw = json.loads(path.read_text())
    state, rows, exported_at = raw.get("state"), raw.get("equity"), raw.get("exported_at")
    if not isinstance(state, dict) or not isinstance(rows, list) or type(exported_at) is not int:
        raise ValueError(f"{path} is not an export of a journal with an activated tier")
    return state, rows, exported_at


def live_trial_start(checkout: Checkout, export: Path, trial_id: str, run: str, service: str, hours: float,
                     max_gap_s: int, max_drawdown: float | None, now: int, dry_run: bool = False) -> str:
    """Open a trial of a live record's running tier at its journal's latest equity row, pinned to the code, tier and
    capital the journal runs."""
    registry = checkout.registry()
    record = registry.record(run)
    if record is None or record.stage != "live":
        raise ValueError(f"{run} is not a live record")
    opening(registry, trial_id, record, service, now)
    state, rows, _ = read_export(export)
    if state["strategy"]["id"] != record.id:
        raise ValueError(f"{export} is the journal of {state['strategy']['id']}, not {record.id}")
    plan, latest = state["plan"], rows[-1] if rows else {}
    if state["halt"] or latest.get("halted"):
        raise ValueError(f"{record.id} is halted: {state['halt'] or 'its latest equity row is halted'}")
    if ((latest.get("run"), latest.get("tier"), latest.get("version")) != (state["run"], plan["tier"], state["code"])
            or latest["ts"] < state["tier_started"]):
        raise ValueError(f"the journal has no equity row from {record.id}'s active tier {plan['tier']} yet")
    if not 0 <= now - latest["ts"] <= FRESH_S:
        raise ValueError(f"{record.id} last recorded equity {now - latest['ts']} s before now; "
                         "export the journal again just before starting the trial")
    if max_drawdown is None or not 0 < max_drawdown <= plan["loss_limit"]:
        raise ValueError(f"set --max-drawdown above zero and no higher than tier {plan['tier']}'s "
                         f"${plan['loss_limit']:g} loss limit")
    trial = Trial(strategy=record.kind, run=record.id, version=state["code"], tier=plan["tier"], start_ts=latest["ts"],
                  duration_s=round(hours * 3600), baseline_equity=latest["equity"], max_gap_s=max_gap_s,
                  current_capital=plan["capital_limit"], max_drawdown=max_drawdown, scoring="equity", id=trial_id,
                  service=service)
    checkout.write(f"trials/{trial_id}.json", dataclasses.asdict(trial))
    return checkout.commit(f"Start trial {trial_id} of {record.id}'s live tier {trial.tier} on {service}", "trial.start",
                           trial_id, dry_run, run=record.id, service=service, version=trial.version, tier=trial.tier,
                           start_ts=trial.start_ts, end_ts=trial.end_ts, baseline_equity=trial.baseline_equity,
                           scoring="equity", capital=trial.current_capital, max_drawdown=max_drawdown,
                           journal_run=state["run"])


def live_trial_score(checkout: Checkout, export: Path, trial_id: str, now: int, evidence: Path,
                     dry_run: bool = False) -> tuple[dict, str]:
    """Assess a live tier's trial on a journal export, through the export's time. A finished assessment is recorded
    with the digest of the rows it assessed, which the execution host checks against its own journal."""
    registry = checkout.registry()
    trial = registry.trials.get(trial_id)
    if trial is None:
        raise ValueError(f"no trial {trial_id}")
    if not trial.tier:
        raise ValueError(f"trial {trial_id} observes a paper run; score it from its paper service, without --journal")
    if trial_id in registry.reports:
        raise ValueError(f"trial {trial_id} already has a recorded report")
    state, rows, exported_at = read_export(export)
    if state["strategy"]["id"] != trial.run:
        raise ValueError(f"{export} is the journal of {state['strategy']['id']}, not {trial.run}")
    window = journal_window(rows, trial, state["run"])
    report = assess(trial, window, exported_at)
    if report["status"] == "pending":
        return report, ""
    folder = evidence / trial_id
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "equity.jsonl").write_text("".join(json.dumps(r) + "\n" for r in window))
    proof = {"equity_rows": len(window), "equity_sha256": digest(window), "journal_run": state["run"],
             "exported_at": exported_at}
    recorded = {**report, "scored_at": now, "evidence": proof}
    checkout.write(f"reports/{trial_id}.json", recorded)
    commit = checkout.commit(f"Score trial {trial_id}: {report['status']}", "trial.score", trial_id, dry_run,
                             status=report["status"], pnl=report["net_pnl"], reasons=report["reasons"])
    return recorded, commit


def approve(checkout: Checkout, trial_id: str, capital: float, loss_limit: float, dry_run: bool = False) -> str:
    """Record an operator's approval of the next capital tier for a trial that qualified."""
    registry = checkout.registry()
    trial, report = registry.trials.get(trial_id), registry.reports.get(trial_id)
    if trial is None or report is None:
        raise ValueError(f"trial {trial_id} has no recorded report")
    if trial_id in registry.approvals:
        raise ValueError(f"trial {trial_id} already has an approval")
    approval = {**next_tier(report, trial, capital, loss_limit), "trial": trial_id, "trial_start_ts": trial.start_ts}
    checkout.write(f"approvals/{trial_id}.json", approval)
    return checkout.commit(f"Approve tier {approval['tier']} for {trial.run} on trial {trial_id}: "
                           f"${capital:g} capital, ${loss_limit:g} loss limit", "approval.add", trial_id, dry_run,
                           run=trial.run, tier=approval["tier"], capital_limit=capital, loss_limit=loss_limit)


def promote(checkout: Checkout, run: str, capital: float, loss_limit: float, reason: str, now: int,
            dry_run: bool = False) -> str:
    """Record the owner's promotion of a record to its next tier without a qualifying trial, with the reason.
    It is checked on the execution host like any approval: the operator restates the limits there with --manual."""
    registry = checkout.registry()
    record = registry.record(run)
    if record is None or record.live_version is None:
        raise ValueError(f"{run} is not a record of a kind that can trade live")
    if not reason.strip():
        raise ValueError("give the reason for promoting without a trial (--reason)")
    previous = [a for a in registry.approvals.values() if a["qualified_run"] == record.id]
    tier = max((a["tier"] for a in previous), default=0) + 1
    below = [a["capital_limit"] for a in previous if a["tier"] == tier - 1]
    if not math.isfinite(capital) or (below and capital <= max(below)):
        raise ValueError(f"tier {tier} needs more capital than tier {tier - 1}'s ${max(below):g}")
    if not math.isfinite(loss_limit) or not 0 < loss_limit <= capital:
        raise ValueError("approve a positive loss limit no greater than capital")
    name = f"{record.id}-manual-{tier}"
    approval = {"strategy": record.kind, "qualified_run": record.id, "qualified_version": record.version, "tier": tier,
                "capital_limit": capital, "loss_limit": loss_limit, "manual": True, "reason": reason.strip(),
                "approved_at": now}
    checkout.write(f"approvals/{name}.json", approval)
    return checkout.commit(f"Manually promote {record.id} to tier {tier}: ${capital:g} capital, ${loss_limit:g} loss limit",
                           "approval.manual", name, dry_run, run=record.id, tier=tier, version=record.version,
                           capital_limit=capital, loss_limit=loss_limit, reason=reason.strip())


def show(registry: Registry, now: int) -> str:
    lines = [f"registry at {registry.commit}", "", "strategies (versions computed with this checkout's code)"]
    for r in registry.records:
        aliases = ", ".join(repr(a) for a in r.aliases)
        lines.append(f"  {r.id:<12} {r.kind:<8} {r.stage:<8} {r.version or '-':<16}  {aliases}")
    lines += ["", "trials"]
    for t in sorted(registry.trials.values(), key=lambda t: t.start_ts):
        report = registry.reports.get(t.id)
        state = report["status"] if report else "open" if now < t.end_ts else "awaiting score"
        lines.append(f"  {t.id:<12} {t.run:<8} {t.service:<16} {time.strftime('%Y-%m-%d %H:%M', time.gmtime(t.start_ts))} UTC "
                     f"{t.duration_s / 3600:g} h  {t.scoring:<16} {state}")
    lines += ["", "approvals"]
    for name, a in sorted(registry.approvals.items()):
        lines.append(f"  {name:<16} tier {a['tier']} for {a['qualified_run']}: ${a['capital_limit']:g} capital, "
                     f"${a['loss_limit']:g} loss limit" + (f" (manual: {a['reason']})" if a.get("manual") else ""))
    lines += ["", "recent changes"]
    for entry in registry.log[-10:]:
        lines.append(f"  {time.strftime('%Y-%m-%d %H:%M', time.gmtime(entry['ts']))} UTC  {entry['action']:<14} {entry['subject']}")
    return "\n".join(lines)


def value(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return text


def main() -> None:
    p = argparse.ArgumentParser(description="Move strategies through the pipeline by changing the registry branch")
    p.add_argument("--registry", default=os.environ.get("REGISTRY", DEFAULT), help="registry to read for show and check")
    p.add_argument("--repo", type=Path, default=Path("."), help="git repository whose remote holds the registry branch")
    p.add_argument("--remote", default="origin")
    p.add_argument("--branch", default="registry")
    p.add_argument("--dry-run", action="store_true", help="print the change instead of pushing it")
    commands = p.add_subparsers(dest="command", required=True)
    commands.add_parser("show")
    commands.add_parser("check")
    c = commands.add_parser("add")
    c.add_argument("record", type=Path)
    c = commands.add_parser("retune")
    c.add_argument("source")
    c.add_argument("id")
    c.add_argument("changes", nargs="+", metavar="name=value")
    c.add_argument("--note", default="")
    c = commands.add_parser("stage")
    c.add_argument("id")
    c.add_argument("to", choices=("paper", "live", "retired"))
    for name in ("trial-start", "trial-score"):
        c = commands.add_parser(name)
        c.add_argument("trial")
        if name == "trial-start":
            c.add_argument("run", help="the record to observe")
            c.add_argument("--hours", type=float, default=72.0)
            c.add_argument("--scoring", choices=SCORING, help="default opened_in_window; a live tier's trial uses equity")
            c.add_argument("--max-gap", type=int, default=300, help="longest allowed gap between polls, in seconds")
            c.add_argument("--service", help=f"the service whose run is observed (default paper-trials, or {LIVE_SERVICE} "
                                             "with --journal)")
            c.add_argument("--max-drawdown", type=float, help="drawdown in USD that fails a live tier's trial")
        else:
            c.add_argument("--evidence", type=Path, default=Path("data/trials"))
        c.add_argument("--journal", type=Path, help="a live journal export, for a trial of a live record's running tier")
        c.add_argument("--status-url", default=os.environ.get("STATUS_URL", ""))
    c = commands.add_parser("approve")
    c.add_argument("trial")
    c.add_argument("--capital", type=float, required=True)
    c.add_argument("--loss-limit", type=float, required=True)
    c = commands.add_parser("promote", help="the owner's promotion to the next tier without a qualifying trial")
    c.add_argument("id")
    c.add_argument("--capital", type=float, required=True)
    c.add_argument("--loss-limit", type=float, required=True)
    c.add_argument("--reason", required=True, help="why the strategy is promoted without a trial; kept in the registry")
    args = p.parse_args()
    now = int(time.time())
    try:
        if args.command in ("show", "check"):
            source = open_source(args.registry)
            registry = parse(source.fetch(source.head()))
            if args.command == "show":
                print(show(registry, now))
            else:
                print(f"{source} at {registry.commit}: {len(registry.records)} records, {len(registry.trials)} trials, "
                      f"{len(registry.reports)} reports, {len(registry.approvals)} approvals, {len(registry.log)} log lines")
            return
        with Checkout(args.repo, args.remote, args.branch) as checkout:
            if args.command == "add":
                commit = add(checkout, json.loads(args.record.read_text()), args.dry_run)
            elif args.command == "retune":
                changes = dict(item.split("=", 1) for item in args.changes)
                commit = retune(checkout, args.source, args.id, {k: value(v) for k, v in changes.items()}, args.note,
                                args.dry_run)
            elif args.command == "stage":
                commit = stage(checkout, args.id, args.to, args.dry_run)
            elif args.command == "approve":
                commit = approve(checkout, args.trial, args.capital, args.loss_limit, args.dry_run)
            elif args.command == "promote":
                commit = promote(checkout, args.id, args.capital, args.loss_limit, args.reason, now, args.dry_run)
            elif args.command == "trial-start" and args.journal:
                if args.scoring not in (None, "equity"):
                    raise ValueError("a live tier's trial is scored on equity")
                commit = live_trial_start(checkout, args.journal, args.trial, args.run, args.service or LIVE_SERVICE,
                                          args.hours, args.max_gap, args.max_drawdown, now, args.dry_run)
            elif args.command == "trial-start":
                if args.max_drawdown is not None:
                    raise ValueError("--max-drawdown is for a live tier's trial, with --journal")
                status = paper_status(args.status_url, args.service or "paper-trials")
                commit = trial_start(checkout, status, args.trial, args.run, args.service or "paper-trials", args.hours,
                                     args.scoring or "opened_in_window", args.max_gap, now, args.dry_run)
            else:
                if args.journal:
                    report, commit = live_trial_score(checkout, args.journal, args.trial, now, args.evidence, args.dry_run)
                else:
                    status = paper_status(args.status_url, "paper-trials")
                    report, commit = trial_score(checkout, status, args.trial, now, args.evidence, args.dry_run)
                print(json.dumps(report, indent=2))
                if report["status"] == "pending":
                    print("the window has not ended" + (" at the export's time; export again after it ends" if args.journal
                                                        else "") + "; nothing recorded")
        if commit:
            print(f"pushed {commit[:12]} to {args.remote}/{args.branch}")
    except (OSError, ValueError, KeyError, TypeError) as error:
        p.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
