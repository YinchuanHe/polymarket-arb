"""Assess a strategy trial before approving a new capital tier.

A trial is scored by one of two rules, fixed in its manifest before results arrive:

- `equity`: final equity against the baseline.
- `opened_in_window`: the P&L of markets the strategy first entered inside the window, so positions carried in
  from before the window cannot decide the result. It needs the run's complete fill log and a positions snapshot
  taken at or after the window end (the paper status API's /fills and /status). Markets held at the start are left
  out entirely, including later trades in them. Open shares are valued at the snapshot's last midpoint.

Continuity, halt and drawdown checks always use the equity series. An equity row that names a version other
than the trial's fails the trial: the strategy that produced the evidence changed inside the window.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable

SCORING = ("equity", "opened_in_window")
FLAT = 0.02  # fill shares are logged to 2 decimals, so smaller net positions are treated as closed


@dataclass(frozen=True)
class Trial:
    strategy: str
    run: str
    version: str
    tier: int
    start_ts: int
    duration_s: int
    baseline_equity: float
    max_gap_s: int
    current_capital: float = 0.0
    max_drawdown: float | None = None
    scoring: str = "equity"
    id: str = ""  # the trial's name in the registry
    service: str = ""  # the paper service whose run is observed

    def __post_init__(self) -> None:
        if not all(isinstance(v, str) and v for v in (self.strategy, self.run, self.version)):
            raise ValueError("strategy, run and version are required")
        if not isinstance(self.id, str) or not isinstance(self.service, str):
            raise ValueError("id and service must be text")
        if self.scoring not in SCORING:
            raise ValueError(f"scoring must be one of {', '.join(SCORING)}")
        if any(type(n) is not int or n < 0 for n in (self.tier, self.start_ts)):
            raise ValueError("tier and start_ts must be non-negative integers")
        if type(self.duration_s) is not int or type(self.max_gap_s) is not int or not 0 < self.max_gap_s < self.duration_s:
            raise ValueError("duration_s must be greater than a positive max_gap_s")
        if not math.isfinite(self.baseline_equity) or self.baseline_equity <= 0:
            raise ValueError("baseline equity must be positive")
        if not math.isfinite(self.current_capital) or self.current_capital < 0:
            raise ValueError("current capital must be non-negative")
        if self.max_drawdown is not None and (not math.isfinite(self.max_drawdown) or self.max_drawdown <= 0):
            raise ValueError("max_drawdown must be positive")
        if self.tier > 0 and (self.current_capital == 0 or self.max_drawdown is None):
            raise ValueError("a live trial needs current capital and a drawdown threshold")

    @property
    def end_ts(self) -> int:
        return self.start_ts + self.duration_s


def opened_in_window(trial: Trial, fills: Iterable[dict], snapshot: dict, through_ts: int) -> dict:
    """P&L of markets first entered inside the window, through the snapshot's latest poll."""
    latest = (snapshot.get("latest") or {}).get("ts")
    if type(latest) is not int:
        raise ValueError("the positions snapshot needs its latest poll timestamp")
    if latest < trial.end_ts:
        raise ValueError("the positions snapshot was taken before the window ended")
    if latest > through_ts:
        raise ValueError("the positions snapshot is later than the assessment time")
    pos, count, cash, new = defaultdict(float), defaultdict(int), defaultdict(float), set()
    carried: set[str] | None = None  # markets held when the window opened
    last_ts = None
    for fill in fills:
        stamp, slug, side, shares, price = fill["ts"], fill["slug"], fill["side"], fill["shares"], fill["price"]
        fee = fill.get("fee") or 0.0
        if type(stamp) is not int or not isinstance(slug, str) or side not in ("bid", "ask"):
            raise ValueError("each fill needs an integer ts, a slug and a bid or ask side")
        if any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 for n in (shares, price, fee)):
            raise ValueError("fill shares, price and fee must be finite and non-negative")
        if last_ts is not None and stamp < last_ts:
            raise ValueError("fills must be in time order")
        last_ts = stamp
        if stamp > latest:
            break
        signed = shares if side == "bid" else -shares
        if stamp >= trial.start_ts:
            if carried is None:
                carried = {s for s, p in pos.items() if abs(p) >= FLAT}
            if slug not in carried and slug not in new and stamp < trial.end_ts:
                new.add(slug)
        if slug in new:
            cash[slug] -= signed * price + fee
        pos[slug] += signed
        count[slug] += 1
    if carried is None:
        carried = {s for s, p in pos.items() if abs(p) >= FLAT}
    books = {b["slug"]: b for b in snapshot.get("books") or []}
    for slug, held in pos.items():
        reported = (books.get(slug) or {}).get("pos") or 0.0
        if abs(held - reported) > 0.005 * count[slug] + 1e-6:
            raise ValueError(f"fills do not reconcile with the snapshot position for {slug}; supply the complete fill log")
    realized = opened = 0.0
    for slug in new:
        if abs(pos[slug]) < FLAT:
            realized += cash[slug]
            continue
        mark = (books.get(slug) or {}).get("last_mid")
        if type(mark) not in (int, float) or not 0 <= mark <= 1:
            raise ValueError(f"no mark for the open position in {slug}")
        opened += cash[slug] + books[slug]["pos"] * mark
    return {"scored_through": latest, "markets": len(new), "carried_in_markets": len(carried),
            "realized": round(realized, 2), "open": round(opened, 2), "pnl": round(realized + opened, 2)}


def assess(trial: Trial, rows: Iterable[dict], through_ts: int,
           fills: Iterable[dict] | None = None, snapshot: dict | None = None) -> dict:
    """Evaluate equity evidence up to the first poll on or after the deadline."""
    last_ts = trial.start_ts
    equity = peak = trial.baseline_equity
    drawdown = 0.0
    reasons = []
    count = 0
    for row in rows:
        stamp = row["ts"]
        if type(stamp) is not int:
            raise ValueError("equity timestamp must be an integer")
        if stamp < trial.start_ts:
            continue
        if stamp > through_ts:
            raise ValueError("equity timestamp is later than the assessment time")
        if stamp < last_ts or (stamp == last_ts and count):
            raise ValueError("equity rows must be strictly ordered")
        value, halted = row["equity"], row["halted"]
        if type(value) not in (float, int) or not math.isfinite(value) or type(halted) is not bool:
            raise ValueError("each row needs finite equity and a boolean halted flag")
        if stamp == trial.start_ts and round(value, 2) != round(trial.baseline_equity, 2):
            raise ValueError("the first equity snapshot disagrees with the trial baseline")
        if stamp - last_ts > trial.max_gap_s and "equity evidence has a gap" not in reasons:
            reasons.append("equity evidence has a gap")
        if halted and "strategy halted" not in reasons:
            reasons.append("strategy halted")
        if row.get("version", trial.version) != trial.version and "the strategy version changed" not in reasons:
            reasons.append("the strategy version changed")
        last_ts, equity = stamp, value
        peak = max(peak, equity)
        drawdown = max(drawdown, round(peak - equity, 2))
        count += 1
        if last_ts >= trial.end_ts:
            break

    pnl = round(equity - trial.baseline_equity, 2)
    window = None
    if trial.max_drawdown is not None and drawdown >= trial.max_drawdown:
        reasons.append("drawdown reached the trial limit")
    if last_ts < trial.end_ts:
        status = "failed" if reasons else "pending" if through_ts < trial.end_ts else "incomplete"
    else:
        if trial.scoring == "opened_in_window":
            if fills is None or snapshot is None:
                raise ValueError("this trial is scored on positions opened in the window; supply fills and a positions snapshot")
            window = opened_in_window(trial, fills, snapshot, through_ts)
            if window["pnl"] <= 0:
                reasons.append("P&L on positions opened in the window was not positive")
        elif pnl <= 0:
            reasons.append("net equity change was not positive")
        status = "failed" if reasons else "eligible"
    report = {
        "status": status,
        "trial": asdict(trial),
        "end_ts": trial.end_ts,
        "last_snapshot_ts": last_ts,
        "snapshots": count,
        "last_equity": equity,
        "net_pnl": pnl,
        "max_drawdown": drawdown,
        "reasons": reasons,
    }
    if window is not None:
        report["opened_in_window"] = window
    return report


def journal_window(rows: Iterable[dict], trial: Trial, run: str) -> list[dict]:
    """The live journal's equity rows that a live tier's trial assesses: those of the journal's run at the trial's
    tier and code, from the trial's start through the first row at or after its end. The pipeline scores these rows
    from an export and the execution host checks the same rows in its own journal before it activates the next tier."""
    window = []
    for row in rows:
        if row["ts"] < trial.start_ts or (row.get("run"), row.get("tier"), row.get("version")) != (run, trial.tier, trial.version):
            continue
        window.append(row)
        if row["ts"] >= trial.end_ts:
            break
    return window


def digest(rows) -> str:
    """SHA-256 of rows as sorted-key JSON lines: how recorded reports identify the evidence they assessed."""
    return hashlib.sha256("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows).encode()).hexdigest()


def next_tier(report: dict, trial: Trial, capital: float, loss_limit: float) -> dict:
    """Build the next-tier plan using a separately authorized capital and loss limit."""
    if report["status"] != "eligible":
        raise ValueError("the current trial has not qualified for promotion")
    if not math.isfinite(capital) or capital <= trial.current_capital:
        raise ValueError("the approved capital must exceed the current tier")
    if not math.isfinite(loss_limit) or not 0 < loss_limit <= capital:
        raise ValueError("approve a positive loss limit no greater than capital")
    return {
        "strategy": trial.strategy,
        "qualified_run": trial.run,
        "qualified_version": trial.version,
        "tier": trial.tier + 1,
        "capital_limit": capital,
        "loss_limit": loss_limit,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", type=Path, help="trial manifest JSON")
    parser.add_argument("equity", type=Path, help="ordered equity JSONL from the run named in the manifest")
    parser.add_argument("--fills", type=Path, help="complete fill log JSONL, for opened_in_window scoring")
    parser.add_argument("--positions", type=Path, help="positions snapshot JSON taken at or after the window end")
    parser.add_argument("--capital", type=float, help="approved next-tier capital limit in USD")
    parser.add_argument("--loss-limit", type=float, help="approved next-tier loss limit in USD")
    args = parser.parse_args()
    if (args.capital is None) != (args.loss_limit is None):
        parser.error("--capital and --loss-limit must be supplied together")
    try:
        trial = Trial(**json.loads(args.trial.read_text()))
        fills = [json.loads(line) for line in args.fills.read_text().splitlines() if line.strip()] if args.fills else None
        snapshot = json.loads(args.positions.read_text()) if args.positions else None
        with args.equity.open() as evidence:
            report = assess(trial, (json.loads(line) for line in evidence if line.strip()), int(datetime.now().timestamp()),
                            fills, snapshot)
        if args.capital is not None:
            report["next_tier"] = next_tier(report, trial, args.capital, args.loss_limit)
        print(json.dumps(report, indent=2))
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
