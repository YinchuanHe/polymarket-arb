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

Two strategies run side by side, each with its own cash, state and logs:

- "spread" (above): quote the best prices of liquid, tight markets and earn the spread;
- "farm": quote the minimum size that earns liquidity rewards, set back from the
  midpoint, in the markets where that is estimated to pay most per dollar. It is
  there to measure whether those rewards outweigh what the fills cost.

A third, "options" (pmarb/taker.py), takes liquidity in crypto target-price markets
when the price is far from option-implied value. It runs in the same loop.
State lives in data/paper/run<N>/ so a restart carries on where it stopped; N is
Config.run, which changes with the fill rules so that each set starts from a clean slate. Set
STATUS_TOKEN to also serve a read-only HTTP view of the run (pmarb/status.py).
"""

from __future__ import annotations

import argparse
import json
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .api import Api, token_ids
from .markout import normalize
from .orders import Order, apply_trades, book_paper_fill, crossed_fill, match_paper_orders, update_paper_orders
from .strategy import (
    FARM, Config, _when, category, desired_quotes, exposure, farm_quotes, maker_quotes,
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
    def __init__(self, api: Api, cfg: Config, out: Path):
        self.api, self.cfg, self.out = api, cfg, out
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


def run(traders: list[Paper], cycles: int | None) -> None:
    """Poll every trader in turn, forever or for a fixed number of rounds."""
    n = 0
    while cycles is None or n < cycles:
        t0 = time.time()
        for trader in traders:
            trader.step()
        n += 1
        if cycles is None or n < cycles:
            time.sleep(max(0.0, traders[0].cfg.poll_s - (time.time() - t0)))


def report(out: Path, cfg: Config) -> str:
    def rows(name):
        path = out / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    fills, equity = rows("fills.jsonl"), rows("equity.jsonl")
    if not equity:
        return "no paper-trading data yet"
    hours = (equity[-1]["ts"] - equity[0]["ts"]) / 3600
    volume = sum(f["shares"] * f["price"] for f in fills)
    # Spread captured at the fill, against the midpoint seen in the same poll.
    captured = sum(f["shares"] * (f["mid"] - f["price"]) * (1 if f["side"] == "bid" else -1) for f in fills)
    last = equity[-1]
    lines = [
        f"Paper run: {hours:.1f} h, {len(equity)} polls, {last['markets']} markets quoted{' (HALTED by stop-loss)' if last['halted'] else ''}",
        f"Fills: {len(fills)}  traded ${volume:,.2f}  spread captured at fill ${captured:+.2f}",
        f"P&L: {last['pnl']:+.2f} on ${cfg.start_cash:,.0f}  (deployed now ${last['deployed']:.2f}, "
        f"worst {min(e['pnl'] for e in equity):+.2f}, best {max(e['pnl'] for e in equity):+.2f})",
        f"Estimated liquidity rewards: ${last.get('rewards', 0.0):.2f} (not included in P&L)",
    ]
    by = {}
    for f in fills:
        g = by.setdefault(f["slug"], [0, 0.0])
        g[0] += 1
        g[1] += f["shares"] * f["price"]
    for slug, (n, vol) in sorted(by.items(), key=lambda kv: -kv[1][1])[:10]:
        lines.append(f"  {n:>3} fills  ${vol:>8,.2f}  {slug[:70]}")
    return "\n".join(lines)


def main() -> None:
    p = argparse.ArgumentParser(description="Paper trader for the small-size maker strategy (no real orders)")
    p.add_argument("--cycles", type=int, help="stop after this many polls")
    p.add_argument("--report", action="store_true")
    p.add_argument("--out", default="data/paper")
    args = p.parse_args()
    cfg = Config()
    out = Path(args.out) / f"run{cfg.run}"
    from .taker import Taker, TakerConfig  # here, because taker.py imports from this module

    farm_out = Path(args.out) / FARM.run
    opt_cfg = TakerConfig()
    opt_out = Path(args.out) / opt_cfg.run
    if args.report:
        print(report(out, cfg))
        print("\nReward farm\n" + report(farm_out, FARM))
        print("\nOption-implied value\n" + report(opt_out, opt_cfg))
        return
    token = os.environ.get("STATUS_TOKEN")
    if token:  # optional read-only view of the run; see pmarb/status.py
        from .status import serve

        port = int(os.environ.get("PORT", "8080"))
        serve(out, cfg, token, port, runs={"farm": (farm_out, FARM), "farm1": (Path(args.out) / "farm1", FARM),
                                             "options": (opt_out, opt_cfg)})
        print(f"status endpoint listening on :{port}", flush=True)
    api = Api()
    # The spread strategy was stopped at the 24-hour review on 2026-12-02 (-$67.76 on $5,559 filled).
    # Its record in run2 stays readable through the status endpoint; nothing trades it any more.
    run([Paper(api, FARM, farm_out), Taker(api, opt_cfg, opt_out)], args.cycles)


if __name__ == "__main__":
    main()
