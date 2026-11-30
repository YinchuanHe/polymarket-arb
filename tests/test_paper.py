import json
import math
from datetime import datetime, timezone

from pmarb.paper import Book, Config, Order, Paper, apply_trades, desired_quotes, exposure, select_markets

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


def quotes(bid, ask, pos=0.0, bid_size=100, ask_size=100, tick=0.01, volume=float("inf"), cfg=CFG):
    return desired_quotes(bid, bid_size, ask, ask_size, pos, cfg, 5, tick, volume)


def test_one_tick_spread_joins_the_back_of_the_queue():
    q = quotes(0.40, 0.41, bid_size=300, ask_size=70)
    assert q["bid"] == (0.40, 50.0, 300)  # $20 / 0.40, behind 300 shares
    assert q["ask"][0] == 0.41 and q["ask"][2] == 70
    assert math.isclose(q["ask"][1], round(20 / 0.59, 1))


def test_wide_spread_steps_inside_and_is_first_in_line():
    q = quotes(0.40, 0.43)  # three ticks: both sides improve and still do not cross
    assert q["bid"][0] == 0.41 and q["ask"][0] == 0.42
    assert q["bid"][2] == 0 and q["ask"][2] == 0
    fine = quotes(0.301, 0.308, tick=0.001)
    assert fine["bid"][0] == 0.302 and fine["ask"][0] == 0.307


def test_two_tick_spread_improves_only_the_side_with_the_longer_queue():
    q = quotes(0.40, 0.42, bid_size=5000, ask_size=50)
    assert q["bid"][:1] == (0.41,) and q["bid"][2] == 0
    assert q["ask"][0] == 0.42 and q["ask"][2] == 50
    q = quotes(0.40, 0.42, bid_size=50, ask_size=5000)
    assert q["bid"][0] == 0.40 and q["ask"][0] == 0.41


def test_a_deep_queue_is_skipped_when_we_can_only_join():
    # $40,000 resting at the bid against $100,000 of daily volume: no point queueing behind it.
    q = quotes(0.40, 0.41, bid_size=100_000, ask_size=500, volume=100_000)
    assert set(q) == {"ask"}
    assert set(quotes(0.40, 0.41, bid_size=100_000, ask_size=500)) == {"bid", "ask"}  # volume unknown: no filter


def test_improving_can_be_switched_off():
    q = quotes(0.40, 0.43, cfg=Config(improve=False))
    assert q["bid"][0] == 0.40 and q["ask"][0] == 0.43


def test_no_quotes_on_a_wide_or_extreme_book():
    assert quotes(0.40, 0.50) == {}
    assert quotes(0.95, 0.96) == {}


def test_a_full_position_only_quotes_the_reducing_side():
    assert math.isclose(exposure(200, 0.40), 80) and math.isclose(exposure(-100, 0.40), 60)
    assert set(quotes(0.40, 0.42, pos=200)) == {"ask"}
    assert set(quotes(0.40, 0.42, pos=-200)) == {"bid"}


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


class NoTrades:
    def taker_trades(self, *args, **kwargs):
        return []


def test_resting_orders_keep_their_place_until_the_market_leaves_them(tmp_path):
    paper = Paper(NoTrades(), CFG, tmp_path)
    book = Book("s", "q", "0x1", "tok", "economics", tick=0.01, volume24hr=1e9)
    paper._trade(book, 100, 0.40, 500, 0.43, 500, 0.415)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.41, 100)
    # Someone joins at our improved level: we stay put instead of stepping up again.
    paper._trade(book, 120, 0.41, 80, 0.43, 500, 0.42)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.41, 100)
    # The market moves away: the stale quote is replaced.
    paper._trade(book, 140, 0.37, 500, 0.40, 500, 0.385)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.38, 140)


def test_state_saved_before_these_fields_existed_still_loads(tmp_path):
    old = {"slug": "s", "question": "q", "condition_id": "0x1", "yes_token": "tok", "category": "economics",
           "min_size": 5.0, "pos": 3.0, "cash": -1.2, "orders": {}, "last_mid": 0.4, "last_trade_ts": 0,
           "seen": [], "cooldown_until": 0, "active": True}
    (tmp_path / "state.json").write_text(json.dumps({"started": 1, "halted": False, "books": [old]}))
    book = Paper(NoTrades(), CFG, tmp_path).books["0x1"]
    assert book.pos == 3.0 and book.tick == 0.01 and book.volume24hr == 0.0
