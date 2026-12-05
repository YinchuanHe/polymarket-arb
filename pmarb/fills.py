"""Simulated positions and fills for paper strategies. Nothing here talks to an exchange.

Paper strategies that rest orders use the queue and tape rules; strategies that take liquidity
book their fills directly. Live order handling is in pmarb/orders.py.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Order:
    side: str  # "bid" or "ask", in YES terms
    price: float
    size: float  # shares still resting
    queue: float  # shares ahead of us at this price
    ts: int  # when it was placed
    end: int = 0  # when it was pulled; 0 while it is resting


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


def book_paper_fill(book, shares: float, price: float, fee: float = 0.0) -> None:
    """Book a simulated fill in YES terms, with signed shares."""
    book.pos += shares
    book.cash -= shares * price + fee


def match_paper_orders(book, trades, now: int, bid: float, bid_size: float,
                       ask: float, ask_size: float, tape_lag_s: int):
    """Apply tape and book fills, including late trades on cancelled quotes."""
    for side, order in list(book.orders.items()):
        for via, filled in (("tape", apply_trades(order, trades)),
                            ("book", crossed_fill(order, bid, bid_size, ask, ask_size))):
            if filled > 0:
                yield order, filled, via
        if order.size <= 1e-9:
            del book.orders[side]
    for order in book.retired:
        filled = apply_trades(order, trades)
        if filled > 0:
            yield order, filled, "late"
    book.retired = [order for order in book.retired if order.size > 1e-9 and now - order.end <= tape_lag_s]


def update_paper_orders(book, quotes: dict, now: int, best: dict, *, farm: bool) -> None:
    """Apply strategy quotes and retain cancelled orders for late tape reports."""
    for side in ("bid", "ask"):
        have = book.orders.get(side)
        if side in quotes and have is not None:
            price = quotes[side][0]
            if farm:
                keep = abs(have.price - price) <= 0.25 * book.reward_spread + 1e-9
            else:
                first = have.queue <= 1e-9 and abs(have.price - best[side]) <= 1e-9
                keep = abs(have.price - price) <= 1e-9 or first
            if keep:
                continue
        if have is not None:
            del book.orders[side]
            have.end = now
            book.retired.append(have)
        if side in quotes:
            price, size, queue = quotes[side]
            book.orders[side] = Order(side, price, size, queue, now)


def exposure(pos: float, mid: float) -> float:
    """Cash tied up in a position: YES shares at mid, or NO shares at 1 - mid."""
    return pos * mid if pos >= 0 else -pos * (1 - mid)
