"""The close-favourite kind: which markets and trades count, when it bets, how a bet is booked, and that trial scoring reads it."""

import dataclasses
import json
import math
from pathlib import Path

import pytest

from pmarb.closefav import SERIES, Book, CloseConfig, CloseFav, closes_at, first_trigger, in_band
from pmarb.promotion import Trial, opened_in_window
from pmarb.registry import FIXED, KINDS, Record

CLOSE = 1796936400  # 2026-12-10 16:00 in New York
RECORD = Path(__file__).resolve().parents[1] / "research" / "index_close" / "close1.json"
MARKET = {"slug": "aapl-up-or-down-on-december-10-2026", "question": "Apple up or down?", "conditionId": "c1",
          "clobTokenIds": '["y1", "n1"]', "feesEnabled": True, "feeSchedule": {"rate": 0.05}}


class FakeApi:
    """Books by token: (bid, ask, shares at the ask)."""

    def __init__(self):
        self.quotes = {"y1": (0.74, 0.76, 500.0), "n1": (0.24, 0.26, 500.0)}
        self.reads = 0

    def books(self, tokens):
        self.reads += 1
        out = {}
        for token in tokens:
            bid, ask, size = self.quotes[token]
            out[token] = {"bids": [(bid, 100.0)] if bid is not None else [], "asks": [(ask, size)] if ask is not None else [], "ts": 0}
        return out


def trade(ts, side=0, price=0.74, direction="BUY", condition="c1", size=20.0):
    return {"timestamp": ts, "outcome_index": side, "price": price, "side": direction, "condition_id": condition, "size": size}


def make(tmp_path, now=CLOSE - 590, trades=(), **cfg):
    """A runner ten seconds into the window with the market already listed. `box` holds what the fakes serve."""
    box = {"now": now, "markets": [MARKET], "trades": list(trades), "resolved": {}, "listings": 0}

    def markets(api, cfg, end):
        box["listings"] += 1
        return box["markets"]

    api = FakeApi()
    runner = CloseFav(api, CloseConfig(**cfg), tmp_path, version="v1", clock=lambda: box["now"], markets=markets,
                      trades=lambda api, conditions: [t for t in box["trades"] if t["condition_id"] in conditions],
                      resolve=lambda api, slug: box["resolved"].get(slug))
    book = Book(MARKET["slug"], MARKET["question"], "c1", "y1", "n1", CLOSE, fee_rate=0.05)
    runner.books[book.slug] = book
    return runner, book, box, api


def rows(tmp_path, name="fills.jsonl"):
    path = tmp_path / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_a_market_counts_only_when_it_ends_at_the_close_of_a_full_session():
    cfg = CloseConfig()
    assert closes_at(CLOSE, cfg) and not closes_at(CLOSE - 3 * 3600, cfg)
    assert not closes_at(CLOSE + 14 * 86400, cfg)  # 2026-12-24, a half-day in the record's parameters
    assert in_band(0.51, cfg.band) and in_band(0.90, cfg.band) and not in_band(0.50, cfg.band) and not in_band(0.901, cfg.band) and not in_band(None, cfg.band)


def test_the_next_close_is_todays_until_it_has_passed(tmp_path):
    runner, _, _, _ = make(tmp_path)
    assert runner.next_close(CLOSE - 3600) == CLOSE and runner.next_close(CLOSE - 1) == CLOSE
    assert runner.next_close(CLOSE) == CLOSE + 86400


def test_the_trigger_is_the_first_taker_buy_in_the_window_and_in_the_band(tmp_path):
    _, book, _, _ = make(tmp_path)
    cfg = CloseConfig()
    noise = [trade(CLOSE - 601), trade(CLOSE - 500, direction="SELL"), trade(CLOSE - 480, price=0.50), trade(CLOSE - 470, price=0.91),
             trade(CLOSE - 460, condition="other"), trade(CLOSE)]
    assert first_trigger(noise, book, cfg) is None
    found = first_trigger(noise + [trade(CLOSE - 300, side=0, price=0.80), trade(CLOSE - 400, side=1, price=0.62, size=7.0)], book, cfg)
    assert found == {"ts": CLOSE - 400, "side": 1, "price": 0.62, "shares": 7.0}


def test_markets_are_listed_in_the_half_hour_before_the_window_and_not_on_a_half_day(tmp_path):
    runner, _, box, _ = make(tmp_path / "day", now=CLOSE - 2500)
    runner.books.clear()
    runner.cycle()
    assert box["listings"] == 0 and runner.books == {}  # too early
    box["now"] = CLOSE - 2000
    runner.cycle()
    book, = runner.books.values()
    assert (book.slug, book.condition_id, book.yes_token, book.no_token, book.end, book.fee_rate) == (MARKET["slug"], "c1", "y1", "n1", CLOSE, 0.05)
    box["now"] += 100
    runner.cycle()
    assert box["listings"] == 1  # not again for five minutes
    box["now"] += 250
    runner.cycle()
    assert box["listings"] == 2 and len(runner.books) == 1
    runner, _, box, _ = make(tmp_path / "half", now=CLOSE + 14 * 86400 - 2000)
    runner.books.clear()
    runner.cycle()
    assert box["listings"] == 0


def test_a_bet_follows_the_trigger_at_the_ask(tmp_path):
    runner, book, box, api = make(tmp_path)
    assert runner.cycle()["priced"] == 0 and rows(tmp_path) == [] and api.reads == 0  # no trigger: the book is not read
    box["trades"] = [trade(CLOSE - 585, price=0.74)]
    box["now"] = CLOSE - 570
    snap = runner.cycle()
    fill, = rows(tmp_path)
    shares = round(25 / 0.76, 2)
    assert fill["side"] == "bid" and fill["price"] == 0.76 and fill["shares"] == shares and fill["via"] == "take" and fill["bet"] == 0
    assert math.isclose(fill["fee"], 0.05 * 0.76 * 0.24 * shares, abs_tol=1e-4)
    assert (fill["trigger_ts"], fill["trigger_price"], fill["seen_s"], fill["wait_s"], fill["tries"], fill["left_s"]) == (CLOSE - 585, 0.74, 15, 15, 1, 570)
    assert math.isclose(book.pos, shares) and math.isclose(book.cost, shares * 0.76 + fill["fee"], abs_tol=1e-3) and book.done
    assert snap["priced"] == 1 and snap["bets"] == 1 and math.isclose(snap["deployed"], book.cost, abs_tol=0.006) and snap["version"] == "v1"
    box["now"] += 20
    runner.cycle()
    assert len(rows(tmp_path)) == 1  # one bet a market


def test_a_bet_on_the_second_outcome_is_a_short_position(tmp_path):
    runner, book, box, api = make(tmp_path, trades=[trade(CLOSE - 595, side=1, price=0.70)])
    api.quotes = {"y1": (0.28, 0.30, 500.0), "n1": (0.70, 0.72, 500.0)}
    runner.cycle()
    fill, = rows(tmp_path)
    shares = round(25 / 0.72, 2)
    assert fill["side"] == "ask" and math.isclose(fill["price"], 0.28) and fill["shares"] == shares and fill["bet"] == 1 and fill["ask"] == 0.72
    assert math.isclose(book.pos, -shares) and math.isclose(book.cash, shares * 0.28 - fill["fee"], abs_tol=1e-3)
    assert math.isclose(book.cost, shares * 0.72 + fill["fee"], abs_tol=1e-3)


def test_the_bet_waits_for_the_ask_to_be_in_the_band_and_a_trigger_without_one_is_logged(tmp_path):
    runner, book, box, api = make(tmp_path / "back", trades=[trade(CLOSE - 595)])
    api.quotes["y1"] = (0.90, 0.93, 500.0)
    runner.cycle()
    assert rows(tmp_path / "back") == [] and book.tries == 1 and book.last_ask == 0.93 and not book.done
    api.quotes["y1"] = (0.86, 0.88, 500.0)
    box["now"] += 20
    runner.cycle()
    fill, = rows(tmp_path / "back")
    assert fill["price"] == 0.88 and fill["tries"] == 2 and fill["seen_s"] == 5 and fill["wait_s"] == 25

    runner, book, box, api = make(tmp_path / "gone", trades=[trade(CLOSE - 595)])
    api.quotes["y1"] = (0.94, 0.96, 500.0)
    runner.cycle()
    box["now"] = CLOSE + 5
    snap = runner.cycle()
    miss, = rows(tmp_path / "gone", "misses.jsonl")
    assert rows(tmp_path / "gone") == [] and snap["gone"] == 1 and snap["bets"] == 0 and runner.books == {}
    assert (miss["slug"], miss["price"], miss["tries"], miss["last_ask"]) == (book.slug, 0.74, 1, 0.96)


def test_limits_hold_back_a_bet(tmp_path):
    for name, cfg, quote in (("thin", {}, (0.74, 0.76, 4.0)), ("full", {"max_open_usd": 20.0}, (0.74, 0.76, 500.0)), ("empty", {}, (0.74, None, 0.0))):
        runner, book, box, api = make(tmp_path / name, trades=[trade(CLOSE - 595)], **cfg)
        api.quotes["y1"] = quote
        runner.cycle()
        assert rows(tmp_path / name) == [] and book.pos == 0 and not book.done, name
    runner, book, box, api = make(tmp_path / "halted", trades=[trade(CLOSE - 595)])
    runner.halted = True
    assert runner.cycle()["halted"] is True and rows(tmp_path / "halted") == []
    runner, book, box, api = make(tmp_path / "small", trades=[trade(CLOSE - 595)])
    api.quotes["y1"] = (0.74, 0.76, 12.0)  # fewer shares showing than the stake buys: take what is there
    runner.cycle()
    assert rows(tmp_path / "small")[0]["shares"] == 12.0


def test_a_market_is_settled_at_its_outcome_and_the_trial_scoring_reads_the_log(tmp_path):
    runner, book, box, api = make(tmp_path, now=CLOSE - 600)
    opened = runner.cycle()
    assert opened["equity"] == 1000 and opened["version"] == "v1" and opened["halted"] is False
    box["trades"], box["now"] = [trade(CLOSE - 595)], CLOSE - 580
    runner.cycle()
    shares, fee = rows(tmp_path)[0]["shares"], rows(tmp_path)[0]["fee"]
    box["now"] = CLOSE + 10
    api.quotes["y1"] = (0.98, 0.99, 50.0)
    marked = runner.cycle()  # not resolved yet: marked at the book
    assert book.active and len(rows(tmp_path)) == 1 and math.isclose(marked["pnl"], shares * (0.985 - 0.76) - fee, abs_tol=0.006)
    box["resolved"][book.slug] = 1.0
    box["now"] += 100
    runner.cycle()
    assert len(rows(tmp_path)) == 1  # asked again only after five minutes
    box["now"] += 250
    snap = runner.cycle()
    settled = rows(tmp_path)[-1]
    assert settled["via"] == "settle" and settled["side"] == "ask" and settled["price"] == 1.0 and settled["fee"] == 0
    assert book.pos == 0 and book.cost == 0 and not book.active
    won = shares * (1 - 0.76) - fee
    assert math.isclose(snap["pnl"], won, abs_tol=0.006) and snap["bets"] == 1 and snap["deployed"] == 0
    trial = Trial("closefav", "close1", "v1", 0, opened["ts"], 900, 1000.0, 300, scoring="opened_in_window")
    status = {"latest": snap, "books": [dataclasses.asdict(b) for b in runner.books.values()]}
    assert math.isclose(opened_in_window(trial, rows(tmp_path), status, snap["ts"])["pnl"], won, abs_tol=0.006)
    box["now"] = CLOSE + 86400 + 1
    runner.cycle()
    assert runner.books == {} and math.isclose(runner.banked, won, abs_tol=1e-3)
    again = CloseFav(api, CloseConfig(), tmp_path, version="v1", clock=lambda: box["now"])
    assert math.isclose(again.banked, won, abs_tol=1e-3) and again.counts == {"signals": 1, "bets": 1, "gone": 0}


def test_a_losing_bet_past_the_budget_halts_new_bets(tmp_path):
    runner, book, box, api = make(tmp_path, trades=[trade(CLOSE - 595)], stake_usd=400.0, max_open_usd=1000.0, stop_loss=200.0)
    runner.cycle()
    box["resolved"][book.slug] = 0.0
    box["now"] = CLOSE + 10
    assert runner.cycle()["halted"] is True and runner.halted


def test_a_failed_read_does_not_leave_a_hole_in_the_equity_log(tmp_path, capsys):
    runner, book, box, api = make(tmp_path, trades=[trade(CLOSE - 595)])

    def broken(api, conditions):
        raise RuntimeError("giving up on the trade feed")

    runner.recent_trades = broken
    snap = runner.cycle()
    assert snap["equity"] == 1000 and len(rows(tmp_path, "equity.jsonl")) == 1 and "window failed" in capsys.readouterr().out


def test_the_kind_is_paper_only_and_shares_no_module_with_another_kinds_decisions():
    kind = KINDS["closefav"]
    assert kind.live == () and set(kind.modules) == {"api.py", "closefav.py", "fills.py"}
    assert len(SERIES) == 31 == len(set(SERIES))


def test_the_proposed_record_is_valid_and_writes_every_parameter_out():
    raw = json.loads(RECORD.read_text())
    record = Record(raw["id"], raw["kind"], raw["stage"], raw["params"])
    assert (record.id, record.kind, record.stage) == ("close1", "closefav", "paper") and record.version and record.live_version is None
    assert set(raw["params"]) == {f.name for f in dataclasses.fields(CloseConfig)} - set(FIXED)
    cfg = record.config
    assert cfg == CloseConfig() and cfg.stake_usd / cfg.band[1] >= cfg.min_shares  # a stake always buys the smallest order
    with pytest.raises(ValueError, match="no live runner"):
        Record("close1", "closefav", "live", raw["params"])
