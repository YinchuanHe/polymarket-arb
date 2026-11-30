import math
from datetime import datetime, timezone

from pmarb.paper import Config, Order, apply_trades, desired_quotes, exposure, select_markets

CFG = Config()


def sell(ts, price, shares):  # taker sells YES: (ts, YES price, direction, shares, cash)
    return (ts, price, -1, shares, shares * price)


def buy(ts, price, shares):
    return (ts, price, 1, shares, shares * price)


def test_queue_ahead_is_filled_before_us():
    order = Order("bid", 0.50, 40, queue=100, ts=0)
    assert apply_trades(order, [sell(1, 0.50, 60)]) == 0  # all of it went to the queue
    assert order.queue == 40
    assert apply_trades(order, [sell(2, 0.50, 70)]) == 30  # 40 to the queue, 30 to us
    assert order.size == 10 and order.queue == 0


def test_trade_through_our_price_fills_up_to_its_size():
    order = Order("bid", 0.50, 40, queue=1000, ts=0)
    assert apply_trades(order, [sell(1, 0.48, 25)]) == 25
    ask = Order("ask", 0.60, 40, queue=1000, ts=0)
    assert apply_trades(ask, [buy(1, 0.62, 500)]) == 40


def test_trades_that_cannot_reach_us_do_nothing():
    order = Order("bid", 0.50, 40, queue=0, ts=10)
    assert apply_trades(order, [sell(10, 0.50, 99)]) == 0  # same second as placement
    assert apply_trades(order, [buy(11, 0.50, 99)]) == 0  # taker buys lift asks, not bids
    assert apply_trades(order, [sell(11, 0.51, 99)]) == 0  # sold at a better bid than ours
    assert order.size == 40


def test_quotes_join_the_best_prices_with_fixed_cash_at_risk():
    q = desired_quotes(0.40, 0.42, 0.0, CFG, 5)
    assert q["bid"] == (0.40, 50.0)  # $20 / 0.40
    assert q["ask"][0] == 0.42 and math.isclose(q["ask"][1], round(20 / 0.58, 1))


def test_no_quotes_on_a_wide_or_extreme_book():
    assert desired_quotes(0.40, 0.50, 0.0, CFG, 5) == {}
    assert desired_quotes(0.95, 0.96, 0.0, CFG, 5) == {}


def test_a_full_position_only_quotes_the_reducing_side():
    assert math.isclose(exposure(200, 0.40), 80) and math.isclose(exposure(-100, 0.40), 60)
    assert set(desired_quotes(0.40, 0.42, 200, CFG, 5)) == {"ask"}
    assert set(desired_quotes(0.40, 0.42, -200, CFG, 5)) == {"bid"}


def market(cid, event, **kw):
    base = {
        "conditionId": cid, "events": [{"id": event}], "bestBid": 0.40, "bestAsk": 0.41, "volume24hr": 50_000,
        "acceptingOrders": True, "feesEnabled": True, "feeType": "economics_fees",
        "clobTokenIds": '["1", "2"]', "endDate": "2027-01-01T00:00:00Z",
    }
    return {**base, **kw}


def test_selection_filters_and_takes_one_market_per_event():
    now = datetime(2026, 11, 30, tzinfo=timezone.utc)
    markets = [
        market("a", "e1", volume24hr=90_000),
        market("b", "e1", volume24hr=80_000),  # same event as a
        market("c", "e2", feeType="zero_fees"),  # excluded category
        market("d", "e3", feesEnabled=False),
        market("e", "e4", bestAsk=0.50),  # too wide
        market("f", "e5", endDate="2026-11-30T12:00:00Z"),  # resolves too soon
        market("g", "e6", volume24hr=5_000),  # too quiet
        market("h", "e7", bestBid=0.02, bestAsk=0.03),  # tail price
        market("i", "e8", feeType="sports_fees_v3", volume24hr=30_000),
        market("j", "e9", gameStartTime="2026-11-30 19:30:00+00", endDate="2026-12-07T19:30:00Z"),  # kicks off today
    ]
    assert [m["conditionId"] for m in select_markets(markets, CFG, now)] == ["a", "i"]
