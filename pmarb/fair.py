"""Option-implied probabilities for crypto target-price markets. Pure functions, no network.

Two kinds of market:
- "above K at a set time": the probability that a lognormal price ends above K;
- "touches K before the end": the first-passage probability of the same process.
Rates are taken as zero. Volatility comes from Deribit's option marks through VolSurface.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

YEAR = 365 * 86400


def norm_cdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def above_prob(spot: float, strike: float, vol: float, years: float) -> float:
    """P(price > strike at expiry) for annualised volatility `vol` and `years` to go."""
    v = vol * math.sqrt(max(years, 0.0))
    if v <= 0:
        return 1.0 if spot > strike else 0.0
    return norm_cdf((math.log(spot / strike) - v * v / 2) / v)


def touch_prob(spot: float, barrier: float, vol: float, years: float) -> float:
    """P(price reaches `barrier` at any time before the end). Works for barriers above or below spot."""
    if spot <= 0 or barrier <= 0:
        return 0.0
    v = vol * math.sqrt(max(years, 0.0))
    b = abs(math.log(barrier / spot))  # distance to the barrier in log terms
    if b == 0:
        return 1.0
    if v <= 0:
        return 0.0
    if barrier > spot:
        return min(1.0, norm_cdf((-b - v * v / 2) / v) + (spot / barrier) * norm_cdf((-b + v * v / 2) / v))
    return min(1.0, norm_cdf((-b + v * v / 2) / v) + (spot / barrier) * norm_cdf((-b - v * v / 2) / v))


def parse_instrument(name: str) -> tuple[int, float] | None:
    """('BTC-11DEC26-60000-C') -> (expiry as a UTC timestamp, strike). Deribit options expire at 08:00 UTC."""
    try:
        _, day, strike, kind = name.split("-")
        if kind not in ("C", "P"):
            return None
        when = datetime.strptime(day, "%d%b%y").replace(hour=8, tzinfo=timezone.utc)
        return int(when.timestamp()), float(strike)
    except (ValueError, AttributeError):
        return None


class VolSurface:
    """Implied volatility by strike and expiry, built from Deribit's option summary rows."""

    def __init__(self, rows: list[dict], now: float):
        slices: dict[int, dict[float, list[float]]] = {}
        for r in rows:
            parsed, iv = parse_instrument(r.get("instrument_name", "")), r.get("mark_iv")
            if not parsed or not iv or iv <= 0 or parsed[0] <= now:
                continue
            slices.setdefault(parsed[0], {}).setdefault(parsed[1], []).append(iv / 100)
        self.now = now
        # expiry -> strikes sorted, each with the mean of its call and put marks
        self.slices = sorted((exp, sorted((k, sum(v) / len(v)) for k, v in strikes.items())) for exp, strikes in slices.items())

    def _at(self, strikes: list[tuple[float, float]], k: float) -> float:
        if k <= strikes[0][0]:
            return strikes[0][1]
        if k >= strikes[-1][0]:
            return strikes[-1][1]
        for (k0, v0), (k1, v1) in zip(strikes, strikes[1:]):
            if k0 <= k <= k1:
                return v0 + (v1 - v0) * (k - k0) / (k1 - k0)
        return strikes[-1][1]

    def iv(self, strike: float, end: float) -> float | None:
        """Annualised volatility to use for `strike` over the period from now to `end`.

        Between two expiries the total variance is interpolated in time; before the first expiry
        and after the last, the nearest expiry's volatility is used.
        """
        if not self.slices or end <= self.now:
            return None
        first, last = self.slices[0], self.slices[-1]
        if end <= first[0]:
            return self._at(first[1], strike)
        if end >= last[0]:
            return self._at(last[1], strike)
        for (e0, s0), (e1, s1) in zip(self.slices, self.slices[1:]):
            if e0 <= end <= e1:
                w0 = self._at(s0, strike) ** 2 * (e0 - self.now)
                w1 = self._at(s1, strike) ** 2 * (e1 - self.now)
                w = w0 + (w1 - w0) * (end - e0) / (e1 - e0)
                return math.sqrt(max(w, 0.0) / (end - self.now))
        return None
