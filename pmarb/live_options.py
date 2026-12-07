"""Run an options strategy record with real money: an activated tier, its own book in the shared wallet and a
durable order journal.

Each live strategy is a registry record (pmarb/registry.py) at stage "live", with its own journal directory
<root>/<id>/ and its own systemd unit on the execution host. The strategies share the host's one wallet (Pool):
each journal keeps the strategy's book, the capital allocated to it, its cash and its positions, and its limits
apply to that book. Activating a tier allocates its approved capital from the wallet's unallocated cash; what the
wallet holds beyond the books is the owner's to add or withdraw. A strategy trades the record's params, with the
money scaled from the paper capital the record was tried with to the approved capital.

An approval in the registry releases nothing by itself, because anyone who can push to the registry
branch could write one. A tier starts only when the operator runs `activate` on the execution host and
restates the approved capital and loss limit there. A first tier also needs the paper trial's evidence,
whose digests must match the recorded report, and the record must have the version on this host that
the trial observed. The tier's limits and the record's params are pinned in the journal at activation.

A higher tier rests on a trial of the running tier in this journal. `export` gives the pipeline the
active tier and every equity row, without the wallet or positions; `pipeline trial-start --journal`
and `trial-score --journal` open and score the trial from such exports. Activating the next tier
checks the journal's own rows against the digest in the recorded report and assesses them again.

While running, the runner reads the registry every five minutes and trades only while the newest valid
snapshot has the record at stage "live" with the params it was activated with. Otherwise it pauses: it
settles an order already sent, sends nothing new and holds its positions. A registry change can pause
or resume a tier, never enlarge it. A PAUSE file in the strategy's directory pauses it the same way until
the file is removed; the portal's Pause button and `worker.py pause` write it, only `worker.py resume`
removes it. A STOP file in the strategy's directory halts it for good.

The owner can also promote a strategy without a trial (`pipeline promote`), one tier at a time and with a
reason recorded in the registry. Activating such a tier needs --manual as well as the restated limits, and
the record must have the version on this host that the owner promoted.

A market-data request that fails or times out (Deribit, Coinbase or Polymarket's book and market lists) skips
that poll; the runner tries again at the next one. Order, wallet and journal errors still stop it.

An order whose submission outcome is unknown (the exchange gave no definitive answer) halts the strategy. The
owner's passkey-signed Reconcile (`reconcile`) lifts that halt, and only that one, when the wallet shows no trace of
the order five minutes after it; the order is then recorded as not filled.

The journal also pins the live version, which covers this module and the order and promotion code, so a change
to any of them stops the runner. `reactivate`, the owner's passkey-signed Re-activate (pmarb/operate.py), carries
the active tier onto the code on this host when only those modules changed: the record's own version must still
be the one the tier was activated with. The book, limits and tier stay as they are.

    python -m pmarb.live_options activate opt1 opt1-w3 --capital 100 --loss-limit 20 --evidence data/trials/opt1-w3
    python -m pmarb.live_options activate opt1 opt1-manual-1 --capital 100 --loss-limit 20 --manual
    python -m pmarb.live_options reconcile opt1
    python -m pmarb.live_options reactivate opt1 <live version>
    python -m pmarb.live_options run opt1
    python -m pmarb.live_options status opt1
    python -m pmarb.live_options equity opt1 > live-equity.jsonl
    python -m pmarb.live_options export opt1 > opt1-export.json
"""

from __future__ import annotations

import argparse
import fcntl
import json
import math
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from pathlib import Path

import requests

from .api import Api
from .orders import make_options_broker
from .promotion import Trial, assess, digest, journal_window, next_tier
from .registry import NAME, Record, Registry, parse
from .source import DEFAULT, Snapshot, open_source
from .taker import OptionMarkets, TakeOrder, TakerConfig, Target, bearish, fair_value, take_order

UNIT = 1_000_000  # collateral and shares both use six base-unit decimals
JOURNAL = "options.sqlite"  # in each strategy's directory under the journal root
CENT = UNIT // 100
HOUR = 3600
MIN_FIRST_TRIAL = 72 * HOUR
MIN_BUY = UNIT  # the exchange's smallest marketable BUY, after the order library takes its fee estimate from the spend
UNKNOWN = "submission outcome unknown; reconcile the wallet and order journal"
SETTLE_S = 300  # how long a fill may take to reach the wallet before an order with no trace counts as not filled


def units(value: float | str) -> int:
    scaled = Decimal(str(value)) * UNIT
    if not scaled.is_finite() or scaled != scaled.to_integral_value():
        raise ValueError("amounts can have at most six decimal places")
    return int(scaled)


def dollars(amount: int) -> str:
    """Base units as dollars and cents."""
    return f"${round(amount / (UNIT // 100)) / 100:,.2f}"


def sized(record: Record, capital: float, loss_limit: float) -> TakerConfig:
    """The record's params, with its money scaled from the paper capital it was tried with to the approved capital."""
    cfg = record.config
    scale = float(capital) / cfg.start_cash
    return replace(cfg, start_cash=float(capital), stake_usd=cfg.stake_usd * scale, max_pos_usd=cfg.max_pos_usd * scale,
                   max_deployed_usd=cfg.max_deployed_usd * scale, stop_loss=float(loss_limit))


@dataclass(frozen=True)
class OrderRequest:
    condition: str
    token: str
    side: str
    price: float
    amount: int
    reserve: int
    ts: int


class Journal:
    """Commit order state and its audit event together."""

    def __init__(self, path: Path, *, read_only: bool = False):
        if read_only:
            self.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
            return
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK (id = 1), body TEXT)")
            self.db.execute("CREATE TABLE IF NOT EXISTS events (kind TEXT, body TEXT)")
            self.db.execute("CREATE INDEX IF NOT EXISTS events_kind ON events (kind)")

    def load(self) -> dict | None:
        row = self.db.execute("SELECT body FROM state WHERE id = 1").fetchone()
        return json.loads(row[0]) if row else None

    def save(self, state: dict, kind: str, event: dict) -> None:
        with self.db:
            self.db.execute("REPLACE INTO state VALUES (1, ?)", (json.dumps(state, allow_nan=False),))
            self.db.execute("INSERT INTO events VALUES (?, ?)", (kind, json.dumps(event, allow_nan=False)))

    def equity(self):
        for (row,) in self.db.execute("SELECT body FROM events WHERE kind = 'equity' ORDER BY rowid"):
            yield json.loads(row)

    def close(self) -> None:
        self.db.close()


@contextmanager
def locked_journal(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "runner.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        journal = Journal(directory / JOURNAL)
        try:
            yield journal
        finally:
            journal.close()


class Pool:
    """The one wallet that the strategies under a journal root share, as one of them sees it.

    Each strategy keeps its own book in its journal: the capital allocated to it, its cash and its positions, and
    its limits apply to that book alone. The wallet must hold at least the cash of all the books together. What it
    holds beyond that is not allocated, and the owner can add or withdraw it at any time; activating a tier
    allocates its capital from it.

    One order settles on the wallet at a time: a strategy records its order under the wallet lock, and only while no
    other book has an order settling, so the wallet's change until it settles is that order's alone. A market
    belongs to one book at a time, so the wallet's shares of a held token are that book's shares.
    """

    def __init__(self, root: Path | None = None, strategy: str = ""):
        self.root, self.strategy = root, strategy

    @contextmanager
    def lock(self):
        if self.root is None:
            yield
            return
        with (self.root / "wallet.lock").open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def others(self, wallet: str) -> list[dict]:
        """The books of the other strategies on this wallet."""
        books = []
        for path in sorted(self.root.glob(f"*/{JOURNAL}")) if self.root else ():
            if path.parent.name == self.strategy:
                continue
            journal = Journal(path, read_only=True)
            try:
                state = journal.load()
            except sqlite3.OperationalError as error:  # created a moment ago, before its tables
                if "no such table" not in str(error):
                    raise
                state = None
            finally:
                journal.close()
            if state and state["wallet"] == wallet:
                books.append(state)
        return books


def qualify(trial: Trial, rows, approval: dict, current: dict | None, now: int,
            fills=None, snapshot: dict | None = None) -> dict:
    """Check evidence and approval before creating or increasing a live budget."""
    if trial.strategy != "options":
        raise ValueError("this execution path supports only the options strategy")
    if trial.tier and trial.scoring != "equity":
        raise ValueError("live tiers are scored on equity until the journal supports per-position scoring")
    if trial.tier == 0:
        if current is not None or trial.duration_s < MIN_FIRST_TRIAL or trial.max_gap_s > 300:
            raise ValueError("the first live tier requires a complete 72-hour options paper trial")
    else:
        if (current is None or current["halt"] or current["pending"]
                or trial.tier != current["plan"]["tier"]
                or trial.run != current["strategy"]["id"] or trial.version != current["code"]
                or trial.start_ts < current["tier_started"]
                or units(trial.current_capital) != units(current["plan"]["capital_limit"])
                or units(trial.max_drawdown) > units(current["plan"]["loss_limit"])):
            raise ValueError("the trial does not match the active live tier")
    window = [row for row in rows if row["ts"] >= trial.start_ts]
    if not window or window[0]["ts"] != trial.start_ts:
        raise ValueError("the starting equity snapshot is required")
    if trial.tier:
        window = journal_window(window, trial, current["run"])
    report = assess(trial, window, now, fills, snapshot)
    if not window or window[0]["ts"] != trial.start_ts:
        raise ValueError("the live journal has no matching baseline")
    if (approval.get("strategy"), approval.get("tier"), approval.get("qualified_run"),
        approval.get("qualified_version"), approval.get("trial_start_ts")) != (
        trial.strategy, trial.tier + 1, trial.run, trial.version, trial.start_ts
    ):
        raise ValueError("approval must name this strategy, trial and next tier")
    if any(type(approval.get(key)) not in (int, float) for key in ("capital_limit", "loss_limit")):
        raise ValueError("approval requires numeric capital and loss limits")
    plan = next_tier(report, trial, approval["capital_limit"], approval["loss_limit"])
    units(plan["capital_limit"])
    units(plan["loss_limit"])
    return {"plan": plan, "report": report}


def evidence(folder: Path, report: dict) -> tuple[list[dict], dict, list[dict] | None]:
    """A paper trial's evidence as `pipeline trial-score` saved it, checked against the digests its report recorded."""
    proof = report.get("evidence") or {}

    def lines(name: str) -> list[dict]:
        return [json.loads(line) for line in (folder / name).read_text().splitlines() if line.strip()]

    equity, status = lines("equity.jsonl"), json.loads((folder / "status.json").read_text())
    fills = lines("fills.jsonl") if "fills_sha256" in proof else None
    if (digest(equity), digest([status])) != (proof.get("equity_sha256"), proof.get("status_sha256")) or (
            fills is not None and digest(fills) != proof["fills_sha256"]):
        raise ValueError(f"the evidence in {folder} is not the evidence the registry's report recorded")
    return equity, status, fills


def manually(registry: Registry, strategy: str, name: str, capital: float, loss_limit: float,
             current: dict | None) -> tuple[dict, Record]:
    """Check an owner's manual promotion, which rests on no trial: the restated limits, the version the owner
    promoted and the tier after the journal's."""
    approval = registry.approvals.get(name)
    if (approval or {}).get("manual") is not True:
        raise ValueError(f"the registry at {registry.commit[:12]} has no manual promotion {name}")
    record = registry.record(strategy)
    if record is None or record.id != strategy or approval["qualified_run"] != strategy:
        raise ValueError(f"{name} does not promote the record {strategy}")
    if record.stage != "live" or record.kind != "options":
        raise ValueError(f"{strategy} is a {record.stage} {record.kind} record; this runner trades live options records")
    if (units(approval["capital_limit"]), units(approval["loss_limit"])) != (units(capital), units(loss_limit)):
        raise ValueError(f"the registry approves ${approval['capital_limit']:g} capital and a "
                         f"${approval['loss_limit']:g} loss limit; restate exactly those to confirm them")
    if record.version != approval["qualified_version"]:
        raise ValueError(f"{strategy} has version {record.version} with this code, "
                         f"but {name} promoted version {approval['qualified_version']}")
    if current is None:
        if approval["tier"] != 1:
            raise ValueError(f"{name} is tier {approval['tier']}, but {strategy} has no active tier")
    elif (current["halt"] or current["pending"] or current["strategy"]["id"] != strategy
          or approval["tier"] != current["plan"]["tier"] + 1
          or units(approval["capital_limit"]) <= units(current["plan"]["capital_limit"])):
        raise ValueError(f"{name} must be the tier after {strategy}'s active tier, with more capital, "
                         "on a journal that is neither halted nor reconciling")
    plan = {key: approval[key] for key in ("strategy", "qualified_run", "qualified_version", "tier", "capital_limit",
                                           "loss_limit", "manual", "reason")}
    return {"plan": plan, "report": None}, record


def authorize(registry: Registry, strategy: str, trial_id: str, capital: float, loss_limit: float,
              current: dict | None, now: int, folder: Path | None = None, journal_rows=(),
              manual: bool = False) -> tuple[dict, Record]:
    """Check a registry approval against the limits the operator restated on this host, and the trial's evidence.
    An owner's manual promotion has no evidence; the operator confirms it with manual=True (--manual)."""
    approval = registry.approvals.get(trial_id)
    if manual or (approval or {}).get("manual") is True:
        if not manual:
            raise ValueError(f"{trial_id} is a manual promotion that rests on no trial; confirm it with --manual")
        if folder is not None:
            raise ValueError("a manual promotion has no evidence to check")
        return manually(registry, strategy, trial_id, capital, loss_limit, current)
    trial, report = registry.trials.get(trial_id), registry.reports.get(trial_id)
    if trial is None or report is None or approval is None:
        raise ValueError(f"the registry at {registry.commit[:12]} has no approved trial {trial_id}")
    record = registry.record(strategy)
    if record is None or record.id != strategy or trial.run != strategy:
        raise ValueError(f"trial {trial_id} does not observe the record {strategy}")
    if record.stage != "live" or record.kind != "options":
        raise ValueError(f"{strategy} is a {record.stage} {record.kind} record; this runner trades live options records")
    if (units(approval["capital_limit"]), units(approval["loss_limit"])) != (units(capital), units(loss_limit)):
        raise ValueError(f"the registry approves ${approval['capital_limit']:g} capital and a "
                         f"${approval['loss_limit']:g} loss limit; restate exactly those to confirm them")
    if trial.tier == 0:
        if trial.version != record.version:
            raise ValueError(f"{strategy} has version {record.version} with this code, "
                             f"but trial {trial_id} observed version {trial.version}")
        if folder is None:
            raise ValueError("a first tier needs the trial's evidence (--evidence)")
        equity, status, fills = evidence(folder, report)
        decision = qualify(trial, equity, approval, current, now, fills, status if fills is not None else None)
    else:
        if folder is not None:
            raise ValueError("live promotions use evidence from their own journal")
        rows = list(journal_rows)
        decision = qualify(trial, rows, approval, current, now)
        if digest(journal_window(rows, trial, current["run"])) != (report.get("evidence") or {}).get("equity_sha256"):
            raise ValueError(f"the registry's report of trial {trial_id} was not computed from this journal's equity")
    return decision, record


def export(journal: Journal, now: int) -> dict:
    """What the pipeline needs from a live journal to open or score a trial of its tier, read in one transaction:
    the active tier and every equity row. The wallet and positions stay on the execution host."""
    journal.db.execute("BEGIN")
    try:
        state, rows = journal.load(), list(journal.equity())
    finally:
        journal.db.execute("COMMIT")
    kept = None
    if state is not None:
        kept = {key: state.get(key) for key in ("run", "code", "plan", "tier_started", "halt")}
        kept["strategy"] = {key: state["strategy"][key] for key in ("id", "kind", "version")}
    return {"exported_at": max([now, *(row["ts"] for row in rows[-1:])]), "state": kept, "equity": rows}


def activate(journal: Journal, broker, authorized: dict, now: int, record: Record, pool: Pool | None = None) -> dict:
    """Allocate a first tier's capital to the strategy's book from the wallet's unallocated cash, or carry the book
    into the next tier and top its allocation up to the new capital, pinning the record's params."""
    pool = pool or Pool()
    current = journal.load()
    plan = authorized["plan"]
    cap = units(plan["capital_limit"])
    broker.validate_account()
    code = record.live_version
    if code is None or record.stage != "live":
        raise ValueError(f"{record.id} is not a live record of a kind that can trade live")
    with pool.lock():
        others = pool.others(broker.wallet)
        if any(book["pending"] for book in others):
            raise ValueError("another strategy's order is settling on the wallet; try again in a minute")
        if current is None:
            if plan["tier"] != 1:
                raise ValueError(f"a strategy without a live journal starts at tier 1, not tier {plan['tier']}")
            current = {"wallet": broker.wallet, "run": f"{record.id}-live-{now}", "code": code,
                       "strategy": {"id": record.id, "kind": record.kind, "version": record.version,
                                    "params": record.params},
                       "funding": 0, "cash": 0, "positions": {}, "pending": None,
                       "halt": "", "peak": 0, "last_snapshot": 0, "last_entries": {}}
        else:
            if (current["wallet"] != broker.wallet or current["code"] != code or current["strategy"]["id"] != record.id
                    or current["pending"] or current["halt"]):
                raise ValueError("the journal must match the wallet and running strategy with no unresolved orders")
            if any(broker.shares(pos["token"]) != pos["shares"] for pos in current["positions"].values()):
                raise ValueError("wallet positions differ from the live journal")
        extra = max(0, cap - current["funding"])
        unallocated = broker.cash() - current["cash"] - sum(book["cash"] for book in others)
        if unallocated < extra:
            raise ValueError(f"the wallet has {dollars(max(unallocated, 0))} not allocated to a strategy, less than "
                             f"the {dollars(extra)} that tier {plan['tier']} allocates to {record.id}")
        current["funding"] += extra
        current["cash"] += extra
        current["peak"] += extra
        current["plan"] = plan
        current["tier_started"] = now
        journal.save(current, "activation", {**authorized, "allocated": extra})
    return current


def reactivate(journal: Journal, record: Record, version: str, now: int) -> dict:
    """Carry the active tier onto new live execution code, as the owner signed it for this live version.

    Only the live modules may differ: the record's own version, its strategy code and params, must be the one the
    tier was activated with, since that is what its evidence or the owner's promotion rests on. The book, limits,
    tier and run stay as they are, and nothing is allocated. A halt stays."""
    state = journal.load()
    if not state:
        raise ValueError(f"{record.id} has no active tier on this worker")
    pin = state["strategy"]
    if state["halt"]:
        raise ValueError(f"{record.id} halted ({state['halt']}); re-activating does not undo a halt")
    if record.id != pin["id"] or record.stage != "live" or record.live_version is None:
        raise ValueError(f"{record.id} is not a live record this journal runs")
    if record.version != pin["version"]:
        raise ValueError(f"{record.id} now has version {record.version}, not the {pin['version']} its tier was "
                         "activated with; a change to the strategy needs a trial, not a re-activation")
    if record.live_version == state["code"]:
        raise ValueError(f"{record.id} already runs live version {state['code']}")
    if version != record.live_version:
        raise ValueError(f"this worker runs {record.id} at live version {record.live_version}, not {version}")
    previous, state["code"] = state["code"], record.live_version
    journal.save(state, "reactivation", {"ts": now, "from": previous, "to": state["code"], "tier": state["plan"]["tier"]})
    return state



def resolve(journal: Journal, broker, now: int, pool: Pool | None = None) -> dict:
    """The owner's signed Reconcile: settle an order whose submission outcome is unknown by what the wallet holds.

    At least five minutes after the order, if the wallet shows no trace of it (its cash and the market's shares are
    what they were when it was journaled, and every position matches the journal), it was not filled: it is recorded
    as empty and the halt it caused is lifted. Otherwise nothing changes. No other halt can be lifted this way."""
    pool = pool or Pool()
    state = journal.load()
    pending = (state or {}).get("pending")
    if not state or state["halt"] != UNKNOWN or not pending or pending.get("receipt") is not None:
        raise ValueError("only a strategy halted on an order whose outcome is unknown can be reconciled")
    req = OrderRequest(**pending["request"])
    if req.side not in ("BUY", "SELL") or state["wallet"] != broker.wallet:
        raise ValueError("this order cannot be reconciled here")
    if now - req.ts < SETTLE_S:
        raise ValueError(f"wait until {SETTLE_S // 60} minutes after the order, so a fill would have reached the wallet")
    with pool.lock():
        if any(book["pending"] for book in pool.others(broker.wallet)):
            raise ValueError("another strategy's order is settling on the wallet; try again in a minute")
        cash, shares = broker.cash(), broker.shares(req.token)
        if cash != pending["wallet_cash"] or shares != pending["shares_before"]:
            raise ValueError(f"the wallet changed since the order (cash {dollars(cash - pending['wallet_cash'])}, "
                             f"{(shares - pending['shares_before']) / UNIT:g} shares), so it stays halted")
        if any(broker.shares(position["token"]) != position["shares"] for position in state["positions"].values()):
            raise ValueError("wallet positions differ from the live journal, so it stays halted")
        state["pending"], state["halt"] = None, ""
        journal.save(state, "order_outcome", {**asdict(req), "receipt": {}, "cash_delta": 0, "shares_delta": 0,
                                              "status": "empty", "reconciled_at": now})
    return state

class LiveOptions:
    def __init__(self, journal: Journal, broker, api: Api, feeds=None, clock=time.time, pool: Pool | None = None):
        state = journal.load()
        if not state or state["wallet"] != broker.wallet:
            raise ValueError("activate a tier for this wallet first")
        pin = state["strategy"]
        record = Record(pin["id"], pin["kind"], "live", pin["params"])
        if record.version != pin["version"] or record.live_version != state["code"]:
            raise ValueError(f"this code runs {pin['id']} as another version; it needs fresh evidence and a new activation")
        self.journal, self.broker, self.state, self.record = journal, broker, state, record
        self.clock, self.pool = clock, pool or Pool()
        self.cap = units(state["plan"]["capital_limit"])
        self.loss = units(state["plan"]["loss_limit"])
        self.cfg = sized(record, state["plan"]["capital_limit"], state["plan"]["loss_limit"])
        self.market = OptionMarkets(api, self.cfg, feeds)
        self.unavailable = ""  # why the last send left its market alone, if the market itself was the reason
        self.noted: dict[str, str] = {}  # the reason last printed for each market passed over
        for condition, position in state["positions"].items():
            self.market.books[condition] = Target(**position["target"])

    @property
    def positions(self) -> dict:
        return self.state["positions"]

    def halt(self, reason: str) -> None:
        self.state["halt"] = reason
        self.journal.save(self.state, "halt", {"reason": reason})

    def reconcile(self) -> bool:
        pending = self.state["pending"]
        if pending is None:
            return True
        req = OrderRequest(**pending["request"])
        receipt = pending.get("receipt")
        if req.side == "REDEEM":
            expected = pending["shares_before"]
        elif receipt is None:
            self.halt(UNKNOWN)
            return False
        else:
            expected = self.broker.settled_shares(receipt, req) if receipt else 0
            if expected is None:
                return False
        status = "settled" if expected else "empty"

        cash, shares = self.broker.cash(), self.broker.shares(req.token)
        before = pending["shares_before"]
        delta_cash, delta_shares = cash - pending["wallet_cash"], shares - before
        if status == "empty":
            if delta_cash or delta_shares:
                self.halt("wallet changed after a rejected order")
                return False
        elif req.side == "BUY":
            if delta_shares != expected or delta_cash >= 0:
                return False  # the wallet view has not caught up to settlement
            old_cost = self.positions.get(req.condition, {}).get("cost", 0)
            target = pending["target"]
            target["last_entry"] = req.ts
            self.state["last_entries"][req.condition] = req.ts
            self.positions[req.condition] = {"token": req.token, "shares": shares, "cost": old_cost - delta_cash,
                                             "target": target, "yes": req.token == target["yes_token"]}
            if -delta_cash > req.reserve:
                self.state["halt"] = "settled buy exceeded the reserved debit"
        elif req.side == "SELL":
            if -delta_shares != expected or expected > req.amount or delta_cash <= 0:
                return False
            if shares:
                position = self.positions[req.condition]
                position["shares"] = shares
                position["cost"] = (position["cost"] * shares + before - 1) // before
            else:
                del self.positions[req.condition]
        else:
            if shares or delta_cash != req.amount:
                return False
            del self.positions[req.condition]

        self.state["cash"] += delta_cash
        self.state["pending"] = None
        self.journal.save(self.state, "order_outcome", {
            **asdict(req), "receipt": receipt, "cash_delta": delta_cash, "shares_delta": delta_shares, "status": status,
        })
        return True

    def short(self, cash: int, others: list[dict]) -> bool:
        """Halt when the wallet holds less than the books' cash: money they own left it outside their orders."""
        books = self.state["cash"] + sum(book["cash"] for book in others)
        if cash < books:
            self.halt(f"the wallet holds {dollars(cash)}, less than the {dollars(books)} in its strategies' books")
        return cash < books

    def covered(self) -> bool:
        """Whether the wallet holds every book's cash; not judged while another book's order settles."""
        with self.pool.lock():
            others = self.pool.others(self.broker.wallet)
            return any(book["pending"] for book in others) or not self.short(self.broker.cash(), others)

    def debit_room(self) -> int:
        cost = sum(pos["cost"] for pos in self.positions.values())
        cash_floor = max(0, self.state["funding"] - self.loss)
        return min(self.state["cash"] - cash_floor, self.cap - cost)

    def send(self, req: OrderRequest, target: Target) -> bool:
        """Journal before submitting so a crash cannot silently replay an order.

        A market this book may not enter (another book or the wallet already holds it) is left alone, with the
        reason in `unavailable`, so the poll can go on to the next market."""
        self.unavailable = ""
        held = self.positions.get(req.condition)
        shares = held["shares"] if held else 0
        if self.state["pending"] or self.state["halt"]:
            return False
        if req.condition != target.condition_id or (held and held["token"] != req.token):
            raise ValueError("the request does not match this market position")
        if req.side == "BUY":
            if not 0 < req.amount * 2 <= req.reserve <= self.debit_room():
                return False
        elif req.side == "SELL":
            if not 0 < req.amount <= shares:
                return False
        elif req.side != "REDEEM" or not shares or req.amount not in (0, shares):
            return False
        with self.pool.lock():
            others = self.pool.others(self.broker.wallet)
            if any(book["pending"] for book in others):
                return False  # one order settles on the wallet at a time
            if held is None and any(req.condition in book["positions"] for book in others):
                self.unavailable = "another strategy holds this market"
                return False
            cash = self.broker.cash()
            if self.short(cash, others):
                return False
            if held is None:
                if any(self.broker.shares(token) for token in (target.yes_token, target.no_token) if token):
                    self.unavailable = "the wallet holds this market outside the books"
                    return False
            elif self.broker.shares(req.token) != shares:
                self.halt("the wallet's shares differ from the journal")
                return False
            self.state["pending"] = {"request": asdict(req), "shares_before": shares, "wallet_cash": cash,
                                     "target": asdict(target)}
            self.journal.save(self.state, "order_intent", asdict(req))
        if req.side == "REDEEM":
            self.broker.redeem(req.condition)
        else:
            receipt = self.broker.submit(req)
            self.state["pending"]["receipt"] = receipt or {}
            self.journal.save(self.state, "order_receipt", self.state["pending"]["receipt"])
        return self.reconcile()

    def make_request(self, target: Target, action: TakeOrder, books: dict, now: int) -> OrderRequest | None:
        condition = target.condition_id
        position = self.positions.get(condition)
        entering = action.reason == "take"
        yes = (action.shares > 0) if entering else (position and position["yes"])
        token = target.yes_token if yes else target.no_token
        if not token or (position and token != position["token"]) or (not entering and position is None):
            return None
        book = books.get(token)
        side = "BUY" if entering else "SELL"
        levels = book.get("asks" if entering else "bids", []) if book else []
        if not levels or not -1000 <= now * 1000 - book["ts"] <= 30_000:
            return None
        price, size = levels[0]
        bound = action.price if yes else round(1 - action.price, 6)
        if not 0 < price < 1 or size <= 0 or (entering and price > bound) or (not entering and price < bound):
            return None
        qty = min(abs(action.shares), size)
        if not entering:
            amount = min(math.floor(qty * UNIT), position["shares"])
            return OrderRequest(condition, token, side, price, amount, 0, now) if amount else None

        # Reserve up to another notional for fees. This covers the current fee schedule without relying on a fee quote.
        amount = min(math.floor(qty * price * UNIT), self.debit_room() // 2) // CENT * CENT
        # The order library spends the amount less its fee estimate, which must still reach the exchange's minimum.
        smallest = math.ceil(MIN_BUY / (1 - target.fee_rate) / CENT) * CENT + CENT
        return OrderRequest(condition, token, side, price, amount, amount * 2, now) if amount >= smallest else None

    @staticmethod
    def liquidation_value(position: dict, book: dict) -> int:
        left, value = position["shares"] / UNIT, 0.0
        fee_rate = position["target"]["fee_rate"]
        for price, quantity in book.get("bids", []):
            size = min(left, quantity)
            value += size * (price - fee_rate * price * (1 - price))
            left -= size
            if left <= 0:
                break
        return max(0, math.floor(value * UNIT))

    def snapshot(self, now: int, value: int) -> dict:
        equity = self.state["cash"] + value
        self.state["peak"] = max(equity, self.state["peak"])
        if not self.state["halt"] and self.state["peak"] - equity >= self.loss:
            self.halt("loss limit reached")
        row = {"ts": now, "equity": equity / UNIT, "halted": bool(self.state["halt"]),
               "run": self.state["run"], "version": self.state["code"], "tier": self.state["plan"]["tier"]}
        if now > self.state["last_snapshot"]:
            self.state["last_snapshot"] = now
            self.journal.save(self.state, "equity", row)
        return row

    def poll(self, now: int) -> dict | None:
        if not self.reconcile() or self.state["halt"]:
            return None
        self.broker.validate_account()
        if not self.covered():
            return None

        for condition, target in self.market.books.items():
            position = self.positions.get(condition)
            target.pos = position["shares"] / UNIT * (1 if position["yes"] else -1) if position else 0.0
        try:
            spots, targets = self.market.market_data(now)
            tokens = list(dict.fromkeys(token for target in targets for token in (target.yes_token, target.no_token) if token))
            quoted = self.market.api.books(tokens)
        except (requests.RequestException, RuntimeError) as error:  # a feed failed or timed out: try again next poll
            print(json.dumps({"ts": now, "skipped_poll": f"{type(error).__name__}: {error}"[:300]}), flush=True)
            return None  # no equity row, so a feed that keeps failing shows the strategy as stale
        now = max(now, int(self.clock()))
        # A book's timestamp is when it last changed. A quiet book is old without being wrong:
        # orders need a fresh one, valuation uses the book as it stands.
        books = {token: book for token, book in quoted.items() if -1000 <= now * 1000 - book["ts"] <= 30_000}
        stale_entries = [condition for condition, stamp in self.state["last_entries"].items()
                         if now - stamp >= self.cfg.reentry_s]
        for condition in stale_entries:
            del self.state["last_entries"][condition]
        value = 0
        for position in self.positions.values():
            if position["token"] in quoted:
                position["mark"] = self.liquidation_value(position, quoted[position["token"]])
            value += position.get("mark", position["cost"])  # no book this poll: keep the last value, or cost before the first
        row = self.snapshot(now, value)
        if self.state["halt"]:
            return row
        one_way = {True: 0.0, False: 0.0}
        for position in self.positions.values():
            target = Target(**position["target"])
            one_way[bearish(target, 1 if position["yes"] else -1)] += position["cost"] / UNIT
        deployed = sum(one_way.values())

        for target in targets:
            position = self.positions.get(target.condition_id)
            if position and target.end <= now and self.try_redeem(target, position, now):
                break
            book = books.get(target.yes_token, {})
            if not (book.get("bids") and book.get("asks") and target.asset in self.market.surfaces):
                continue
            (bid, bid_size), (ask, ask_size) = book["bids"][0], book["asks"][0]
            fair = fair_value(target, spots[target.asset], self.market.surfaces[target.asset], now)
            if fair is None:
                continue
            target.last_entry = self.state["last_entries"].get(target.condition_id, 0)
            action = take_order(target, self.cfg, fair, now, bid, bid_size, ask, ask_size, False, deployed, one_way)
            req = self.make_request(target, action, books, now) if action else None
            if req:
                self.send(req, target)
                if not self.unavailable:
                    break  # revalue the whole book before signing the next order
                self.note(target, self.unavailable, now)  # nothing was sent: try the next market
        return row

    def note(self, target: Target, reason: str, now: int) -> None:
        """Print, once per market and reason, why the runner passes over a market it would trade."""
        if self.noted.get(target.condition_id) != reason:
            self.noted[target.condition_id] = reason
            print(json.dumps({"ts": now, "skipped": target.slug, "reason": reason}), flush=True)

    def try_redeem(self, target: Target, position: dict, now: int) -> bool:
        market = self.market.feeds.market(target.condition_id)
        if not market or not market.get("closed") or market.get("umaResolutionStatus") != "resolved":
            return False
        payouts = json.loads(market.get("outcomePrices") or "[]")
        if len(payouts) != 2 or sorted(map(float, payouts)) != [0.0, 1.0]:
            return False
        pays = float(payouts[0 if position["yes"] else 1])
        amount = position["shares"] if pays else 0
        self.send(OrderRequest(target.condition_id, position["token"], "REDEEM", pays, amount, 0, now), target)
        return True


class Gate:
    """Whether the registry lets a live strategy trade: its newest valid snapshot must stage the record live, unchanged.

    The registry is read every every_s seconds. A snapshot that fails its checks, or a source that cannot be
    reached, leaves the last good snapshot in force; it is cached in `cache` for restarts.
    """

    def __init__(self, source, cache: Path, record: Record, every_s: float = 300.0, clock=time.time):
        self.source, self.cache, self.record, self.every_s, self.clock = source, cache, record, every_s, clock
        self.registry: Registry | None = None
        self.error, self.checked_at = "", None

    def sync(self) -> None:
        self.checked_at = self.clock()
        try:
            commit = self.source.head()
            if self.registry is None or commit != self.registry.commit:
                snapshot = self.source.fetch(commit)
                self.registry = parse(snapshot)
                tmp = self.cache.with_suffix(".tmp")
                tmp.write_text(snapshot.to_json())
                tmp.replace(self.cache)
            self.error = ""
        except Exception as error:  # an unreachable or broken registry keeps the last good snapshot in force
            self.error = f"{type(error).__name__}: {error}"
            if self.registry is None and self.cache.exists():
                try:
                    self.registry = parse(Snapshot.from_json(self.cache.read_text()))
                except Exception:
                    pass

    def check(self) -> str:
        """Why the strategy may not trade now, or "" if it may."""
        if self.checked_at is None or self.clock() - self.checked_at >= self.every_s:
            self.sync()
        if self.registry is None:
            return f"no registry snapshot ({self.error or 'not read yet'})"
        found, mine = self.registry.record(self.record.id), self.record
        if found is None or found.id != mine.id:
            return f"{mine.id} is not in the registry at {self.registry.commit[:12]}"
        if found.stage != "live":
            return f"{mine.id} is {found.stage} in the registry at {self.registry.commit[:12]}"
        if found.kind != mine.kind or found.version != mine.version:
            return f"the registry's {mine.id} is version {found.version}, not the activated {mine.version}"
        return ""


PAUSE = "PAUSE"  # in a strategy's directory: written by a pause from the portal or the operator, removed only on resume


def pause_mark(path: Path) -> dict | None:
    """The pause in force at path, or None. A marker that cannot be read still pauses."""
    if not path.exists():
        return None
    try:
        mark = json.loads(path.read_text())
        return mark if isinstance(mark, dict) else {}
    except (OSError, ValueError):
        return {}


def write_pause(path: Path, by: str, now: int, requested_at: int | None = None) -> dict:
    """Pause the strategy whose directory holds path, keeping when an earlier pause began."""
    since = (pause_mark(path) or {}).get("since")
    mark = {"by": by, "requested_at": requested_at, "since": since if type(since) is int else now}
    temporary = path.with_name(PAUSE + ".tmp")
    temporary.write_text(json.dumps(mark))
    temporary.replace(path)
    return mark


def cycle(strategy: LiveOptions, gate: Gate, stop: Path, now: int, pause: Path | None = None) -> tuple[dict | None, str]:
    """One poll of a running tier: halt on a STOP file, pause while a PAUSE file exists or the registry says so,
    otherwise trade.

    Returns the equity row, if one was taken, and why the strategy is paused ("" if it is not).
    """
    if stop.exists() and not strategy.state["halt"]:
        strategy.halt("STOP file")
    if strategy.state["halt"]:
        return None, ""
    mark = pause_mark(pause) if pause is not None else None
    reason = f"paused by the {mark.get('by') or 'operator'}" if mark is not None else gate.check()
    if reason:
        strategy.reconcile()  # settle an order already sent; send nothing new
        return None, reason
    return strategy.poll(now), ""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=Path("data/live"), help="journal root; each strategy uses <root>/<id>")
    parser.add_argument("--registry", default=os.environ.get("REGISTRY", DEFAULT),
                        help=f"registry directory or github:OWNER/REPO#BRANCH (default $REGISTRY or {DEFAULT})")
    commands = parser.add_subparsers(dest="command", required=True)
    promote = commands.add_parser("activate", help="check an approved trial and activate its tier for the strategy")
    promote.add_argument("id", help="the live record")
    promote.add_argument("trial", help="the approved trial in the registry")
    promote.add_argument("--capital", type=float, required=True, help="the approved capital limit in USD, restated")
    promote.add_argument("--loss-limit", type=float, required=True, help="the approved loss limit in USD, restated")
    promote.add_argument("--evidence", type=Path, help="the trial's evidence folder from pipeline trial-score (first tier)")
    promote.add_argument("--manual", action="store_true",
                         help="confirm an owner's manual promotion (pipeline promote), which rests on no trial")
    settle = commands.add_parser("reconcile", help="settle an order whose outcome is unknown by the wallet (the owner's signed action)")
    settle.add_argument("id", help="the live record")
    again = commands.add_parser("reactivate", help="carry the active tier onto this host's live code (the owner's signed action)")
    again.add_argument("id", help="the live record")
    again.add_argument("version", help="the live version the owner signed for, restated")
    runner = commands.add_parser("run", help="trade the active tier while the registry stages the record live")
    runner.add_argument("id")
    runner.add_argument("--cycles", type=int)
    for name, text in (("status", "read the active tier and runtime state"), ("equity", "export live equity as JSONL"),
                       ("export", "the active tier and equity, without the wallet, for pipeline trial-start and trial-score")):
        commands.add_parser(name, help=text).add_argument("id")
    args = parser.parse_args()
    broker = None
    try:
        if not NAME.fullmatch(args.id):
            raise ValueError("the strategy id must be a registry record id")
        directory = args.root / args.id
        read_only = args.command in {"status", "equity", "export"}
        journal_path = directory / JOURNAL
        if read_only and not journal_path.is_file():
            raise ValueError(f"no live journal exists for {args.id}")
        context = closing(Journal(journal_path, read_only=True)) if read_only else locked_journal(directory)
        with context as journal:
            if args.command == "status":
                print(json.dumps(journal.load(), indent=2))
            elif args.command == "equity":
                for row in journal.equity():
                    print(json.dumps(row))
            elif args.command == "export":
                print(json.dumps(export(journal, int(time.time()))))
            elif args.command == "activate":
                source = open_source(args.registry)
                registry = parse(source.fetch(source.head()))
                now = int(time.time())
                decision, record = authorize(registry, args.id, args.trial, args.capital, args.loss_limit,
                                             journal.load(), now, args.evidence, journal.equity(), args.manual)
                broker = make_options_broker()
                state = activate(journal, broker, decision, now, record, Pool(args.root, args.id))
                print(json.dumps({"run": state["run"], "version": state["code"], "registry": registry.commit,
                                  **state["plan"]}, indent=2))
            elif args.command == "reconcile":
                broker = make_options_broker()
                state = resolve(journal, broker, int(time.time()), Pool(args.root, args.id))
                print(json.dumps({"run": state["run"], "reconciled": True, "halt": state["halt"]}))
            elif args.command == "reactivate":
                source = open_source(args.registry)
                registry = parse(source.fetch(source.head()))
                record = registry.record(args.id)
                if record is None:
                    raise ValueError(f"the registry has no record {args.id}")
                state = reactivate(journal, record, args.version, int(time.time()))
                print(json.dumps({"run": state["run"], "version": state["code"], "tier": state["plan"]["tier"],
                                  "registry": registry.commit}))
            else:
                if args.cycles is not None and args.cycles < 1:
                    raise ValueError("--cycles must be positive")
                if not journal.load():
                    raise ValueError(f"activate an approved tier for {args.id} before running")
                broker = make_options_broker()
                strategy = LiveOptions(journal, broker, Api(), pool=Pool(args.root, args.id))
                if strategy.record.id != args.id:
                    raise ValueError(f"the journal in {directory} belongs to {strategy.record.id}")
                gate = Gate(open_source(args.registry), directory / "registry.json", strategy.record)
                paused, cycles = None, 0
                while args.cycles is None or cycles < args.cycles:
                    started = time.time()
                    row, reason = cycle(strategy, gate, directory / "STOP", int(started), directory / PAUSE)
                    if reason != paused:
                        commit = gate.registry.commit if gate.registry else None
                        print(json.dumps({"ts": int(started), "paused": reason or None, "registry": commit}), flush=True)
                        paused = reason
                    if row:
                        print(json.dumps(row), flush=True)
                    if strategy.state["halt"]:
                        raise ValueError(strategy.state["halt"])
                    cycles += 1
                    if args.cycles is None or cycles < args.cycles:
                        time.sleep(max(0.0, strategy.cfg.poll_s - (time.time() - started)))
    except (OSError, ValueError, RuntimeError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")
    finally:
        if broker is not None:
            broker.close()


if __name__ == "__main__":
    main()
