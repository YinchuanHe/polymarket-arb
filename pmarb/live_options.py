"""Run the options strategy with an approved tier, a dedicated wallet and a durable order journal."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path

from .api import Api
from .orders import make_options_broker
from .promotion import Trial, assess, next_tier
from .strategy import TakeOrder, TakerConfig, bearish, take_order
from .taker import OptionMarkets, Target, fair_value

UNIT = 1_000_000  # collateral and shares both use six base-unit decimals
CENT = UNIT // 100
HOUR = 3600
MIN_FIRST_TRIAL = 72 * HOUR


def units(value: float | str) -> int:
    scaled = Decimal(str(value)) * UNIT
    if not scaled.is_finite() or scaled != scaled.to_integral_value():
        raise ValueError("amounts can have at most six decimal places")
    return int(scaled)


def version() -> str:
    """Fingerprint the files that determine the live signals and execution."""
    directory = Path(__file__).parent
    digest = hashlib.sha256()
    for name in ("api.py", "fair.py", "live_options.py", "orders.py", "promotion.py", "strategy.py", "taker.py"):
        digest.update((directory / name).read_bytes())
    return digest.hexdigest()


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
        journal = Journal(directory / "options.sqlite")
        try:
            yield journal
        finally:
            journal.close()


def qualify(trial: Trial, rows, approval: dict, current: dict | None, now: int,
            fills=None, snapshot: dict | None = None) -> dict:
    """Check evidence and approval before creating or increasing a live budget."""
    if trial.strategy != "options":
        raise ValueError("this execution path supports only the options strategy")
    if trial.tier and trial.scoring != "equity":
        raise ValueError("live tiers are scored on equity until the journal supports per-position scoring")
    if trial.tier == 0:
        if current is not None or trial.run != "opt1" or trial.duration_s < MIN_FIRST_TRIAL or trial.max_gap_s > 300:
            raise ValueError("the first live tier requires a complete 72-hour options paper trial")
    else:
        if (current is None or current["halt"] or current["pending"]
                or trial.tier != current["plan"]["tier"]
                or trial.run != current["run"] or trial.version != current["code"]
                or trial.start_ts < current["tier_started"]
                or units(trial.current_capital) != units(current["plan"]["capital_limit"])
                or units(trial.max_drawdown) > units(current["plan"]["loss_limit"])):
            raise ValueError("the trial does not match the active live tier")
    window = [row for row in rows if row["ts"] >= trial.start_ts]
    if not window or window[0]["ts"] != trial.start_ts:
        raise ValueError("the starting equity snapshot is required")
    if trial.tier:
        window = [row for row in window if row["tier"] == trial.tier and row["run"] == trial.run
                  and row["version"] == trial.version]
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


def activate(journal: Journal, broker, authorized: dict, now: int) -> dict:
    """Fund a first tier or carry the existing wallet and positions into the next."""
    current = journal.load()
    plan = authorized["plan"]
    cap = units(plan["capital_limit"])
    broker.validate_account()
    cash = broker.cash()
    code = version()
    if current is None:
        if not 0 < cash <= cap or broker.has_positions() or plan["tier"] != 1:
            raise ValueError("start with a dedicated wallet holding only approved collateral")
        current = {"wallet": broker.wallet, "run": f"options-live-{now}", "code": code,
                   "funding": cash, "cash": cash, "positions": {}, "pending": None,
                   "halt": "", "peak": cash, "last_snapshot": 0, "last_entries": {}}
    else:
        if current["wallet"] != broker.wallet or current["code"] != code or current["pending"] or current["halt"]:
            raise ValueError("the journal must match the wallet and running strategy with no unresolved orders")
        extra = cash - current["cash"]
        if extra < 0 or current["funding"] + extra > cap:
            raise ValueError("wallet funding is outside the approved limits")
        if any(broker.shares(pos["token"]) != pos["shares"] for pos in current["positions"].values()):
            raise ValueError("wallet positions differ from the live journal")
        current["funding"] += extra
        current["cash"] = cash
        current["peak"] += extra
    current["plan"] = plan
    current["tier_started"] = now
    journal.save(current, "activation", authorized)
    return current


class LiveOptions:
    def __init__(self, journal: Journal, broker, api: Api, feeds=None, clock=time.time):
        state = journal.load()
        if not state or state["wallet"] != broker.wallet or state["code"] != version():
            raise ValueError("activate a tier for this wallet and strategy version first")
        self.journal, self.broker, self.state = journal, broker, state
        self.clock = clock
        capital = state["plan"]["capital_limit"]
        self.cap = units(capital)
        self.loss = units(state["plan"]["loss_limit"])
        self.cfg = TakerConfig(start_cash=capital, stake_usd=capital * 0.02, max_pos_usd=capital * 0.04,
                               max_deployed_usd=capital * 0.30, stop_loss=state["plan"]["loss_limit"])
        self.market = OptionMarkets(api, self.cfg, feeds)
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
            self.halt("submission outcome unknown; reconcile the wallet and order journal")
            return False
        else:
            expected = self.broker.settled_shares(receipt, req) if receipt else 0
            if expected is None:
                return False
        status = "settled" if expected else "empty"

        cash, shares = self.broker.cash(), self.broker.shares(req.token)
        before = pending["shares_before"]
        delta_cash, delta_shares = cash - self.state["cash"], shares - before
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

        self.state["cash"], self.state["pending"] = cash, None
        self.journal.save(self.state, "order_outcome", {
            **asdict(req), "receipt": receipt, "cash_delta": delta_cash, "shares_delta": delta_shares, "status": status,
        })
        return True

    def debit_room(self) -> int:
        cost = sum(pos["cost"] for pos in self.positions.values())
        cash_floor = max(0, self.state["funding"] - self.loss)
        return min(self.state["cash"] - cash_floor, self.cap - cost)

    def send(self, req: OrderRequest, target: Target) -> bool:
        """Journal before submitting so a crash cannot silently replay an order."""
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
        if self.broker.cash() != self.state["cash"] or self.broker.shares(req.token) != shares:
            self.halt("wallet differs from the journal")
            return False
        self.state["pending"] = {"request": asdict(req), "shares_before": shares, "target": asdict(target)}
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
        return OrderRequest(condition, token, side, price, amount, amount * 2, now) if amount >= UNIT else None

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
        if self.broker.cash() != self.state["cash"]:
            self.halt("collateral changed outside a journaled order or tier activation")
            return None

        for condition, target in self.market.books.items():
            position = self.positions.get(condition)
            target.pos = position["shares"] / UNIT * (1 if position["yes"] else -1) if position else 0.0
        spots, targets = self.market.market_data(now)
        tokens = list(dict.fromkeys(token for target in targets for token in (target.yes_token, target.no_token) if token))
        quoted = self.market.api.books(tokens)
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
                break  # revalue the whole book before signing the next order
        return row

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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data/options-live"))
    commands = parser.add_subparsers(dest="command", required=True)
    promote = commands.add_parser("activate", help="verify a completed trial and activate the approved tier")
    promote.add_argument("trial", type=Path)
    promote.add_argument("approval", type=Path)
    promote.add_argument("--paper-equity", type=Path, help="version-verified paper equity JSONL for first activation")
    promote.add_argument("--paper-fills", type=Path, help="complete paper fill log JSONL, for opened_in_window scoring")
    promote.add_argument("--paper-positions", type=Path, help="paper positions snapshot JSON taken after the window")
    runner = commands.add_parser("run", help="execute the active tier")
    runner.add_argument("--cycles", type=int)
    commands.add_parser("status", help="read the active tier and runtime state")
    commands.add_parser("equity", help="export live trial evidence as JSONL")
    args = parser.parse_args()
    broker = None
    try:
        read_only = args.command in {"status", "equity"}
        journal_path = args.out / "options.sqlite"
        if read_only and not journal_path.is_file():
            raise ValueError("no live options journal exists")
        context = closing(Journal(journal_path, read_only=True)) if read_only else locked_journal(args.out)
        with context as journal:
            if args.command == "status":
                state = journal.load()
                print(json.dumps(state, indent=2))
            elif args.command == "equity":
                for row in journal.equity():
                    print(json.dumps(row))
            elif args.command == "activate":
                trial = Trial(**json.loads(args.trial.read_text()))
                approval = json.loads(args.approval.read_text())
                if trial.tier == 0 and not args.paper_equity:
                    raise ValueError("first activation requires --paper-equity")
                if trial.tier and args.paper_equity:
                    raise ValueError("live promotions use evidence from their own journal")
                if trial.tier and (args.paper_fills or args.paper_positions):
                    raise ValueError("live promotions use evidence from their own journal")
                now = int(time.time())
                if args.paper_equity:
                    fills = ([json.loads(line) for line in args.paper_fills.read_text().splitlines() if line.strip()]
                             if args.paper_fills else None)
                    snapshot = json.loads(args.paper_positions.read_text()) if args.paper_positions else None
                    with args.paper_equity.open() as stream:
                        decision = qualify(trial, (json.loads(line) for line in stream if line.strip()),
                                           approval, journal.load(), now, fills, snapshot)
                else:
                    decision = qualify(trial, journal.equity(), approval, journal.load(), now)
                broker = make_options_broker()
                state = activate(journal, broker, decision, now)
                print(json.dumps({"run": state["run"], "version": state["code"], **state["plan"]}, indent=2))
            else:
                if args.cycles is not None and args.cycles < 1:
                    raise ValueError("--cycles must be positive")
                if not journal.load():
                    raise ValueError("activate an approved tier before running")
                broker = make_options_broker()
                strategy = LiveOptions(journal, broker, Api())
                cycles = 0
                while args.cycles is None or cycles < args.cycles:
                    started = time.time()
                    if (args.out / "STOP").exists() and not strategy.state["halt"]:
                        strategy.halt("STOP file")
                    row = strategy.poll(int(started))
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
