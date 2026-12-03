import json
import math
import time
from dataclasses import replace
from datetime import datetime, timezone

from pmarb.paper import (FARM, Book, Config, Order, Paper, apply_trades, crossed_fill, desired_quotes, exposure,
                         farm_quotes, reward_share, reward_terms, select_farm, select_markets)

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


def test_a_pulled_order_only_takes_trades_from_while_it_rested():
    order = Order("bid", 0.50, 40, queue=0, ts=10, end=30)
    assert apply_trades(order, [sell(30, 0.50, 99), sell(45, 0.50, 99)]) == 0  # at or after the pull
    assert apply_trades(order, [sell(29, 0.50, 15)]) == 15


def test_the_book_reaching_our_price_fills_us():
    bid = Order("bid", 0.41, 48, queue=0, ts=0)
    assert crossed_fill(bid, 0.39, 500, 0.42, 500) == 0  # the ask is still above us
    assert crossed_fill(bid, 0.39, 500, 0.41, 500) == 0  # an ask arriving at our price is another maker, not a fill
    assert crossed_fill(bid, 0.38, 500, 0.40, 30) == 30  # only 30 shares are offered below us
    assert crossed_fill(bid, 0.37, 500, 0.40, 500) == 18 and bid.size == 0
    ask = Order("ask", 0.42, 34, queue=200, ts=0)  # the queue ahead of us must have gone first
    assert crossed_fill(ask, 0.42, 500, 0.43, 500) == 0
    assert crossed_fill(ask, 0.44, 500, 0.47, 500) == 34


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


class Tape:
    """Stands in for the trade tape: returns whatever rows have been 'published' so far."""

    def __init__(self):
        self.rows, self.asked = [], []

    def publish(self, ts, side, price, shares):  # a taker order in the YES token
        self.rows.append({"transaction_hash": f"0x{len(self.rows)}", "timestamp": ts, "side": side,
                          "outcome_index": 0, "price": price, "size": shares})

    def taker_trades(self, condition_id, since_ts, max_pages=1, fresh=False):
        assert fresh  # the cached tape can be five minutes old
        self.asked.append(since_ts)
        return [r for r in self.rows if r["timestamp"] >= since_ts]


def paper_book(tmp_path, tape=None, **kw):
    paper = Paper(tape or Tape(), CFG, tmp_path)
    book = Book("s", "q", "0x1", "tok", "economics", tick=0.01, volume24hr=1e9, **kw)
    return paper, book


def fills(tmp_path):
    path = tmp_path / "fills.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_resting_orders_keep_their_place_until_the_market_leaves_them(tmp_path):
    paper, book = paper_book(tmp_path)
    paper._trade(book, 100, 0.40, 500, 0.43, 500, 0.415)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.41, 100)
    # Someone joins at our improved level: we stay put instead of stepping up again.
    paper._trade(book, 120, 0.41, 80, 0.43, 500, 0.42)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.41, 100)
    # The market moves up and away: the stale bid is replaced.
    paper._trade(book, 140, 0.44, 500, 0.47, 500, 0.455)
    assert (book.orders["bid"].price, book.orders["bid"].ts) == (0.45, 140)


def test_an_order_stuck_behind_a_queue_steps_inside_when_the_spread_opens(tmp_path):
    paper, book = paper_book(tmp_path)
    paper._trade(book, 100, 0.40, 500, 0.41, 500, 0.405)  # one tick: join behind 500 shares
    assert (book.orders["bid"].price, book.orders["bid"].queue) == (0.40, 500)
    paper._trade(book, 120, 0.40, 500, 0.43, 500, 0.415)  # the ask backs off: no reason to stay behind them
    assert (book.orders["bid"].price, book.orders["bid"].queue, book.orders["bid"].ts) == (0.41, 0, 120)


def test_a_move_through_our_quote_is_a_fill_even_before_the_tape_reports_it(tmp_path):
    paper, book = paper_book(tmp_path)
    paper._trade(book, 100, 0.40, 500, 0.43, 500, 0.415)
    shares = book.orders["bid"].size
    paper._trade(book, 120, 0.37, 500, 0.40, 500, 0.385)  # the market drops through our 0.41 bid
    assert math.isclose(book.pos, shares) and math.isclose(book.cash, -shares * 0.41)
    assert [(f["side"], f["price"], f["via"]) for f in fills(tmp_path)] == [("bid", 0.41, "book")]
    assert book.orders["bid"].price == 0.38  # and we quote the new market


def test_a_late_trade_report_still_fills_the_order_that_was_resting(tmp_path):
    tape = Tape()
    paper, book = paper_book(tmp_path, tape, last_trade_ts=100)
    paper._trade(book, 100, 0.40, 500, 0.41, 500, 0.405)  # join the 0.41 ask behind 500 shares
    ask_shares = book.orders["ask"].size
    paper._trade(book, 120, 0.38, 500, 0.39, 500, 0.385)  # the market drops and our ask moves down with it
    assert book.orders["ask"].price == 0.39 and [f["side"] for f in fills(tmp_path)] == ["bid"]
    tape.publish(110, "BUY", 0.41, 500 + ask_shares)  # a buy that reached us before the drop, reported late
    tape.publish(120, "BUY", 0.41, 999)  # in the second we moved: neither the old order's nor the new one's
    paper._trade(book, 200, 0.38, 500, 0.39, 500, 0.385)
    assert [(f["side"], f["price"], f["via"]) for f in fills(tmp_path)] == [("bid", 0.40, "book"), ("ask", 0.41, "late")]
    assert tape.asked[-1] == 100 - CFG.tape_lag_s  # it looks back past the newest trade seen
    paper._trade(book, 220, 0.38, 500, 0.39, 500, 0.385)
    assert len(fills(tmp_path)) == 2  # the same report is not counted twice


def test_a_fill_taken_from_the_book_is_not_counted_again_when_the_tape_reports_it(tmp_path):
    tape = Tape()
    paper, book = paper_book(tmp_path, tape, last_trade_ts=100)
    paper._trade(book, 100, 0.40, 500, 0.41, 500, 0.405)
    shares = book.orders["ask"].size
    paper._trade(book, 120, 0.42, 500, 0.43, 500, 0.425)  # the market went up through our 0.41 ask: we were filled
    assert math.isclose(book.pos, -shares)
    tape.publish(110, "BUY", 0.42, 1000 + shares)
    paper._trade(book, 200, 0.42, 500, 0.43, 500, 0.425)
    assert math.isclose(book.pos, -shares) and [f["via"] for f in fills(tmp_path)] == ["book"]


def test_pulled_orders_are_forgotten_once_the_tape_has_caught_up(tmp_path):
    paper, book = paper_book(tmp_path)
    paper._trade(book, 100, 0.40, 500, 0.41, 500, 0.405)
    paper._trade(book, 120, 0.42, 500, 0.43, 500, 0.425)
    assert {o.end for o in book.retired} == {120}
    paper._trade(book, 120 + CFG.tape_lag_s + 1, 0.42, 500, 0.43, 500, 0.425)
    assert book.retired == []


def resting(bid=None, ask=None):
    orders = {}
    if bid:
        orders["bid"] = Order("bid", bid[0], bid[1], 0, 0)
    if ask:
        orders["ask"] = Order("ask", ask[0], ask[1], 0, 0)
    return orders


BIDS, ASKS = [(0.40, 100.0), (0.30, 999.0)], [(0.42, 100.0), (0.60, 999.0)]  # the far levels are out of range


def test_reward_share_matches_an_equal_two_sided_quote():
    # Midpoint 0.41, 3c range: each 100-share level scores (2/3)^2 * 100, ours and theirs alike.
    assert math.isclose(reward_share(resting((0.40, 100), (0.42, 100)), BIDS, ASKS, 0.03, 50), 0.5)


def test_reward_share_for_one_side_is_a_third_except_at_the_extremes():
    assert math.isclose(reward_share(resting(bid=(0.40, 100)), BIDS, ASKS, 0.03, 50), (1 / 3) / (1 / 3 + 1))
    low_bids, low_asks = [(0.04, 100.0)], [(0.06, 100.0)]
    assert reward_share(resting(bid=(0.04, 100)), low_bids, low_asks, 0.03, 50) == 0
    assert reward_share(resting((0.04, 100), (0.06, 100)), low_bids, low_asks, 0.03, 50) > 0


def test_orders_too_small_or_too_far_earn_no_reward():
    assert reward_share(resting((0.40, 40), (0.42, 40)), BIDS, ASKS, 0.03, 50) == 0  # under the minimum size
    assert reward_share(resting((0.40, 100), (0.42, 100)), BIDS, ASKS, 0.01, 50) == 0  # 1c from mid with a 1c range
    assert reward_share(resting((0.40, 100), (0.42, 100)), BIDS, ASKS, 0.0, 50) == 0  # no reward programme
    assert reward_share({}, BIDS, ASKS, 0.03, 50) == 0


def test_stepping_inside_the_spread_earns_a_bigger_share():
    wide_bids, wide_asks = [(0.40, 100.0)], [(0.44, 100.0)]
    joined = reward_share(resting((0.40, 100), (0.44, 100)), wide_bids, wide_asks, 0.03, 50)
    inside = reward_share(resting((0.41, 100), (0.43, 100)), wide_bids, wide_asks, 0.03, 50)
    assert inside > joined > 0


def test_reward_terms_are_read_from_the_market():
    m = {"clobRewards": [{"rewardsDailyRate": 100}, {"rewardsDailyRate": 25}], "rewardsMaxSpread": 4.5, "rewardsMinSize": 50}
    assert reward_terms(m) == {"reward_rate": 125.0, "reward_spread": 0.045, "reward_min_size": 50.0}
    assert reward_terms({}) == {"reward_rate": 0.0, "reward_spread": 0.0, "reward_min_size": 0.0}


def test_only_reward_entries_in_force_today_count():
    m = {"clobRewards": [{"rewardsDailyRate": 40, "startDate": "2026-11-01", "endDate": "2026-11-30"},  # ended yesterday
                         {"rewardsDailyRate": 13, "startDate": "2026-12-01", "endDate": "2500-12-31"},
                         {"rewardsDailyRate": 99, "startDate": "2026-12-05", "endDate": "2500-12-31"}]}  # not started
    assert reward_terms(m, today="2026-12-01")["reward_rate"] == 13.0
    assert reward_terms(m, today="2026-11-30")["reward_rate"] == 40.0
    assert reward_terms({"clobRewards": [{"rewardsDailyRate": 7}]}, today="2026-12-01")["reward_rate"] == 7.0  # undated entries count


class Exchange(Tape):
    """One rewarded market with a fixed book, enough to run whole polling cycles."""

    def top_markets(self, n):
        return [market("0x1", "e1", bestBid=0.40, bestAsk=0.41, rewardsMaxSpread=3.0, rewardsMinSize=20,
                       clobRewards=[{"rewardsDailyRate": 864.0}], endDate="2099-01-01T00:00:00Z")]

    def books(self, tokens):
        return {"1": {"bids": [(0.40, 150.0)], "asks": [(0.41, 150.0)], "ts": 0}}


def test_rewards_build_up_with_time_and_stay_out_of_the_pnl(tmp_path):
    paper = Paper(Exchange(), CFG, tmp_path)
    first = paper.cycle()
    assert first["rewards"] == 0 and first["resting"] == 2  # nothing is credited before the first poll
    book = paper.books["0x1"]
    share = reward_share(book.orders, [(0.40, 150.0)], [(0.41, 150.0)], 0.03, 20)
    assert 0 < share < 0.5  # 50 and 33.9 shares against 150 a side
    paper.last_cycle = time.time() - 20
    snap = paper.cycle()
    assert math.isclose(snap["rewards"], 864 * share * 20 / 86400, rel_tol=0.05)  # $864 a day is 1c a second
    assert snap["pnl"] == 0
    paper.last_cycle = time.time() - 3600  # an hour of downtime is credited as two polls at most
    assert paper.cycle()["rewards"] < snap["rewards"] * 3.2


def test_farm_quotes_sit_back_from_the_midpoint_at_the_minimum_rewarded_size():
    # Midpoint 0.405, reward range 4.5c: 60% of the way is 2.7c, three ticks, counted from the tick next to mid.
    q = farm_quotes([(0.40, 500.0), (0.38, 70.0)], [(0.41, 500.0), (0.43, 90.0)], 0.0, FARM, 0.01, 0.045, 50)
    assert q["bid"] == (0.38, 50, 70.0) and q["ask"] == (0.43, 50, 90.0)  # joins behind what already rests there
    wide = farm_quotes([(0.30, 10.0)], [(0.50, 10.0)], 0.0, FARM, 0.01, 0.045, 50)  # empty middle: we become the best quote
    assert (wide["bid"][0], wide["ask"][0]) == (0.38, 0.42) and wide["bid"][2] == 0
    fine = farm_quotes([(0.300, 10.0)], [(0.301, 10.0)], 0.0, FARM, 0.001, 0.045, 50)
    assert (fine["bid"][0], fine["ask"][0]) == (0.274, 0.327)


def test_farm_quotes_respect_cost_position_and_price_limits():
    book = ([(0.40, 500.0)], [(0.41, 500.0)])
    assert farm_quotes(*book, 0.0, FARM, 0.01, 0.045, 200) == {}  # 200 shares cost $76 to bid and $114 to offer: over the limit
    assert set(farm_quotes(*book, 0.0, FARM, 0.01, 0.045, 150)) == {"bid"}  # 150 shares: $57 to bid, $85.50 to offer
    assert set(farm_quotes(*book, 200.0, FARM, 0.01, 0.045, 50)) == {"ask"}  # long and full: only the reducing side
    assert farm_quotes([(0.04, 9.0)], [(0.05, 9.0)], 0.0, FARM, 0.01, 0.045, 50) == {}  # midpoint outside the band
    assert farm_quotes(*book, 0.0, FARM, 0.01, 0.0, 50) == {}  # no reward programme


def rewarded(cid, event, rate, bids, asks, **kw):
    m = market(cid, event, **{"clobTokenIds": json.dumps([cid, cid + "n"]), "rewardsMaxSpread": 4.5, "rewardsMinSize": 50,
                              "clobRewards": [{"rewardsDailyRate": rate}], "endDate": "2099-01-01T00:00:00Z", **kw})
    return m, {"bids": bids, "asks": asks}


def test_farm_selection_ranks_by_reward_per_dollar_and_keeps_one_market_per_event():
    now = datetime(2026, 12, 1, tzinfo=timezone.utc)
    thin, crowded = ([(0.40, 20.0)], [(0.41, 20.0)]), ([(0.40, 90000.0)], [(0.41, 90000.0)])
    cases = [
        rewarded("a", "e1", 100, *crowded),  # big pool, but shared with a deep book
        rewarded("b", "e2", 20, *thin),  # small pool almost to ourselves
        rewarded("c", "e2", 10, *thin),  # same event as b
        rewarded("d", "e3", 500, *thin, endDate="2026-12-01T06:00:00Z"),  # resolves too soon
        rewarded("e", "e4", 0, *thin),  # no reward
        rewarded("f", "e5", 500, [(0.02, 20.0)], [(0.03, 20.0)]),  # tail price
    ]
    picked = select_farm([m for m, _ in cases], {m["conditionId"]: ob for m, ob in cases}, FARM, now)
    assert [m["conditionId"] for m in picked] == ["b", "a"]


class FarmExchange(Tape):
    def top_markets(self, n):
        return [rewarded("0x1", "e1", 864.0, [], [])[0]]

    def books(self, tokens):
        return {"0x1": {"bids": [(0.40, 150.0), (0.38, 30.0)], "asks": [(0.41, 150.0), (0.43, 30.0)], "ts": 0}}


def test_the_farm_strategy_quotes_back_from_the_market_and_earns_an_estimate(tmp_path):
    paper = Paper(FarmExchange(), FARM, tmp_path)
    paper.cycle()
    book = paper.books["0x1"]
    assert {s: (o.price, o.size, o.queue) for s, o in book.orders.items()} == {"bid": (0.38, 50, 30.0), "ask": (0.43, 50, 30.0)}
    placed = book.orders["bid"].ts
    paper.last_cycle = time.time() - 20
    snap = paper.cycle()
    assert snap["rewards"] > 0 and snap["pnl"] == 0 and book.orders["bid"].ts == placed  # nothing moved: the quote stays


def test_farm_reduce_only_quotes_just_the_side_that_closes_the_position():
    book = ([(0.38, 500.0)], [(0.43, 500.0)])
    assert farm_quotes(*book, 0.0, FARM, 0.01, 0.045, 50, reduce_only=True) == {}  # nothing to close
    assert farm_quotes(*book, 30.0, FARM, 0.01, 0.045, 50, reduce_only=True) == {"ask": (0.43, 30.0, 500.0)}  # no more than is held
    assert farm_quotes(*book, -80.0, FARM, 0.01, 0.045, 50, reduce_only=True) == {"bid": (0.38, 50, 500.0)}
    assert farm_quotes(*book, 3.0, FARM, 0.01, 0.045, 50, reduce_only=True) == {}  # under the exchange minimum of 5
    # 200 shares would cost too much to open, but closing a position needs no new cash
    assert farm_quotes(*book, 250.0, FARM, 0.01, 0.045, 200, reduce_only=True) == {"ask": (0.43, 200, 500.0)}


def test_the_farm_stops_adding_once_its_capital_is_in_positions(tmp_path):
    paper = Paper(FarmExchange(), replace(FARM, max_deployed_usd=10.0), tmp_path)
    paper.cycle()
    book = paper.books["0x1"]
    assert set(book.orders) == {"bid", "ask"}
    book.pos, book.cash = 50.0, -19.0  # the bid filled: $20 in the position, over the $10 limit
    paper.cycle()  # this cycle measures what is deployed
    paper.cycle()
    assert {s: (o.price, o.size) for s, o in book.orders.items()} == {"ask": (0.43, 50)}


def test_the_farm_keeps_offering_out_of_a_market_it_has_left(tmp_path):
    exchange = FarmExchange()
    paper = Paper(exchange, FARM, tmp_path)
    paper.cycle()
    book = paper.books["0x1"]
    book.pos, book.cash = -30.0, 17.1
    exchange.top_markets = lambda n: []  # the market drops out of the selection
    paper.last_select = 0.0
    earned = book.reward
    paper.last_cycle = time.time() - 20
    paper.cycle()
    assert not book.active and {s: (o.price, o.size) for s, o in book.orders.items()} == {"bid": (0.38, 30.0)}
    assert book.reward == earned  # no reward is credited for a market that is only being worked off


def test_a_market_closed_out_and_left_keeps_counting_in_the_result(tmp_path):
    exchange = FarmExchange()
    paper = Paper(exchange, FARM, tmp_path)
    paper.cycle()
    book = paper.books["0x1"]
    book.cash = -3.0  # bought and sold again at a loss: flat, three dollars down
    exchange.top_markets = lambda n: []  # the market drops out of the selection
    paper.last_select = 0.0
    snap = paper.cycle()
    assert not book.active and book.pos == 0 and snap["pnl"] == -3.0


def test_state_saved_before_these_fields_existed_still_loads(tmp_path):
    old = {"slug": "s", "question": "q", "condition_id": "0x1", "yes_token": "tok", "category": "economics",
           "min_size": 5.0, "pos": 3.0, "cash": -1.2, "last_mid": 0.4, "last_trade_ts": 0,
           "orders": {"bid": {"side": "bid", "price": 0.4, "size": 50.0, "queue": 10.0, "ts": 5}},
           "seen": [], "cooldown_until": 0, "active": True}
    (tmp_path / "state.json").write_text(json.dumps({"started": 1, "halted": False, "books": [old]}))
    book = Paper(Tape(), CFG, tmp_path).books["0x1"]
    assert book.pos == 3.0 and book.tick == 0.01 and book.volume24hr == 0.0
    assert book.orders["bid"].end == 0 and book.retired == []
    assert book.reward == 0 and book.reward_rate == 0
