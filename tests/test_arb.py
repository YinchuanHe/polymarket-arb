import math

from pmarb.arb import taker_fee_fn, walk_sets

NO_FEE = lambda p: 0.0  # noqa: E731


def test_fee_matches_published_peak():
    # Sports rate 0.05 -> $1.25 per 100 shares at 50c.
    fee = taker_fee_fn({"rate": 0.05, "exponent": 1})
    assert math.isclose(100 * fee(0.5), 1.25)
    assert taker_fee_fn({"rate": 0.05}, enabled=False)(0.5) == 0.0
    assert taker_fee_fn(None)(0.5) == 0.0


def test_no_arbitrage_when_set_costs_more_than_payoff():
    fill = walk_sets([[(0.55, 100)], [(0.50, 100)]], 1.0, [NO_FEE, NO_FEE])
    assert fill.sets == 0 and fill.profit == 0
    assert math.isclose(fill.first_edge, -0.05)


def test_walks_depth_until_edge_runs_out():
    legs = [[(0.40, 10), (0.45, 10), (0.60, 10)], [(0.50, 15), (0.52, 100)]]
    fill = walk_sets(legs, 1.0, [NO_FEE, NO_FEE])
    # 10 @ 0.90, 5 @ 0.95, 5 @ 0.97, then 0.60 + 0.52 > 1 stops it.
    assert math.isclose(fill.sets, 20)
    assert math.isclose(fill.cost, 10 * 0.90 + 5 * 0.95 + 5 * 0.97)
    assert math.isclose(fill.profit, 20 - fill.cost)


def test_fees_can_erase_a_thin_edge():
    fee = taker_fee_fn({"rate": 0.05, "exponent": 1})
    legs = [[(0.49, 100)], [(0.49, 100)]]  # 2c gross edge, ~2.5c of fees
    assert walk_sets(legs, 1.0, [NO_FEE, NO_FEE]).profit > 0
    assert walk_sets(legs, 1.0, [fee, fee]).sets == 0


def test_no_set_pays_k_minus_one():
    # Three exclusive outcomes, NO asks 0.60/0.65/0.70 -> cost 1.95 for a payoff of 2.
    legs = [[(0.60, 50)], [(0.65, 30)], [(0.70, 80)]]
    fill = walk_sets(legs, 2.0, [NO_FEE] * 3)
    assert math.isclose(fill.sets, 30)
    assert math.isclose(fill.profit, 30 * 0.05)


def test_empty_leg_means_no_trade():
    fill = walk_sets([[(0.4, 10)], []], 1.0, [NO_FEE, NO_FEE])
    assert fill.sets == 0 and fill.profit == 0
