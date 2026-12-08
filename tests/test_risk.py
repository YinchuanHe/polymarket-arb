import dataclasses
import json
import math
import time

import pytest

from pmarb.registry import KINDS, Record
from pmarb.risk import RiskConfig, RiskTaker, risk_order, risk_room
from pmarb.taker import TakeOrder, Target
from test_taker import DAY, NOW, FakeBooks, FakeFeeds, fills

STOP = {"stop_frac": 0.5, "gap_frac": 0.1}  # a stop at half the entry price, with a tenth of the stake for the gap


def make(tmp_path, **cfg):
    api, feeds = FakeBooks(), FakeFeeds()
    return RiskTaker(api, RiskConfig(**cfg), tmp_path, feeds), api, feeds


def quote(api, bid, ask, size=500.0):
    api.book["ay"] = {"bids": [(bid, size)], "asks": [(ask, size)], "ts": 0}


def stops(tmp_path):
    path = tmp_path / "stops.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def target(pos=0.0, **kw):
    return Target(slug="a", question="A?", condition_id="a", yes_token="ay", asset="bitcoin", kind="above", strike=1.0,
                  start=0, end=NOW + DAY, pos=pos, **kw)


def decide(t, fair, bid, ask, cost=0.0, room=160.0, halted=False, cfg=None, sizes=(500.0, 500.0)):
    return risk_order(t, cfg or RiskConfig(**STOP), fair, NOW, bid, sizes[0], ask, sizes[1], halted, cost, room)


def test_an_entry_is_sized_by_what_it_can_lose(tmp_path):
    plain, cfg = RiskConfig(), RiskConfig(**STOP)
    assert plain.risk_per_dollar == 1 and math.isclose(plain.stake_usd, 10)  # no stop: the stake is the risk, 5% of $200
    assert math.isclose(cfg.risk_usd, 10) and math.isclose(cfg.stake_usd, 10 / 0.6) and math.isclose(cfg.budget_usd, 160)
    assert math.isclose(RiskConfig(stop_frac=0.3, gap_frac=0.1).stake_usd, 25)  # a tighter stop carries a larger stake
    assert RiskConfig(stop_frac=0.9, gap_frac=0.5).risk_per_dollar == 1  # a dollar cannot lose more than itself
    t, api, feeds = make(tmp_path, **STOP)  # fair value of "above 60,000" with spot at 62,000 is about 0.70; the ask is 0.52
    snap = t.cycle()
    book = t.books["a"]
    assert [(x["via"], x["side"], x["price"]) for x in fills(tmp_path)] == [("take", "bid", 0.52)]
    assert math.isclose(book.pos, cfg.stake_usd / 0.52, rel_tol=1e-6) and math.isclose(t.costs["a"], cfg.stake_usd, rel_tol=1e-6)
    assert math.isclose(snap["risk"], 10, abs_tol=0.01) and snap["deployed"] > 0
    t.cycle()
    assert len(fills(tmp_path)) == 1  # no adding to the same market straight away


def test_without_a_stop_a_position_is_held_as_the_options_rule_holds_it(tmp_path):
    t, api, feeds = make(tmp_path, reentry_s=0, max_entries=1)
    snap = t.cycle()
    assert math.isclose(t.costs["a"], 10, rel_tol=1e-6) and math.isclose(snap["risk"], 10, abs_tol=0.01)
    quote(api, 0.05, 0.07)
    feeds.price = 56000.0  # the market and the model both fall
    t.cycle()
    assert [x["via"] for x in fills(tmp_path)] == ["take"] and stops(tmp_path) == []
    held = target(pos=30.0)
    assert decide(held, 0.60, 0.01, 0.02, cost=15.0, halted=True, cfg=RiskConfig()) is None
    quote(api, 0.75, 0.77)
    feeds.price = 62000.0
    t.cycle()
    assert [x["via"] for x in fills(tmp_path)] == ["take", "exit"] and t.costs == {}  # out at fair value, as opt1


def test_it_sells_at_the_stop_and_then_leaves_the_market_alone(tmp_path):
    t, api, feeds = make(tmp_path, reentry_s=0, **STOP)
    t.cycle()
    shares = t.books["a"].pos
    quote(api, 0.26, 0.28)  # the bid is half the 0.52 paid
    feeds.price = 59000.0  # the model has fallen too, but still values it above the bid, so this is not an exit at fair value
    snap = t.cycle()
    book = t.books["a"]
    assert 0.28 < book.last_fair < 0.52
    assert [x["via"] for x in fills(tmp_path)] == ["take", "stop"] and book.pos == 0 and "a" not in t.costs
    fee = 0.01 * shares * (0.52 * 0.48 + 0.26 * 0.74)
    assert math.isclose(snap["pnl"], -shares * 0.26 - fee, abs_tol=0.01) and snap["risk"] == 0
    assert stops(tmp_path) == [{"ts": snap["ts"], "slug": "btc-above-60k", "entry": 0.52, "stop": 0.26, "got": 0.26,
                                "shares": round(shares, 2), "left": 0.0, "loss_share": 0.5, "fair": round(book.last_fair, 4)}]
    t.cycle()  # still cheap by the model, and reentry_s is 0, but a stopped market waits out its cooldown
    assert len(fills(tmp_path)) == 2
    book.last_entry -= t.cfg.stop_cooldown_s
    t.cycle()
    assert [x["via"] for x in fills(tmp_path)] == ["take", "stop", "take"]


def test_a_stop_fills_at_the_bid_it_finds_and_only_the_size_showing(tmp_path):
    t, api, feeds = make(tmp_path, **STOP)
    t.cycle()
    shares, cost = t.books["a"].pos, t.costs["a"]
    feeds.price = 59000.0
    quote(api, 0.20, 0.24, size=10.0)  # the book gapped through the stop at 0.26 and shows 10 shares
    t.cycle()
    assert math.isclose(t.books["a"].pos, shares - 10) and math.isclose(t.costs["a"], cost * (shares - 10) / shares)
    row = stops(tmp_path)[0]
    assert (row["stop"], row["got"], row["shares"]) == (0.26, 0.20, 10.0) and math.isclose(row["loss_share"], 1 - 0.20 / 0.52, abs_tol=1e-4)
    t.cycle()  # the rest goes at the next poll
    assert len(stops(tmp_path)) == 2 and math.isclose(t.books["a"].pos, shares - 20)


def test_a_pulled_bid_alone_does_not_trigger_the_stop():
    held = target(pos=30.0)  # 30 shares of YES bought at 0.50
    assert decide(held, 0.60, 0.20, 0.55, cost=15.0) is None  # nobody offers it below what was paid
    assert decide(held, 0.52, 0.26, 0.49, cost=15.0) is None  # offered lower, but the bid is above the stop at 0.25
    assert decide(held, 0.60, 0.25, 0.49, cost=15.0) == TakeOrder(-30.0, 0.25, "stop")
    assert decide(held, 0.60, 0.25, 0.49, cost=15.0, halted=True) == TakeOrder(-30.0, 0.25, "stop")  # a halt stops entries only
    assert decide(held, 0.20, 0.25, 0.49, cost=15.0) == TakeOrder(-30.0, 0.25, "exit")  # at or above fair value it is an exit


def test_a_no_position_is_stopped_on_the_price_of_no():
    short = target(pos=-50.0)  # 50 shares of NO bought at 0.40, which is YES sold at 0.60
    assert decide(short, 0.30, 0.70, 0.75, cost=20.0) is None  # NO is bid at 0.25, above its stop at 0.20
    assert decide(short, 0.30, 0.55, 0.80, cost=20.0) is None  # NO is bid at 0.20 but still offered at 0.45
    assert decide(short, 0.30, 0.78, 0.80, cost=20.0, sizes=(500.0, 20.0)) == TakeOrder(20.0, 0.80, "stop")  # buys YES back
    assert decide(short, 0.85, 0.78, 0.80, cost=20.0) == TakeOrder(50.0, 0.80, "exit")


def test_entries_need_room_in_the_risk_budget_and_stop_at_two_a_market():
    cfg = RiskConfig(**STOP)
    flat = target()
    assert decide(flat, 0.70, 0.50, 0.52) == TakeOrder(cfg.stake_usd / 0.52, 0.52, "take")
    assert decide(flat, 0.70, 0.50, 0.52, room=9.99) is None  # one entry risks $10
    assert decide(flat, 0.30, 0.50, 0.52) == TakeOrder(-cfg.stake_usd / 0.50, 0.50, "take")  # NO, when the bid is rich
    assert decide(flat, 0.70, 0.50, 0.52, halted=True) is None
    once = target(pos=cfg.stake_usd / 0.52)
    assert decide(once, 0.70, 0.50, 0.52, cost=cfg.stake_usd) is not None  # a second entry
    assert decide(target(pos=2 * cfg.stake_usd / 0.52), 0.70, 0.50, 0.52, cost=2 * cfg.stake_usd) is None  # not a third


def test_a_limit_on_hours_left_keeps_entries_to_markets_that_end_soon():
    week = RiskConfig(**{**STOP, "max_hours_left": 168.0})
    near, far = target(), dataclasses.replace(target(), end=NOW + 8 * DAY)
    assert decide(near, 0.70, 0.50, 0.52, cfg=week) is not None
    assert decide(dataclasses.replace(target(), end=NOW + 7 * DAY), 0.70, 0.50, 0.52, cfg=week) is not None  # seven days is inside
    assert decide(far, 0.70, 0.50, 0.52, cfg=week) is None and decide(far, 0.30, 0.50, 0.52, cfg=week) is None
    assert decide(far, 0.70, 0.50, 0.52) is not None  # 0 is no limit
    held = dataclasses.replace(far, pos=40.0)  # a position in a far market is still sold at fair value and at its stop
    assert decide(held, 0.45, 0.50, 0.52, cost=16.0, cfg=week) == TakeOrder(-40.0, 0.50, "exit")
    assert decide(held, 0.60, 0.18, 0.20, cost=16.0, cfg=week) == TakeOrder(-40.0, 0.18, "stop")  # entry 0.40, stop 0.20


def test_the_risk_budget_counts_open_risk_and_losses_already_taken():
    cfg = RiskConfig(**STOP)  # $1,000, loss budget $200, of which $160 for open risk and losses; a dollar staked risks 60 cents
    assert math.isclose(risk_room(cfg, 1000.0, []), 160)
    assert math.isclose(risk_room(cfg, 850.0, [150.0]), 70)  # $150 staked: $90 at risk, its floor of $60 counts as kept
    assert math.isclose(risk_room(cfg, 900.0, []), 60)  # $100 lost and nothing open
    assert math.isclose(risk_room(cfg, 1100.0, []), 160)  # profits do not enlarge the risk that may be open
    assert risk_room(cfg, 1000.0 - 266.67, [266.67]) < 0.01  # full: $266.67 deployed on a $160 budget
    plain = RiskConfig()  # without a stop every dollar deployed is at risk, as under the live runner's cash floor
    assert math.isclose(risk_room(plain, 900.0, [100.0]), 60) and math.isclose(risk_room(plain, 840.0, [160.0]), 0)


def test_the_book_takes_no_more_risk_than_its_budget(tmp_path):
    t, api, feeds = make(tmp_path, book_share=0.05, reentry_s=0)  # the budget is one entry's risk
    t.cycle()
    t.cycle()
    assert len(fills(tmp_path)) == 1 and math.isclose(t.cycle()["risk"], 10, abs_tol=0.01)


def test_costs_survive_a_restart_and_settlement_clears_them(tmp_path):
    t, api, feeds = make(tmp_path)
    t.cycle()
    again = RiskTaker(api, RiskConfig(), tmp_path, feeds)
    assert again.costs == t.costs and again.books["a"].pos == t.books["a"].pos
    api.book.clear()
    again.cycle()
    assert "a" in again.costs  # not resolved yet as far as Gamma says: keep it
    feeds.resolved["a"] = {"closed": True, "outcomePrices": '["0", "1"]'}
    snap = again.cycle()
    assert again.costs == {} and fills(tmp_path)[-1]["via"] == "settle" and snap["risk"] == 0


def test_the_kind_is_paper_only_and_leaves_the_options_kind_alone():
    cfg = RiskConfig()
    params = {f.name: getattr(cfg, f.name) for f in dataclasses.fields(cfg) if f.name not in ("run", "strategy")}
    record = Record("risk1", "optrisk", "paper", {**params, "price_band": list(cfg.price_band)})
    assert record.config == cfg and record.version and record.live_version is None
    with pytest.raises(ValueError, match="no live runner"):
        Record("risk1", "optrisk", "live", params)
    assert "risk.py" in KINDS["optrisk"].modules and "risk.py" not in KINDS["options"].modules + KINDS["options"].live
    assert time.time() > NOW  # the fakes price markets from the real clock


def test_the_proposed_records_are_valid_and_differ_only_in_the_stop():
    folder = __import__("pathlib").Path(__file__).resolve().parents[1] / "research" / "opt_stops"
    risk1, stop1 = (json.loads((folder / f"{name}.json").read_text()) for name in ("risk1", "stop1"))
    a, b = (Record(r["id"], r["kind"], r["stage"], r["params"]) for r in (risk1, stop1))
    assert (a.id, b.id, a.kind, b.kind, a.stage, b.stage) == ("risk1", "stop1", "optrisk", "optrisk", "paper", "paper")
    assert {k for k in a.params if a.params[k] != b.params[k]} == {"stop_frac", "gap_frac"}
    assert a.config.risk_per_dollar == 1 and math.isclose(b.config.risk_per_dollar, 0.46)  # trial 28's P20 and its gap
    assert math.isclose(a.config.stake_usd, 10) and math.isclose(b.config.stake_usd, 10 / 0.46)
    assert a.config.max_hours_left == b.config.max_hours_left == 168  # entries within seven days of the end, the owner's choice
