"""Paper strategy four: the options rule sized by a loss budget, with an optional stop on every position.

The markets, the fair value and the entry signal are those of pmarb/taker.py: a crypto target-price market is
bought when the book is `edge_in` below its option-implied value after the fee, and sold when the book lets it
out at fair value or better. What differs is how much is bought, and that a position can have a stop.

- A position is sized by what it can lose, not by what it costs. Each entry risks `risk_share` of the loss
  budget (`stop_loss`). Without a stop a dollar staked risks a dollar. With one it risks `stop_frac + gap_frac`,
  and the stake is the entry's risk divided by that. What a position would return if it were stopped with its
  whole gap allowance is its floor, cost times (1 - stop_frac - gap_frac). An entry is taken only while cash
  plus the floors of every open position stays at or above the starting capital less `book_share` of the loss
  budget, and while the risk open is within that share. So risk open and losses taken since the start cannot
  together pass that share. There is no cap on what is deployed and none on one direction: the budget already
  counts every position as lost to its floor at once, which is what one move of the coin does to a book that
  leans one way.

- `max_hours_left` keeps entries to markets that end within that many hours, so money is not tied up in a
  market a month from its end. It limits entries only: a position is held and sold as before.

- The stop is off at `stop_frac` 1. Below 1, a position is sold when the best bid for the token held is at or
  below its average entry price less `stop_frac` of it, and the best ask is below the entry price. The second
  condition keeps a pulled bid from triggering a sale by itself: while nobody offers the token below what was
  paid, its price has not fallen. The sale takes the bid as it stands, so it can fill below the stop;
  `gap_frac` of the stake is set aside for that. After a stop the market is left alone for `stop_cooldown_s`.

A stop limits the loss only where a bid exists. If every stop failed and every position went to zero the loss
would be the whole cost, book_share * stop_loss / (stop_frac + gap_frac), not the budget.

It places no orders. Trial 28 (research/opt_stops) tested stops on executed prices and they failed: on the
same entries a stop earned about five points less per dollar staked than the exit at fair value, and its fills
landed far enough below it that the larger stake did not earn that back. The record without a stop is the
candidate; a record with one runs beside it to measure the gap on a real book. Each stop logs the price it
wanted and the price it got. State and logs use the layout of the other paper runs, so the status endpoint
serves it.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .api import Api
from .fills import exposure
from .taker import TakeOrder, Taker, Target, fair_value

FLAT = 1e-9


@dataclass
class RiskConfig:
    strategy: str = "optrisk"
    run: str = "risk1"
    start_cash: float = 1000.0
    stop_loss: float = 200.0  # the loss budget: equity this far below the start halts new entries
    risk_share: float = 0.05  # share of the loss budget one entry may lose: all of its stake, or what its stop and gap allow
    book_share: float = 0.8  # share of the loss budget that open risk and losses so far may take together
    stop_frac: float = 1.0  # the stop: this share of the entry price below it; 1 is no stop
    gap_frac: float = 0.0  # share of the stake set aside for a fill below the stop
    max_entries: int = 2  # entries in one market
    edge_in: float = 0.05  # fair value minus price minus fee needed to enter
    price_band: tuple[float, float] = (0.03, 0.97)
    min_hours_left: float = 1.0
    max_hours_left: float = 0.0  # enter only markets that end within this many hours; 0 is no limit
    reentry_s: int = 1800  # wait this long before adding to the same market
    stop_cooldown_s: int = 86400  # after a stop, leave the market alone this long
    chain_every_s: int = 300
    discover_every_s: int = 1800
    poll_s: float = 20.0

    @property
    def risk_per_dollar(self) -> float:
        """What a dollar staked can lose: all of it, or with a stop the stop's share and the gap allowance."""
        return min(1.0, self.stop_frac + self.gap_frac)

    @property
    def risk_usd(self) -> float:
        return self.risk_share * self.stop_loss

    @property
    def stake_usd(self) -> float:
        return self.risk_usd / self.risk_per_dollar

    @property
    def budget_usd(self) -> float:
        return self.book_share * self.stop_loss


def held(target: Target, bid: float, ask: float) -> tuple[float, float]:
    """The best bid and ask of the token the position holds: YES for a positive position, NO for a negative one."""
    return (bid, ask) if target.pos > 0 else (1 - ask, 1 - bid)


def risk_room(cfg: RiskConfig, cash: float, costs) -> float:
    """Dollars of risk an entry may still add. `cash` is the starting capital plus every market's cash;
    `costs` are the costs of the open positions."""
    costs = list(costs)
    floors = sum(costs) * (1 - cfg.risk_per_dollar)
    return min(cash + floors - (cfg.start_cash - cfg.budget_usd), cfg.budget_usd - sum(costs) * cfg.risk_per_dollar)


def risk_order(target: Target, cfg: RiskConfig, fair: float, now: int,
               bid: float, bid_size: float, ask: float, ask_size: float,
               halted: bool, cost: float, room: float) -> TakeOrder | None:
    """Decide whether to cross the book: out at fair value, out at the stop if there is one, or in.

    `cost` is what the open position cost, without fees (0 when flat), and `room` the risk an entry may add."""
    fee_bid = target.fee_rate * bid * (1 - bid)
    fee_ask = target.fee_rate * ask * (1 - ask)
    if target.pos > FLAT and bid - fee_bid >= fair:
        return TakeOrder(-min(target.pos, bid_size), bid, "exit")
    if target.pos < -FLAT and ask + fee_ask <= fair:
        return TakeOrder(min(-target.pos, ask_size), ask, "exit")
    if cfg.stop_frac < 1 and abs(target.pos) > FLAT and cost > 0:
        entry = cost / abs(target.pos)
        token_bid, token_ask = held(target, bid, ask)
        if token_bid <= entry * (1 - cfg.stop_frac) and token_ask < entry:
            if target.pos > 0:
                return TakeOrder(-min(target.pos, bid_size), bid, "stop")
            return TakeOrder(min(-target.pos, ask_size), ask, "stop")
    mid = (bid + ask) / 2
    stake = cfg.stake_usd
    if (not target.active or halted or now - target.last_entry < cfg.reentry_s
            or (target.end - now) / 3600 < cfg.min_hours_left
            or cfg.max_hours_left > 0 and (target.end - now) / 3600 > cfg.max_hours_left
            or not cfg.price_band[0] <= mid <= cfg.price_band[1]
            or room < cfg.risk_usd - 1e-9
            or cost > (cfg.max_entries - 1) * stake + 1e-9):
        return None
    if fair - ask - fee_ask > cfg.edge_in and target.pos >= 0:
        return TakeOrder(min(stake / ask, ask_size), ask, "take")
    if bid - fair - fee_bid > cfg.edge_in and target.pos <= 0:
        return TakeOrder(-min(stake / (1 - bid), bid_size), bid, "take")
    return None


class RiskTaker(Taker):
    """The options paper runner sized by a loss budget. It keeps what each open position cost beside the shared state."""

    def __init__(self, api: Api, cfg: RiskConfig, out: Path, feeds=None, version: str = ""):
        super().__init__(api, cfg, out, feeds, version)
        self.costs: dict[str, float] = {}  # condition id -> cost of the open position, without fees
        path = out / "state.json"
        if path.exists():
            self.costs = json.loads(path.read_text()).get("costs", {})

    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "books": [asdict(b) for b in self.books.values()],
                 "costs": self.costs}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _book(self, t: Target, now: int, order: TakeOrder, mid: float, fair: float | None) -> float:
        """Apply a decision to the paper position and its cost. Returns the cost it added."""
        before, cost = abs(t.pos), self.costs.get(t.condition_id, 0.0)
        self._fill(t, now, order.shares, order.price, order.reason, mid, fair)
        if order.reason == "take":
            added = abs(order.shares) * (order.price if order.shares > 0 else 1 - order.price)
            self.costs[t.condition_id] = cost + added
            t.last_entry = now
            return added
        if order.reason == "stop":  # what the stop wanted against what the book gave
            entry = cost / before
            got = order.price if order.shares < 0 else 1 - order.price
            self._log("stops.jsonl", {"ts": now, "slug": t.slug, "entry": round(entry, 4), "stop": round(entry * (1 - self.cfg.stop_frac), 4),
                                      "got": round(got, 4), "shares": round(abs(order.shares), 2), "left": round(abs(t.pos), 2),
                                      "loss_share": round(1 - got / entry, 4), "fair": None if fair is None else round(fair, 4)})
            t.last_entry = now + self.cfg.stop_cooldown_s - self.cfg.reentry_s  # no entry until the cooldown has passed
        self._close(t, cost * abs(t.pos) / before)
        return 0.0

    def _close(self, t: Target, cost: float) -> None:
        if abs(t.pos) > FLAT:
            self.costs[t.condition_id] = cost
        else:
            self.costs.pop(t.condition_id, None)

    def cycle(self) -> dict:
        now = int(time.time())
        cfg = self.cfg
        spots, live = self.market_data(now)
        books = self.api.books([t.yes_token for t in live]) if live else {}
        cash = cfg.start_cash + sum(t.cash for t in self.books.values())
        room = risk_room(cfg, cash, self.costs.values())
        # Markets that have ended with the position closed still hold what they made or lost.
        equity = cfg.start_cash + sum(t.cash for t in self.books.values() if not (t.active or abs(t.pos) > FLAT))
        for t in live:
            ob = books.get(t.yes_token)
            if not ob or not ob["bids"] or not ob["asks"]:
                if abs(t.pos) > FLAT:
                    self.settle(t, now)
                    self._close(t, self.costs.get(t.condition_id, 0.0))
                equity += t.cash + t.pos * (t.last_mid if t.last_mid is not None else 0.5)
                continue
            (bid, bid_size), (ask, ask_size) = ob["bids"][0], ob["asks"][0]
            mid = (bid + ask) / 2
            fair = fair_value(t, spots[t.asset], self.surfaces[t.asset], now) if t.asset in self.surfaces else None
            t.last_mid, t.last_fair = mid, fair
            if fair is not None:
                order = risk_order(t, cfg, fair, now, bid, bid_size, ask, ask_size, self.halted,
                                   self.costs.get(t.condition_id, 0.0), room)
                if order is not None:
                    room -= self._book(t, now, order, mid, fair) * cfg.risk_per_dollar
            equity += t.cash + t.pos * mid
        if equity <= cfg.start_cash - cfg.stop_loss:
            self.halted = True
        snap = {"ts": now, "equity": round(equity, 2), "pnl": round(equity - cfg.start_cash, 2),
                "deployed": round(sum(exposure(t.pos, t.last_mid if t.last_mid is not None else 0.5) for t in self.books.values()), 2),
                "risk": round(sum(self.costs.values()) * cfg.risk_per_dollar, 2),
                "markets": sum(t.active for t in self.books.values()), "resting": 0, "rewards": 0.0, "halted": self.halted,
                "priced": sum(t.active and t.last_fair is not None for t in self.books.values())}
        if self.version:
            snap["version"] = self.version
        self._log("equity.jsonl", snap)
        self._save()
        return snap
