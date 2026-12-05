"""Assess a strategy trial before approving a new capital tier."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable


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

    def __post_init__(self) -> None:
        if not all((self.strategy, self.run, self.version)):
            raise ValueError("strategy, run and version are required")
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


def assess(trial: Trial, rows: Iterable[dict], through_ts: int) -> dict:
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
        last_ts, equity = stamp, value
        peak = max(peak, equity)
        drawdown = max(drawdown, round(peak - equity, 2))
        count += 1
        if last_ts >= trial.end_ts:
            break

    pnl = round(equity - trial.baseline_equity, 2)
    if trial.max_drawdown is not None and drawdown >= trial.max_drawdown:
        reasons.append("drawdown reached the trial limit")
    if last_ts < trial.end_ts:
        status = "failed" if reasons else "pending" if through_ts < trial.end_ts else "incomplete"
    else:
        if pnl <= 0:
            reasons.append("net equity change was not positive")
        status = "failed" if reasons else "eligible"
    return {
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
    parser.add_argument("--capital", type=float, help="approved next-tier capital limit in USD")
    parser.add_argument("--loss-limit", type=float, help="approved next-tier loss limit in USD")
    args = parser.parse_args()
    if (args.capital is None) != (args.loss_limit is None):
        parser.error("--capital and --loss-limit must be supplied together")
    try:
        trial = Trial(**json.loads(args.trial.read_text()))
        with args.equity.open() as evidence:
            report = assess(trial, (json.loads(line) for line in evidence if line.strip()), int(datetime.now().timestamp()))
        if args.capital is not None:
            report["next_tier"] = next_tier(report, trial, args.capital, args.loss_limit)
        print(json.dumps(report, indent=2))
    except (KeyError, OSError, TypeError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
