"""Pure arbitrage math. No network access here, so it can be unit-tested."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Sequence

Ladder = Sequence[tuple[float, float]]  # (price, size), best price first
FeeFn = Callable[[float], float]  # price -> taker fee per share


def taker_fee_fn(schedule: dict | None, enabled: bool = True) -> FeeFn:
    """Polymarket taker fee per share: rate * (p * (1 - p)) ** exponent."""
    if not enabled or not schedule:
        return lambda p: 0.0
    rate = float(schedule.get("rate") or 0.0)
    exponent = float(schedule.get("exponent") or 1.0)
    return lambda p: rate * (p * (1.0 - p)) ** exponent


@dataclass
class SetFill:
    sets: float  # number of complete sets that can be bought at a positive edge
    cost: float  # total cash paid, fees included
    fees: float  # taker fees inside `cost`
    profit: float  # guaranteed payoff minus cost
    first_edge: float  # edge per set at the top of every book (can be <= 0)

    @property
    def roi(self) -> float:
        return self.profit / self.cost if self.cost > 0 else 0.0


def walk_sets(legs: Sequence[Ladder], payoff: float, fees: Sequence[FeeFn]) -> SetFill:
    """Buy the same quantity of every leg while one more set still costs less than `payoff`.

    Each leg is an ask ladder sorted best (lowest) price first. One "set" is one
    share of every leg and is guaranteed to pay `payoff` in total.
    """
    if not legs or any(len(leg) == 0 for leg in legs):
        return SetFill(0.0, 0.0, 0.0, 0.0, float("-inf"))

    idx = [0] * len(legs)
    left = [leg[0][1] for leg in legs]
    sets = cost = fee_total = 0.0
    first_edge = None

    while True:
        prices = [legs[i][idx[i]][0] for i in range(len(legs))]
        unit_fee = sum(fees[i](prices[i]) for i in range(len(legs)))
        edge = payoff - sum(prices) - unit_fee
        if first_edge is None:
            first_edge = edge
        if edge <= 1e-12:
            break
        qty = min(left)
        sets += qty
        cost += qty * (sum(prices) + unit_fee)
        fee_total += qty * unit_fee
        exhausted = False
        for i in range(len(legs)):
            left[i] -= qty
            if left[i] <= 1e-9:
                idx[i] += 1
                if idx[i] >= len(legs[i]):
                    exhausted = True
                else:
                    left[i] = legs[i][idx[i]][1]
        if exhausted:
            break

    return SetFill(sets, cost, fee_total, sets * payoff - cost, first_edge)
