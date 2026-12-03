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
import math
import os
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .api import Api, token_ids
from .markout import normalize


@dataclass
class Config:
    quote_usd: float = 20.0  # cash at risk per resting order
    max_pos_usd: float = 50.0  # stop adding to a position beyond this
    max_markets: int = 20
    start_cash: float = 1000.0
    stop_loss: float = 200.0  # halt everything once equity is down this much
    max_spread: float = 0.03
    mid_band: tuple[float, float] = (0.15, 0.85)
    min_volume: float = 20_000.0
    min_hours_to_end: float = 24.0
    exclude: tuple[str, ...] = ("zero", "tech", "weather")  # categories where makers lost in the markout study
    big_trade_usd: float = 2000.0
    fast_move: float = 0.02  # midpoint change between two polls
    cooldown_s: int = 600
    poll_s: float = 20.0
    reselect_hours: float = 6.0
    improve: bool = True  # step one tick inside the spread when there is room, to be first in line
    max_queue_frac: float = 0.02  # when joining, skip a side whose queue is worth more than this share of 24h volume
    tape_lag_s: int = 60  # how late a fresh copy of the trade tape can be in reporting a trade
    run: str = "2"  # bumped when the fill rules change, so results under different rules never mix
    strategy: str = "spread"  # or "farm"
    farm_depth: float = 0.6  # farm: quote this share of the way from the midpoint to the edge of the reward range
    farm_order_usd: float = 60.0  # farm: skip a market whose minimum rewarded order costs more than this
    max_deployed_usd: float = 0.0  # above this much cash in positions, only quotes that reduce a position; 0 = no limit


# farm2 (2026-12-02): farm1 left $1,036 of positions in 78 markets it had stopped quoting, more than its
# $1,000, and lost $35 in weather markets that resolved within the day. Now it stays inside its capital,
# keeps offering out of a position after leaving a market, and skips weather and anything within 3 days.
FARM = Config(strategy="farm", run="farm2", max_markets=25, max_pos_usd=60.0, mid_band=(0.10, 0.90),
              exclude=("weather",), reselect_hours=1.0, min_hours_to_end=72.0, max_deployed_usd=900.0)


@dataclass
class Order:
    side: str  # "bid" or "ask", in YES terms
    price: float
    size: float  # shares still resting
    queue: float  # shares ahead of us at this price
    ts: int  # when it was placed
    end: int = 0  # when it was pulled; 0 while it is resting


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


def category(m: dict) -> str:
    return (m.get("feeType") or "no_fee").replace("_fees", "").split("_v")[0]


def _when(stamp: str) -> datetime:
    """Parse Gamma's two timestamp styles: 2026-12-01T01:00:00Z and 2026-12-01 01:00:00+00."""
    stamp = stamp.strip().replace(" ", "T").replace("Z", "+00:00")
    if stamp[-3] in "+-":  # "+00" -> "+00:00"
        stamp += ":00"
    return datetime.fromisoformat(stamp)


def select_markets(markets: list[dict], cfg: Config, now: datetime) -> list[dict]:
    """Liquid, tight, fee-paying markets away from resolution or kick-off, one per event, by 24h volume."""
    picked, events = [], set()
    for m in sorted(markets, key=lambda m: float(m.get("volume24hr") or 0), reverse=True):
        try:
            bid, ask = float(m["bestBid"]), float(m["bestAsk"])
            end = _when(m["endDate"])
            # A game market can list an end date days after the match; the start is what matters.
            if m.get("gameStartTime"):
                end = min(end, _when(m["gameStartTime"]))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
        mid = (bid + ask) / 2
        event = ((m.get("events") or [{}])[0].get("id")) or m.get("conditionId")
        if (
            not m.get("acceptingOrders")
            or not m.get("feesEnabled")
            or category(m) in cfg.exclude
            or not token_ids(m)
            or float(m.get("volume24hr") or 0) < cfg.min_volume
            or not 0 < ask - bid <= cfg.max_spread + 1e-9  # 0.40 - 0.37 is slightly over 0.03 in floating point
            or not cfg.mid_band[0] <= mid <= cfg.mid_band[1]
            or end - now < timedelta(hours=cfg.min_hours_to_end)
            or event in events
        ):
            continue
        events.add(event)
        picked.append(m)
        if len(picked) >= cfg.max_markets:
            break
    return picked


def apply_trades(order: Order, trades) -> float:
    """Shares of `order` filled by taker trades (ts, YES price, direction, shares, cash). Mutates the order."""
    filled = 0.0
    for ts, price, direction, shares, _ in trades:
        if order.size <= 1e-9:
            break
        if ts <= order.ts or (order.end and ts >= order.end):
            continue
        hits_us = direction == (-1 if order.side == "bid" else 1)  # a taker sell hits bids
        if not hits_us:
            continue
        through = price < order.price - 1e-9 if order.side == "bid" else price > order.price + 1e-9
        if through:
            take = min(order.size, shares)
        elif abs(price - order.price) <= 1e-9:
            ahead = min(order.queue, shares)
            order.queue -= ahead
            take = min(order.size, shares - ahead)
        else:
            continue
        order.size -= take
        filled += take
    return filled


def crossed_fill(order: Order, bid: float, bid_size: float, ask: float, ask_size: float) -> float:
    """Shares of `order` filled because the other side of the book now rests beyond its price.

    A real order there would have been matched on the way, so this is a fill the tape has
    not reported. It is capped at the size showing on the other side. Mutates the order.

    The other side resting at exactly our price is not a fill. In a two-tick spread makers
    on both sides step to the middle tick, and one who found a real order there would have
    stayed back instead of trading with it.
    """
    if order.side == "bid":
        passed, showing = ask < order.price - 1e-9, ask_size
    else:
        passed, showing = bid > order.price + 1e-9, bid_size
    take = min(order.size, showing) if passed else 0.0
    order.size -= take
    return take


def reward_terms(m: dict, today: str | None = None) -> dict:
    """A market's liquidity reward settings, as Book fields.

    A market can list more than one reward entry, for instance yesterday's programme beside
    today's. Only entries in force on `today` (UTC, YYYY-MM-DD) count towards the daily pool.
    """
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    live = [r for r in (m.get("clobRewards") or [])
            if str(r.get("startDate") or "0000")[:10] <= today <= str(r.get("endDate") or "9999")[:10]]
    return {
        "reward_rate": sum(float(r.get("rewardsDailyRate") or 0) for r in live),
        "reward_spread": float(m.get("rewardsMaxSpread") or 0) / 100,  # quoted in cents
        "reward_min_size": float(m.get("rewardsMinSize") or 0),
    }


def reward_share(orders: dict, bids: list, asks: list, max_spread: float, min_size: float) -> float:
    """Estimated share of a market's liquidity reward our resting orders earn at this moment.

    Follows Polymarket's published scoring: an order of at least `min_size` shares within
    `max_spread` of the midpoint scores ((max_spread - distance) / max_spread)^2 * shares.
    A maker is credited with the smaller of its bid and ask scores, or a third of the
    larger one while the midpoint is between 0.10 and 0.90. Rewards are split in
    proportion to that credit.

    The book does not show who owns which order, so everyone else is credited with the
    average of the book's two sides, which is the most they could be getting. The size
    adjustment Polymarket applies to the midpoint is ignored.
    """
    if max_spread <= 0 or not orders or not bids or not asks:
        return 0.0
    ours = {"bid": orders.get("bid"), "ask": orders.get("ask")}
    bid = max(bids[0][0], ours["bid"].price) if ours["bid"] else bids[0][0]  # our orders move the midpoint too
    ask = min(asks[0][0], ours["ask"].price) if ours["ask"] else asks[0][0]
    mid = (bid + ask) / 2

    def score(price: float, size: float) -> float:
        room = max_spread - abs(price - mid)
        return (room / max_spread) ** 2 * size if room > 1e-9 else 0.0

    q_bid, q_ask = (score(o.price, o.size) if o and o.size >= min_size else 0.0 for o in (ours["bid"], ours["ask"]))
    mine = min(q_bid, q_ask)
    if 0.10 <= mid <= 0.90:
        mine = max(mine, max(q_bid, q_ask) / 3)
    others = (sum(score(p, s) for p, s in bids) + sum(score(p, s) for p, s in asks)) / 2
    return mine / (mine + others) if mine > 0 else 0.0


def farm_quotes(bids: list, asks: list, pos: float, cfg: Config, tick: float, reward_spread: float,
                reward_min_size: float, min_size: float = 5.0,
                reduce_only: bool = False) -> dict[str, tuple[float, float, float]]:
    """side -> (price, shares, queue ahead) for a minimum-size quote set back from the midpoint.

    Both prices sit `farm_depth` of the way to the edge of the reward range, rounded away from the
    midpoint to the tick, so they never cross the book. A side is left out when its order would
    cost more than `farm_order_usd` or would add to a full position.

    With `reduce_only`, the only quote is the one that closes the position, for no more shares than
    are held; it needs no new cash, so the cost limit does not apply. A position smaller than the
    exchange's minimum order cannot be quoted and stays.
    """
    if not bids or not asks or reward_spread <= 0:
        return {}
    mid = (bids[0][0] + asks[0][0]) / 2
    if not cfg.mid_band[0] <= mid <= cfg.mid_band[1]:
        return {}
    shares = max(reward_min_size, min_size)
    steps = max(1, round(cfg.farm_depth * reward_spread / tick))
    full = exposure(pos, mid) >= cfg.max_pos_usd
    out = {}
    for side, blocked, ladder in (("bid", full and pos > 0, bids), ("ask", full and pos < 0, asks)):
        if side == "bid":
            price = round(math.floor(mid / tick + 1e-9) * tick - (steps - 1) * tick, 6)  # first tick at or below mid, then back
            if abs(price - mid) < 1e-9:
                price = round(price - tick, 6)
            cost = price
        else:
            price = round(math.ceil(mid / tick - 1e-9) * tick + (steps - 1) * tick, 6)
            if abs(price - mid) < 1e-9:
                price = round(price + tick, 6)
            cost = 1 - price
        size = shares
        if reduce_only:
            if side != ("ask" if pos > 0 else "bid") or abs(pos) < min_size or not 0 < price < 1:
                continue
            size = min(shares, abs(pos))
        elif blocked or not 0 < price < 1 or shares * cost > cfg.farm_order_usd:
            continue
        queue = next((size_at for p, size_at in ladder if abs(p - price) <= 1e-9), 0.0)
        out[side] = (price, size, queue)
    return out


def select_farm(markets: list[dict], books: dict, cfg: Config, now: datetime) -> list[dict]:
    """Rewarded markets ranked by estimated reward per dollar tied up in a farm quote, one per event."""
    scored = []
    for m in markets:
        terms = reward_terms(m)
        ids = token_ids(m)
        ob = books.get(ids[0]) if ids else None
        if terms["reward_rate"] <= 0 or not ob or not m.get("acceptingOrders") or category(m) in cfg.exclude:
            continue
        try:
            end = _when(m["endDate"])
            if m.get("gameStartTime"):
                end = min(end, _when(m["gameStartTime"]))
        except (KeyError, TypeError, ValueError, IndexError, AttributeError):
            continue
        if end - now < timedelta(hours=cfg.min_hours_to_end):
            continue
        tick = float(m.get("orderPriceMinTickSize") or 0.01)
        want = farm_quotes(ob["bids"], ob["asks"], 0.0, cfg, tick, terms["reward_spread"], terms["reward_min_size"],
                           float(m.get("orderMinSize") or 5))
        if len(want) < 2:
            continue
        orders = {side: Order(side, price, shares, queue, 0) for side, (price, shares, queue) in want.items()}
        capital = orders["bid"].size * orders["bid"].price + orders["ask"].size * (1 - orders["ask"].price)
        share = reward_share(orders, ob["bids"], ob["asks"], terms["reward_spread"], terms["reward_min_size"])
        scored.append((terms["reward_rate"] * share / capital, capital, m))
    picked, events, budget = [], set(), cfg.start_cash
    for _, capital, m in sorted(scored, key=lambda x: -x[0]):
        event = ((m.get("events") or [{}])[0].get("id")) or m.get("conditionId")
        if event in events or capital > budget:
            continue
        events.add(event)
        budget -= capital
        picked.append(m)
        if len(picked) >= cfg.max_markets:
            break
    return picked


def exposure(pos: float, mid: float) -> float:
    """Cash tied up in a position: YES shares at mid, or NO shares at 1 - mid."""
    return pos * mid if pos >= 0 else -pos * (1 - mid)


def desired_quotes(
    bid: float, bid_size: float, ask: float, ask_size: float, pos: float, cfg: Config,
    min_size: float = 5.0, tick: float = 0.01, volume24hr: float = float("inf"),
) -> dict[str, tuple[float, float, float]]:
    """side -> (price, shares, queue ahead) to rest. Never adds to a full position.

    With three or more ticks of spread both sides step one tick inside it; with two,
    only the side with the longer queue does. A side that can only join the best
    price is skipped when the queue there is too deep to expect a fill.
    """
    spread = ask - bid
    mid = (bid + ask) / 2
    if not 0 < spread <= cfg.max_spread + 1e-9 or not cfg.mid_band[0] <= mid <= cfg.mid_band[1]:
        return {}
    ticks = round(spread / tick) if cfg.improve else 1
    step = {"bid": ticks >= 3 or (ticks == 2 and bid_size * bid >= ask_size * (1 - ask)),
            "ask": ticks >= 3 or (ticks == 2 and bid_size * bid < ask_size * (1 - ask))}
    full = exposure(pos, mid) >= cfg.max_pos_usd
    out = {}
    for side, blocked, price, size, cost in (
        ("bid", full and pos > 0, bid, bid_size, bid),
        ("ask", full and pos < 0, ask, ask_size, 1 - ask),
    ):
        if blocked:
            continue
        if step[side]:
            price = round(price + tick if side == "bid" else price - tick, 6)
            cost = price if side == "bid" else 1 - price
            queue = 0.0
        elif size * cost > cfg.max_queue_frac * volume24hr:
            continue  # too many shares ahead of us at this level
        else:
            queue = size
        out[side] = (price, max(min_size, round(cfg.quote_usd / cost, 1)), queue)
    return out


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
        b.pos += sign * shares
        b.cash -= sign * shares * order.price
        self._log(
            "fills.jsonl",
            {"ts": now, "slug": b.slug, "category": b.category, "side": order.side, "price": order.price,
             "shares": round(shares, 2), "mid": mid, "pos": round(b.pos, 2), "via": via},
        )

    def _pull(self, b: Book, side: str, now: int) -> None:
        """Cancel a resting order, but keep it around for the trades the tape has yet to report."""
        order = b.orders.pop(side, None)
        if order is not None:
            order.end = now
            b.retired.append(order)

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

        for side, order in list(b.orders.items()):
            for via, filled in (("tape", apply_trades(order, trades)),
                                ("book", crossed_fill(order, bid, bid_size, ask, ask_size))):
                if filled > 0:
                    self._fill(b, order, filled, now, mid, via)
            if order.size <= 1e-9:
                del b.orders[side]
        for order in b.retired:
            filled = apply_trades(order, trades)
            if filled > 0:
                self._fill(b, order, filled, now, mid, "late")
        b.retired = [o for o in b.retired if o.size > 1e-9 and now - o.end <= cfg.tape_lag_s]

        big = any(cash >= cfg.big_trade_usd for *_, cash in trades)
        fast = b.last_mid is not None and abs(mid - b.last_mid) >= cfg.fast_move
        if big or fast:
            b.cooldown_until = now + cfg.cooldown_s
        if now < b.cooldown_until:
            for side in list(b.orders):
                self._pull(b, side, now)
            return

        farm = cfg.strategy == "farm"
        reduce_only = reduce_only or bool(cfg.max_deployed_usd and self.deployed >= cfg.max_deployed_usd)
        if farm:
            ob = ob or {"bids": [(bid, bid_size)], "asks": [(ask, ask_size)]}
            want = farm_quotes(ob["bids"], ob["asks"], b.pos, cfg, b.tick, b.reward_spread, b.reward_min_size, b.min_size,
                               reduce_only)
        else:
            want = desired_quotes(bid, bid_size, ask, ask_size, b.pos, cfg, b.min_size, b.tick, b.volume24hr)
            if reduce_only:
                reducing = "ask" if b.pos > 1e-9 else "bid" if b.pos < -1e-9 else None
                want = {side: quote for side, quote in want.items() if side == reducing}
        best = {"bid": bid, "ask": ask}
        for side in ("bid", "ask"):
            have = b.orders.get(side)
            if side not in want:
                self._pull(b, side, now)
                continue
            price, size, queue = want[side]
            # Leave an order alone while it is still where we want it, or while it is first in
            # line at the best price (someone joined behind us): replacing it would give up its
            # place. One stuck behind a queue has no place worth keeping, so it moves.
            first_in_line = have is not None and have.queue <= 1e-9 and abs(have.price - best[side]) <= 1e-9
            keep = have is not None and (abs(have.price - price) <= 1e-9 or first_in_line)
            if farm:  # a farm quote stays put while the midpoint has drifted less than a quarter of the reward range
                keep = have is not None and abs(have.price - price) <= 0.25 * b.reward_spread + 1e-9
            if not keep:
                self._pull(b, side, now)
                b.orders[side] = Order(side, price, size, queue, now)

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
