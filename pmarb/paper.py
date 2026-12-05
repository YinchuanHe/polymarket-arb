"""Paper trader for the small-size maker strategy. It places no real orders.

    python -m pmarb.paper                 # run until stopped
    python -m pmarb.paper --cycles 20     # run a fixed number of polling cycles
    python -m pmarb.paper --report        # summarise what has been logged so far

It rests one small virtual bid and ask at the best prices of a handful of
markets and decides fills from the public trade tape, pessimistically:

- a virtual order that joins a price level goes to the back of the queue shown there;
- one that improves the best price by a tick starts a new level with nothing ahead of it
  (optimistic: a real order there could be outbid before it trades);
- trades at its price eat that queue first, and only the remainder fills it;
- a trade through its price fills it, but never for more than the trade's size;
- trades in the same second as the placement are ignored.

The trade tape is served from a five-minute cache, so each poll asks for a fresh copy.
Even then it trails the order book by a few seconds, so two more rules stop the fills
that hurt most from going missing:

- when the other side of the book moves past an order's price, the order is filled there
  and then: a real order would have been hit on the way. The other side merely arriving
  at the same price does not count, because that is usually another maker stepping into
  the spread, who would have stayed a tick away had a real order been there;
- an order that is pulled or moved still takes the trades that happened while it was
  resting, for as long as the tape may be late in reporting them.

It pulls its quotes for a cooldown after a large taker trade or a fast move.

It also estimates the liquidity reward its resting orders would earn (see
reward_share). That estimate is logged next to the P&L and is never part of it.

This module trades two strategy kinds, each with its own cash, state and logs:

- "spread" (above): quote the best prices of liquid, tight markets and earn the spread;
- "farm": quote the minimum size that earns liquidity rewards, set back from the
  midpoint, in the markets where that is estimated to pay most per dollar. It is
  there to measure whether those rewards outweigh what the fills cost.

Which strategies run, with which parameters, comes from the strategy records read by
pmarb/registry.py, which also runs the options taker (pmarb/taker.py) in the same loop.
Each record keeps its state in data/paper/<id>/ so a restart carries on where it stopped.
Set STATUS_TOKEN to also serve a read-only HTTP view of every record (pmarb/status.py).
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .api import Api, token_ids
from .fills import Order, apply_trades, book_paper_fill, crossed_fill, exposure, match_paper_orders, update_paper_orders
from .markout import normalize
from .strategy import (
    FARM, Config, _when, category, desired_quotes, farm_quotes, maker_quotes,
    reward_share, reward_terms, select_farm, select_markets,
)


@dataclass
class Book:
    """One market's paper position and resting orders."""

    slug: str
    question: str
    condition_id: str
    yes_token: str
    category: str
    min_size: float = 5.0
    tick: float = 0.01
    volume24hr: float = 0.0
    reward_rate: float = 0.0  # liquidity reward pool for this market, dollars a day
    reward_spread: float = 0.0  # orders within this distance of the midpoint score
    reward_min_size: float = 0.0  # shares; smaller orders score nothing
    reward: float = 0.0  # estimated reward earned so far, not part of cash or P&L
    pos: float = 0.0  # YES shares; negative is short YES (long NO)
    cash: float = 0.0  # cash flow from fills in this market
    orders: dict = field(default_factory=dict)  # side -> Order
    retired: list = field(default_factory=list)  # pulled orders the tape may still report trades against
    last_mid: float | None = None
    last_trade_ts: int = 0
    seen: list = field(default_factory=list)  # recent transaction hashes
    cooldown_until: int = 0
    active: bool = True  # False once dropped from the selection; position is kept and marked


class Paper:
    def __init__(self, api: Api, cfg: Config, out: Path, version: str = ""):
        self.api, self.cfg, self.out = api, cfg, out
        self.version = version  # the strategy record's version, written into each equity snapshot
        self.books: dict[str, Book] = {}
        self.started = int(time.time())
        self.last_select = 0.0
        self.last_cycle = 0.0
        self.deployed = 0.0  # cash in positions at the last cycle
        self.halted = False
        out.mkdir(parents=True, exist_ok=True)
        self._load()

    # --- persistence
    def _load(self) -> None:
        path = self.out / "state.json"
        if not path.exists():
            return
        state = json.loads(path.read_text())
        self.started, self.halted = state["started"], state["halted"]
        for b in state["books"]:
            b["orders"] = {k: Order(**v) for k, v in b["orders"].items()}
            b["retired"] = [Order(**v) for v in b.get("retired", [])]
            self.books[b["condition_id"]] = Book(**b)

    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "books": [asdict(b) for b in self.books.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # --- one polling cycle
    def reselect(self) -> None:
        now = datetime.now(timezone.utc)
        if self.cfg.strategy == "farm":
            markets = [m for m in self.api.top_markets(2100) if reward_terms(m)["reward_rate"] > 0 and token_ids(m)]
            picked = select_farm(markets, self.api.books([token_ids(m)[0] for m in markets]), self.cfg, now)
        else:
            picked = select_markets(self.api.top_markets(1000), self.cfg, now)
        chosen = {m["conditionId"] for m in picked}
        for cid, b in self.books.items():
            if cid not in chosen and b.active:
                b.active, b.orders, b.retired = False, {}, []
        for m in picked:
            cid = m["conditionId"]
            terms = {"tick": float(m.get("orderPriceMinTickSize") or 0.01),
                     "volume24hr": float(m.get("volume24hr") or 0), **reward_terms(m)}
            if cid in self.books:
                b = self.books[cid]
                b.active = True
                for name, value in terms.items():
                    setattr(b, name, value)
                continue
            self.books[cid] = Book(
                slug=m.get("slug", ""),
                question=m.get("question", ""),
                condition_id=cid,
                yes_token=token_ids(m)[0],
                category=category(m),
                min_size=float(m.get("orderMinSize") or 5),
                last_trade_ts=int(time.time()),
                **terms,
            )
        self.last_select = time.time()

    def cycle(self) -> dict:
        now = int(time.time())
        if time.time() - self.last_select > self.cfg.reselect_hours * 3600:
            self.reselect()
        live = [b for b in self.books.values() if b.active or abs(b.pos) > 1e-9]
        books = self.api.books([b.yes_token for b in live])
        # Credit rewards for the time since the last poll, but not for time spent down.
        elapsed = min(time.time() - self.last_cycle, 2 * self.cfg.poll_s) if self.last_cycle else 0.0
        self.last_cycle = time.time()
        # Markets that were closed out and are no longer quoted still hold what they made or lost.
        equity = self.cfg.start_cash + sum(b.cash for b in self.books.values() if not (b.active or abs(b.pos) > 1e-9))
        deployed = 0.0
        for b in live:
            ob = books.get(b.yes_token)
            if not ob or not ob["bids"] or not ob["asks"]:
                b.orders = {}
                equity += b.cash + b.pos * (b.last_mid or 0.5)
                continue
            (bid, bid_size), (ask, ask_size) = ob["bids"][0], ob["asks"][0]
            mid = (bid + ask) / 2
            if b.active and not self.halted:
                self._trade(b, now, bid, bid_size, ask, ask_size, mid, ob)
                share = reward_share(b.orders, ob["bids"], ob["asks"], b.reward_spread, b.reward_min_size)
                b.reward += b.reward_rate * share * elapsed / 86400
            elif self.cfg.strategy == "farm" and not self.halted:
                # A market the farm has left but still holds: keep offering out of the position.
                # No reward is credited here, which understates it if the pool is still open.
                self._trade(b, now, bid, bid_size, ask, ask_size, mid, ob, reduce_only=True)
            b.last_mid = mid
            equity += b.cash + b.pos * mid
            deployed += exposure(b.pos, mid)
        self.deployed = deployed
        if equity <= self.cfg.start_cash - self.cfg.stop_loss and not self.halted:
            self.halted = True
            for b in self.books.values():
                b.orders, b.retired = {}, []
        snap = {
            "ts": now,
            "equity": round(equity, 2),
            "pnl": round(equity - self.cfg.start_cash, 2),
            "deployed": round(deployed, 2),
            "markets": sum(b.active for b in self.books.values()),
            "resting": sum(len(b.orders) for b in self.books.values()),
            "rewards": round(sum(b.reward for b in self.books.values()), 4),
            "halted": self.halted,
        }
        if self.version:
            snap["version"] = self.version
        self._log("equity.jsonl", snap)
        self._save()
        return snap

    def _fill(self, b: Book, order: Order, shares: float, now: int, mid: float, via: str) -> None:
        sign = 1 if order.side == "bid" else -1
        book_paper_fill(b, sign * shares, order.price)
        self._log(
            "fills.jsonl",
            {"ts": now, "slug": b.slug, "category": b.category, "side": order.side, "price": order.price,
             "shares": round(shares, 2), "mid": mid, "pos": round(b.pos, 2), "via": via},
        )

    def _trade(self, b: Book, now: int, bid: float, bid_size: float, ask: float, ask_size: float, mid: float,
               ob: dict | None = None, reduce_only: bool = False) -> None:
        cfg = self.cfg
        # Trades can show up late and out of order, so look back past the newest one seen.
        since = b.last_trade_ts - cfg.tape_lag_s
        raw = [t for t in self.api.taker_trades(b.condition_id, since, max_pages=1, fresh=True)
               if t["transaction_hash"] not in b.seen]
        trades = normalize(raw)
        if raw:
            b.last_trade_ts = max(b.last_trade_ts, max(t["timestamp"] for t in raw))
            b.seen = (b.seen + [t["transaction_hash"] for t in raw])[-1000:]  # one page of the tape

        for order, filled, via in match_paper_orders(b, trades, now, bid, bid_size, ask, ask_size, cfg.tape_lag_s):
            self._fill(b, order, filled, now, mid, via)

        big = any(cash >= cfg.big_trade_usd for *_, cash in trades)
        fast = b.last_mid is not None and abs(mid - b.last_mid) >= cfg.fast_move
        if big or fast:
            b.cooldown_until = now + cfg.cooldown_s
        want = maker_quotes(b, cfg, now, bid, bid_size, ask, ask_size, ob, reduce_only, self.deployed)
        update_paper_orders(b, want, now, {"bid": bid, "ask": ask}, farm=cfg.strategy == "farm")

    def step(self) -> None:
        """One polling cycle with a log line; an API hiccup must not stop the run."""
        try:
            snap = self.cycle()
            print(f"[{datetime.fromtimestamp(snap['ts'], timezone.utc):%H:%M:%S}] {self.cfg.strategy:<6} equity ${snap['equity']:.2f} "
                  f"pnl {snap['pnl']:+.2f} deployed ${snap['deployed']:.0f} markets {snap['markets']} "
                  f"resting {snap['resting']} rewards ~${snap['rewards']:.2f}{' HALTED' if snap['halted'] else ''}", flush=True)
        except Exception as e:
            print(f"{self.cfg.strategy} cycle failed: {e}", flush=True)


def main() -> None:
    """`python -m pmarb.paper` runs the strategy records, as it did before they existed."""
    from .registry import main as registry_main

    registry_main()


if __name__ == "__main__":
    main()
