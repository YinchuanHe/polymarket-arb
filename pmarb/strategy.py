"""Market selection and order decisions shared by paper trading and replay."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from .api import token_ids
from .orders import Order

if TYPE_CHECKING:
    from .paper import Book
    from .taker import Target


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




def maker_quotes(book: Book, cfg: Config, now: int, bid: float, bid_size: float,
                 ask: float, ask_size: float, order_book: dict | None,
                 reduce_only: bool, deployed: float) -> dict:
    """Return the desired quotes for this poll after inventory and cooldown checks."""
    if now < book.cooldown_until:
        return {}
    reduce_only = reduce_only or bool(cfg.max_deployed_usd and deployed >= cfg.max_deployed_usd)
    if cfg.strategy == "farm":
        order_book = order_book or {"bids": [(bid, bid_size)], "asks": [(ask, ask_size)]}
        return farm_quotes(order_book["bids"], order_book["asks"], book.pos, cfg, book.tick,
                           book.reward_spread, book.reward_min_size, book.min_size, reduce_only)
    want = desired_quotes(bid, bid_size, ask, ask_size, book.pos, cfg, book.min_size, book.tick, book.volume24hr)
    if reduce_only:
        reducing = "ask" if book.pos > 1e-9 else "bid" if book.pos < -1e-9 else None
        return {side: quote for side, quote in want.items() if side == reducing}
    return want


@dataclass
class TakerConfig:
    strategy: str = "options"
    run: str = "opt1"
    start_cash: float = 1000.0
    stake_usd: float = 20.0  # cash put into one entry
    max_pos_usd: float = 40.0  # per market
    max_deployed_usd: float = 300.0  # across all markets: the swings are large, so most of the account stays out
    max_one_way: float = 0.5  # share of that which may sit in bets that all win on a fall, or all on a rise
    edge_in: float = 0.05  # fair value minus price minus fee needed to enter
    stop_loss: float = 200.0
    price_band: tuple[float, float] = (0.03, 0.97)
    min_hours_left: float = 1.0
    reentry_s: int = 1800  # wait this long before adding to the same market
    chain_every_s: int = 300
    discover_every_s: int = 1800
    poll_s: float = 20.0


def bearish(t: Target, shares: float) -> bool:
    """Does holding `shares` of YES in this market (negative: NO) win when the coin falls?"""
    return (t.kind == "down") == (shares > 0)


@dataclass(frozen=True)
class TakeOrder:
    shares: float  # positive buys YES, negative sells YES
    price: float   # in YES terms
    reason: str


def take_order(target: Target, cfg: TakerConfig, fair: float, now: int,
               bid: float, bid_size: float, ask: float, ask_size: float,
               halted: bool, deployed: float, one_way: dict[bool, float]) -> TakeOrder | None:
    """Decide whether to cross the book based on fair value, fees and inventory."""
    fee_bid = target.fee_rate * bid * (1 - bid)
    fee_ask = target.fee_rate * ask * (1 - ask)
    if target.pos > 1e-9 and bid - fee_bid >= fair:
        return TakeOrder(-min(target.pos, bid_size), bid, "exit")
    if target.pos < -1e-9 and ask + fee_ask <= fair:
        return TakeOrder(min(-target.pos, ask_size), ask, "exit")
    mid = (bid + ask) / 2
    if (not target.active or halted or now - target.last_entry < cfg.reentry_s
            or (target.end - now) / 3600 < cfg.min_hours_left
            or not cfg.price_band[0] <= mid <= cfg.price_band[1]
            or deployed + cfg.stake_usd > cfg.max_deployed_usd
            or exposure(target.pos, mid) >= cfg.max_pos_usd):
        return None
    room = cfg.max_one_way * cfg.max_deployed_usd - cfg.stake_usd
    if fair - ask - fee_ask > cfg.edge_in and target.pos >= 0 and one_way[bearish(target, 1)] <= room:
        return TakeOrder(min(cfg.stake_usd / ask, ask_size), ask, "take")
    if bid - fair - fee_bid > cfg.edge_in and target.pos <= 0 and one_way[bearish(target, -1)] <= room:
        return TakeOrder(-min(cfg.stake_usd / (1 - bid), bid_size), bid, "take")
    return None
