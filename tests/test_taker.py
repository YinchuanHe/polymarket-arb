import json
import math
import time

import pytest

from pmarb.fair import VolSurface, above_prob, parse_instrument, touch_prob
from pmarb.taker import Taker, TakerConfig, bearish, fair_value, parse_targets

NOW = 1_796_000_000  # 2026-11-30 00:53 UTC
DAY = 86400


def test_above_probability_behaves_like_a_digital_option():
    assert math.isclose(above_prob(100, 100, 0.5, 0.25), 0.4503, abs_tol=1e-3)  # at the money sits just under a half
    assert above_prob(100, 80, 0.5, 0.25) > 0.75 > 0.25 > above_prob(100, 125, 0.5, 0.25)
    assert above_prob(100, 90, 0.5, 0) == 1 and above_prob(100, 110, 0.5, 0) == 0  # at expiry it is just the comparison
    assert above_prob(100, 110, 0.8, 0.25) > above_prob(100, 110, 0.4, 0.25)  # more volatility helps a far strike


def test_touching_is_likelier_than_finishing_beyond_and_works_both_ways():
    up, down = touch_prob(100, 110, 0.5, 0.25), touch_prob(100, 90, 0.5, 0.25)
    assert above_prob(100, 110, 0.5, 0.25) < up < 0.71  # more than finishing beyond, less than twice the driftless chance
    assert 0 < down < 1 and down > up * 0.8  # a 10% drop is about as reachable as a 10% rise
    assert touch_prob(100, 100, 0.5, 0.25) == 1 and touch_prob(100, 150, 0.5, 0) == 0
    assert touch_prob(100, 110, 0.5, 1.0) > up > touch_prob(100, 130, 0.5, 0.25)


def chain(now, vols=((7, 0.50), (30, 0.60))):
    """Deribit-style rows: two expiries, flat 50% and 60% except a richer 40,000 strike."""
    rows = []
    for days, vol in vols:
        day = time.strftime("%d%b%y", time.gmtime(now + days * DAY)).upper().lstrip("0")
        for strike, bump in ((40000, 0.10), (60000, 0.0), (80000, 0.0)):
            for kind in ("C", "P"):
                rows.append({"instrument_name": f"BTC-{day}-{strike}-{kind}", "mark_iv": 100 * (vol + bump)})
    return rows


def test_instruments_and_the_volatility_surface():
    exp, strike = parse_instrument("BTC-11DEC26-60000-C")
    assert time.strftime("%Y-%m-%d %H:%M", time.gmtime(exp)) == "2026-12-11 08:00" and strike == 60000
    assert parse_instrument("BTC-PERPETUAL") is None and parse_instrument("BTC-11DEC26-60000-X") is None
    s = VolSurface(chain(NOW), NOW)
    first, last = s.slices[0][0], s.slices[-1][0]
    assert math.isclose(s.iv(60000, first), 0.50) and math.isclose(s.iv(60000, last), 0.60)
    assert math.isclose(s.iv(50000, first), 0.55)  # halfway between the 40,000 and 60,000 strikes
    assert s.iv(20000, first) == s.iv(40000, first) and s.iv(60000, NOW + 2 * DAY) == s.iv(60000, first)  # flat outside the grid
    assert 0.50 < s.iv(60000, (first + last) / 2) < 0.60  # in between, by total variance
    assert s.iv(60000, NOW - 1) is None and VolSurface([], NOW).iv(60000, NOW + DAY) is None


def gamma_market(cid, title, slug, start=NOW - DAY, end=NOW + 5 * DAY, **kw):
    return {"conditionId": cid, "groupItemTitle": title, "slug": slug, "question": slug, "clobTokenIds": json.dumps([cid + "y", cid + "n"]),
            "acceptingOrders": True, "closed": False, "feesEnabled": True, "feeSchedule": {"rate": 0.01},
            "startDate": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(start)), "endDate": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(end)), **kw}


EVENTS = [
    {"slug": "bitcoin-above-on-december-5-2026", "markets": [gamma_market("a", "60,000", "btc-above-60k"), gamma_market("b", "64,000", "btc-above-64k")]},
    {"slug": "what-price-will-bitcoin-hit-in-december-2026", "markets": [gamma_market("c", "↑ 70,000", "btc-up-70k"), gamma_market("d", "↓ 55,000", "btc-down-55k"),
                                                                         gamma_market("e", "↑ 90,000", "btc-up-90k", acceptingOrders=False)]},
    {"slug": "bitcoin-up-or-down-5m", "markets": [gamma_market("f", "62,000", "updown")]},
]


def test_target_markets_are_read_from_the_event_list():
    targets = {t.condition_id: t for t in parse_targets("bitcoin", EVENTS)}
    assert set(targets) == {"a", "b", "c", "d"}  # the closed-to-orders market and the unrelated event are left out
    assert (targets["a"].kind, targets["a"].strike) == ("above", 60000.0)
    assert (targets["c"].kind, targets["d"].kind, targets["d"].strike, targets["d"].fee_rate) == ("up", "down", 55000.0, 0.01)
    surface = VolSurface(chain(NOW), NOW)
    assert fair_value(targets["a"], 62000, surface, NOW) > 0.5 > fair_value(targets["b"], 62000, surface, NOW)
    assert fair_value(targets["a"], 62000, surface, targets["a"].end + 1) is None  # nothing to price once it is over


class FakeFeeds:
    def __init__(self):
        self.price, self.resolved = 62000.0, {}

    def spot(self, asset):
        return self.price if asset == "bitcoin" else 1700.0

    def chain(self, asset):
        return chain(time.time()) if asset == "bitcoin" else []

    def events(self, asset):
        now = time.time()
        if asset != "bitcoin":
            return []
        return [{"slug": "bitcoin-above-on-december-5-2026", "markets": [gamma_market("a", "60,000", "btc-above-60k", start=now - DAY, end=now + 5 * DAY)]}]

    def market(self, cid):
        return self.resolved.get(cid)


class FakeBooks:
    def __init__(self):
        self.book = {"ay": {"bids": [(0.50, 500.0)], "asks": [(0.52, 500.0)], "ts": 0}}

    def books(self, tokens):
        return {t: self.book[t] for t in tokens if t in self.book}


def make(tmp_path, **cfg):
    api, feeds = FakeBooks(), FakeFeeds()
    return Taker(api, TakerConfig(**cfg), tmp_path, feeds), api, feeds


def fills(tmp_path):
    path = tmp_path / "fills.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_it_buys_yes_at_the_ask_when_the_model_says_it_is_cheap(tmp_path):
    t, api, feeds = make(tmp_path)  # fair value of "above 60,000" with spot at 62,000 is about 0.70; the ask is 0.52
    snap = t.cycle()
    book = t.books["a"]
    assert 0.65 < book.last_fair < 0.75
    f = fills(tmp_path)
    assert [(x["via"], x["side"], x["price"]) for x in f] == [("take", "bid", 0.52)]
    shares = 20 / 0.52
    assert math.isclose(book.pos, shares, rel_tol=1e-6)
    assert math.isclose(book.cash, -shares * 0.52 - 0.01 * 0.52 * 0.48 * shares, rel_tol=1e-6)  # price plus the taker fee
    assert snap["deployed"] > 0 and snap["pnl"] < 0  # it paid the spread and the fee
    t.cycle()
    assert len(fills(tmp_path)) == 1  # no adding to the same market straight away


def test_it_buys_no_when_the_bid_is_far_above_the_model(tmp_path):
    t, api, feeds = make(tmp_path)
    api.book["ay"] = {"bids": [(0.80, 500.0)], "asks": [(0.82, 500.0)], "ts": 0}
    t.cycle()
    book = t.books["a"]
    assert book.pos < 0 and math.isclose(-book.pos, 20 / 0.20, rel_tol=1e-6)  # $20 of NO at 0.20
    assert fills(tmp_path)[0]["side"] == "ask" and fills(tmp_path)[0]["price"] == 0.80


def test_it_stays_out_when_the_gap_is_small_and_respects_the_caps(tmp_path):
    t, api, feeds = make(tmp_path)
    api.book["ay"] = {"bids": [(0.69, 500.0)], "asks": [(0.71, 500.0)], "ts": 0}  # within a cent or two of fair value
    t.cycle()
    assert fills(tmp_path) == []
    api.book["ay"] = {"bids": [(0.50, 500.0)], "asks": [(0.52, 500.0)], "ts": 0}
    capped, _, _ = make(tmp_path / "capped", max_deployed_usd=10)
    capped.api.book["ay"] = api.book["ay"]
    capped.cycle()
    assert fills(tmp_path / "capped") == []  # one stake would exceed what may be deployed


def test_it_sells_when_the_market_comes_back_to_fair_value(tmp_path):
    t, api, feeds = make(tmp_path)
    t.cycle()
    shares = t.books["a"].pos
    api.book["ay"] = {"bids": [(0.75, 500.0)], "asks": [(0.77, 500.0)], "ts": 0}  # the bid is now above the model's 0.70
    snap = t.cycle()
    assert t.books["a"].pos == 0 and [x["via"] for x in fills(tmp_path)] == ["take", "exit"]
    assert math.isclose(snap["pnl"], shares * (0.75 - 0.52) - 0.01 * shares * (0.52 * 0.48 + 0.75 * 0.25), abs_tol=0.01)


def test_a_position_left_at_the_end_is_paid_at_the_real_result(tmp_path):
    t, api, feeds = make(tmp_path)
    t.cycle()
    shares = t.books["a"].pos
    api.book.clear()  # the market is gone from the book feed
    t.cycle()
    assert t.books["a"].pos == shares  # not resolved yet as far as Gamma says: keep it
    feeds.resolved["a"] = {"closed": True, "outcomePrices": '["0", "1"]'}  # it resolved NO
    snap = t.cycle()
    assert t.books["a"].pos == 0 and fills(tmp_path)[-1]["via"] == "settle" and fills(tmp_path)[-1]["price"] == 0.0
    assert math.isclose(snap["pnl"], -shares * 0.52 - 0.01 * 0.52 * 0.48 * shares, abs_tol=0.01)  # the stake and the fee are lost
    assert t.cycle()["pnl"] == snap["pnl"]  # and stay lost once the market is closed and flat


def test_the_stop_loss_halts_new_entries_and_state_survives_a_restart(tmp_path):
    t, api, feeds = make(tmp_path, stop_loss=1.0, reentry_s=0)
    t.cycle()
    api.book["ay"] = {"bids": [(0.30, 500.0)], "asks": [(0.32, 500.0)], "ts": 0}
    feeds.price = 56000.0  # the market and the model both fall: no exit, and the loss passes the stop
    snap = t.cycle()
    assert snap["halted"] is True
    before = len(fills(tmp_path))
    feeds.price = 62000.0  # cheap again by the model, but it is halted
    t.cycle()
    assert len(fills(tmp_path)) == before
    again = Taker(api, TakerConfig(), tmp_path, feeds)
    assert again.halted is True and again.books["a"].pos == t.books["a"].pos


def test_bets_that_all_win_the_same_way_are_capped(tmp_path):
    targets = {t.condition_id: t for t in parse_targets("bitcoin", EVENTS)}
    assert bearish(targets["d"], 1) and not bearish(targets["d"], -1)  # YES on a dip wins on a fall; NO on it does not
    assert not bearish(targets["a"], 1) and bearish(targets["a"], -1) and not bearish(targets["c"], 1)
    t, api, feeds = make(tmp_path, max_deployed_usd=60, max_one_way=0.5, reentry_s=0, max_pos_usd=1000)
    t.cycle()  # $20 on a rise
    t.cycle()  # a second $20 would take the bullish side past half of $60
    assert len(fills(tmp_path)) == 1
    api.book["ay"] = {"bids": [(0.90, 500.0)], "asks": [(0.92, 500.0)], "ts": 0}  # now rich: the model says sell, and holding YES it exits
    t.cycle()
    assert [x["via"] for x in fills(tmp_path)] == ["take", "exit"]


def test_a_no_position_is_bought_back_when_the_ask_falls_to_fair_value():
    from pmarb.taker import TakeOrder, Target, take_order

    t = Target(slug="a", question="A?", condition_id="a", yes_token="ay", asset="bitcoin", kind="above", strike=1.0,
               start=0, end=NOW + DAY, pos=-30.0)
    def decide(ask):  # halted, so only an exit can come back
        return take_order(t, TakerConfig(), 0.40, NOW, 0.36, 100.0, ask, 20.0, True, 0.0, {True: 0.0, False: 0.0})
    assert decide(0.39) == TakeOrder(20.0, 0.39, "exit")  # capped at the size showing
    assert decide(0.41) is None
