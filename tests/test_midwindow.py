"""The mid-window kind: its arithmetic, when it bets, how a bet is booked, and that the trial scoring can read it."""

import dataclasses
import json
import math
from pathlib import Path

import pytest

from pmarb.midwindow import HISTORY, MODEL, Book, MidConfig, MidWindow, Model, Tape, decide, inputs
from pmarb.promotion import Trial, opened_in_window
from pmarb.registry import FIXED, KINDS, Record, fingerprint

START = 1_800_000_000 // 300 * 300  # a market's start
RECORD = Path(__file__).resolve().parents[1] / "research" / "mid_window" / "mid1.json"


class Clock:
    """Time that moves only when something sleeps or a fake book read takes its time."""

    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 0.001)


class OneLeaf:
    """A model that always says the same chance."""

    def __init__(self, chance):
        self.value = chance

    def chance(self, check, x):
        return self.value


def flat_tape(clock, upto, price=100_000.0):
    tape = Tape("btcusdt", clock, clock.sleep)
    for second in range(upto - HISTORY - 10, upto + 1):
        tape.put(second, price, 1.0, 0.5)
    return tape


def make(tmp_path, chance=0.70, asks=((0.60, 500.0), (0.42, 500.0)), now=START + 61.05, rtt=0.14, **cfg):
    """A runner just after the 60-second checkpoint's second has closed and arrived, with a book that costs `rtt` to read.

    `asks` is (Up ask and size, Down ask and size), or a function of the time since the first read giving that.
    """
    clock = Clock(now)
    tape = flat_tape(clock, START + 60)
    first = []

    def books(session, book):
        first.append(clock.now) if not first else None
        up, down = asks(clock.now - first[0]) if callable(asks) else asks
        clock.now += rtt
        return {"up": (*up, None if up[0] is None else round(up[0] - 0.01, 2)), "down": (*down, None if down[0] is None else round(down[0] - 0.01, 2))}

    resolved = {}
    runner = MidWindow(None, MidConfig(**cfg), tmp_path, version="v1", clock=clock, sleep=clock.sleep, tape=tape, books=books,
                       market=lambda session, slug, fresh=False: resolved.get(slug), model=OneLeaf(chance), thread=False)
    book = Book("btc-updown-5m-%d" % START, "Up or down?", "c", "yes", "no", START, START + 300, fee_rate=0.05)
    runner.books[book.slug] = book
    return runner, book, clock, resolved


def rows(tmp_path, name="fills.jsonl"):
    path = tmp_path / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_the_shipped_models_read_and_give_a_chance():
    model = Model(MODEL)
    assert sorted(model.trees) == [60, 120, 180, 240] and len(model.names) == 16
    close = [100_000.0 + (i % 7) for i in range(HISTORY)]
    for check in model.trees:
        x = inputs(close, [1.0] * HISTORY, [0.5] * HISTORY, START, check)
        assert len(x) == 16 and all(math.isfinite(v) for v in x) and 0 < model.chance(check, x) < 1


def test_a_tree_is_walked_to_its_leaf(tmp_path):
    path = tmp_path / "model.json"
    # one tree: input 1 at or below 0.5 goes to a leaf of -1, above it to a leaf of +2
    path.write_text(json.dumps({"names": ["a", "b"], "checks": {"60": [[[1, -1, -1], [0.5, -1.0, 2.0], [1, 0, 0], [2, 0, 0]]] * 2}}))
    model = Model(path)
    assert math.isclose(model.chance(60, [9.0, 0.5]), 1 / (1 + math.exp(2))) and math.isclose(model.chance(60, [9.0, 0.6]), 1 / (1 + math.exp(-4)))


def test_inputs_follow_the_price_and_the_flow():
    close = [100.0] * HISTORY
    for i in range(HISTORY - 61, HISTORY):  # the price has stood 1% higher since the market's start
        close[i] = 101.0
    x = dict(zip(Model(MODEL).names, inputs(close, [2.0] * HISTORY, [2.0] * HISTORY, START, 60)))
    assert math.isclose(x["lead"], math.log(1.01)) and x["r5"] == 0 and math.isclose(x["r300"], math.log(1.01))
    assert x["s60"] == 0 and math.isclose(x["s900"], math.sqrt(math.log(1.01) ** 2 / 900)) and x["z"] > 0  # the jump was 61 seconds ago
    assert math.isclose(x["f15"], 1.0) and math.isclose(x["vol_ratio"], 1.0)  # every share was a taker buy; volume is even


def test_a_side_is_bet_only_when_the_chance_beats_ask_and_fee_by_the_margin():
    cfg = MidConfig()
    assert decide(0.70, 0.60, 0.42, 0.05, cfg) == "up"  # 0.70 - 0.60 - 0.012 = 0.088
    assert decide(0.64, 0.60, 0.42, 0.05, cfg) is None  # 0.028 after the fee: short of 3 cents
    assert decide(0.30, 0.72, 0.30, 0.05, cfg) == "down"  # 0.70 - 0.30 - 0.0105
    assert decide(0.70, None, 0.42, 0.05, cfg) is None and decide(0.999, 0.995, None, 0.0, cfg) is None  # no ask; ask outside the band
    assert decide(0.5, 0.40, 0.42, 0.0, cfg) == "up"  # both clear: the better one


def test_a_bet_is_filled_at_the_ask_half_a_second_after_the_chance_is_ready(tmp_path):
    drift = lambda t: ((0.60, 500.0), (0.42, 500.0)) if t < 0.3 else ((0.61, 500.0), (0.41, 500.0))  # noqa: E731
    runner, book, clock, _ = make(tmp_path, asks=drift)
    result = runner.checkpoint(book, 60)
    fill, = rows(tmp_path)
    assert result["side"] == "up" and result["price"] == 0.61  # decided at 0.60, paid what was there at half a second
    assert fill["side"] == "bid" and fill["price"] == 0.61 and fill["shares"] == round(5 / 0.61, 2) and fill["via"] == "take"
    assert math.isclose(fill["fee"], 0.05 * 0.61 * 0.39 * fill["shares"], abs_tol=1e-4) and fill["fair"] == 0.7
    assert fill["check"] == 60 and fill["bet"] == "up" and 0 <= fill["ready"] <= 0.5
    sent = [a[0] for a in fill["asks"]]
    assert sent[0] < 0.01 and fill["asks"][0][2] == 0.60 and sent[-1] > 2  # the first read is at once; reads go on for the record
    assert next(a for a in fill["asks"] if a[0] >= 0.5)[2] == 0.61
    assert math.isclose(book.pos, fill["shares"]) and math.isclose(book.cost, fill["shares"] * 0.61 + fill["fee"], abs_tol=1e-3)
    assert runner.counts == {"checks": 1, "late": 0, "blind": 0, "signals": 1, "bets": 1} and book.checked == [60]


def test_a_down_bet_is_a_short_up_position(tmp_path):
    runner, book, _, _ = make(tmp_path, chance=0.30, asks=((0.72, 500.0), (0.30, 500.0)))
    runner.checkpoint(book, 60)
    fill, = rows(tmp_path)
    shares = round(5 / 0.30, 2)
    assert fill["side"] == "ask" and fill["price"] == 0.70 and fill["shares"] == shares and fill["bet"] == "down"
    assert math.isclose(book.pos, -shares) and math.isclose(book.cash, shares * 0.70 - fill["fee"], abs_tol=1e-3)
    assert math.isclose(book.cost, shares * 0.30 + fill["fee"], abs_tol=1e-3)


def test_no_bet_without_an_edge_and_the_book_is_left_alone_after_one_read(tmp_path):
    runner, book, clock, _ = make(tmp_path, chance=0.61)
    before = clock.now
    assert runner.checkpoint(book, 60)["side"] is None and rows(tmp_path) == []
    assert clock.now - before < 0.6 and runner.counts["signals"] == 0


def test_the_book_is_read_once_ahead_of_time_to_open_the_connection(tmp_path):
    runner, book, clock, _ = make(tmp_path, chance=0.61, now=START + 59.5)  # where the thread hands over to the checkpoint
    working, sent = runner.read_books, []
    runner.read_books = lambda session, b: sent.append(round(clock.now - START, 2)) or working(session, b)
    runner.tape.last = START + 59
    clock.sleep = lambda seconds, tick=clock.sleep: (tick(seconds), runner.tape.put(START + 60, 100_000.0, 1.0, 0.5) if clock.now >= START + 61.02 else None)
    runner.sleep = clock.sleep
    assert runner.checkpoint(book, 60)["side"] is None
    assert sent[0] == 60.4 and 61.02 <= sent[1] < 61.05 and len(sent) == 2  # ahead of time, then at once when the second arrives


def test_a_late_second_or_a_broken_tape_skips_the_checkpoint(tmp_path):
    runner, book, clock, _ = make(tmp_path / "late", now=START + 61.6)  # the second closed 0.6 seconds ago
    assert runner.checkpoint(book, 60)["skip"] == "late" and runner.counts["late"] == 1
    runner, book, clock, _ = make(tmp_path / "never")
    runner.tape.last = START + 59  # the stream never delivers the checkpoint's second
    assert runner.checkpoint(book, 60)["skip"] == "late" and clock.now > START + 61.5
    runner, book, clock, _ = make(tmp_path / "blind")
    del runner.tape.bars[START + 55]  # a hole in the newest seconds: the inputs cannot be trusted
    assert runner.checkpoint(book, 60)["skip"] == "blind" and runner.counts["blind"] == 1 and rows(tmp_path / "blind") == []
    runner, book, clock, _ = make(tmp_path / "old")
    del runner.tape.bars[START - 2000]  # one old second missing: carried from the one before
    assert runner.checkpoint(book, 60)["side"] == "up"


def test_limits_hold_back_a_bet(tmp_path):
    for name, change in (("thin", dict(asks=((0.60, 4.0), (0.42, 500.0)))), ("gone", dict(asks=lambda t: ((0.60 if t < 0.3 else None, 500.0), (0.42, 500.0)))),
                         ("full", dict(max_open_usd=4.0))):
        runner, book, _, _ = make(tmp_path / name, **change)
        runner.checkpoint(book, 60)
        assert rows(tmp_path / name) == [] and book.pos == 0, name
    runner, book, _, _ = make(tmp_path / "halted")
    runner.halted = True
    assert runner.checkpoint(book, 60)["side"] is None
    runner, book, clock, _ = make(tmp_path / "slow")  # the book cannot be read until 0.6 seconds after the chance
    working, failed = runner.read_books, []

    def flaky(session, b):
        if len(failed) < 6:
            failed.append(1)
            clock.now += 0.1
            return None
        return working(session, b)

    runner.read_books = flaky
    assert runner.checkpoint(book, 60)["side"] is None and rows(tmp_path / "slow") == [] and len(failed) == 6


def test_a_market_is_settled_at_its_outcome_and_the_trial_scoring_reads_the_log(tmp_path):
    runner, book, clock, resolved = make(tmp_path)
    opened = runner.cycle()
    assert opened["equity"] == 1000 and opened["version"] == "v1" and opened["halted"] is False
    runner.checkpoint(book, 60)
    shares, fee = rows(tmp_path)[0]["shares"], rows(tmp_path)[0]["fee"]
    clock.now = START + 330
    runner.settle()
    assert book.active and len(rows(tmp_path)) == 1  # Gamma has no outcome yet
    resolved[book.slug] = {"closed": True, "outcomePrices": '["1", "0"]'}
    clock.now += 31
    runner.settle()
    settled = rows(tmp_path)[-1]
    assert settled["via"] == "settle" and settled["side"] == "ask" and settled["price"] == 1.0 and settled["fee"] == 0
    assert book.pos == 0 and book.cost == 0 and not book.active
    won = shares * (1 - 0.60) - fee
    snap = runner.cycle()
    assert math.isclose(snap["pnl"], won, abs_tol=0.006) and snap["bets"] == 1 and snap["deployed"] == 0
    trial = Trial("midwin", "mid1", "v1", 0, opened["ts"], 300, 1000.0, 290, scoring="opened_in_window")
    status = {"latest": snap, "books": [dataclasses.asdict(b) for b in runner.books.values()]}
    assert math.isclose(opened_in_window(trial, rows(tmp_path), status, snap["ts"])["pnl"], won, abs_tol=0.006)
    clock.now = START + 3900
    runner.settle()
    assert runner.books == {} and math.isclose(runner.banked, won, abs_tol=1e-3)
    assert math.isclose(runner.cycle()["pnl"], won, abs_tol=0.006)
    again = MidWindow(None, MidConfig(), tmp_path, version="v1", clock=clock, sleep=clock.sleep, model=OneLeaf(0.5), thread=False)
    assert math.isclose(again.banked, won, abs_tol=1e-3) and again.counts["bets"] == 1


def test_a_loss_past_the_budget_halts_new_bets(tmp_path):
    runner, book, clock, resolved = make(tmp_path, stake_usd=400.0, max_open_usd=1000.0, stop_loss=200.0)
    runner.checkpoint(book, 60)
    resolved[book.slug] = {"closed": True, "outcomePrices": '["0", "1"]'}
    clock.now = START + 330
    runner.settle()
    assert runner.cycle()["halted"] is True and runner.halted


def test_the_thread_stops_when_the_service_no_longer_polls(tmp_path):
    runner, book, clock, _ = make(tmp_path)
    assert runner.alive()
    clock.now += 200
    assert not runner.alive()
    runner.run()  # returns at once instead of trading for a dropped record
    runner.cycle()
    assert runner.alive()


def test_the_tape_fetches_what_is_missing_and_forgets_what_is_old():
    clock = Clock(START)
    tape, pulled = flat_tape(clock, START), []
    tape.pull = lambda end, limit=1000: pulled.append(end)
    tape.repair(START)
    assert pulled == []
    del tape.bars[START - 1500]
    tape.put(START - HISTORY - 700, 1.0, 0.0, 0.0)
    tape.repair(START)
    assert pulled == [START - 1000] and START - HISTORY - 700 not in tape.bars
    assert tape.window(START - 1) is not None and len(tape.window(START)[0]) == HISTORY


def test_the_kind_is_paper_only_and_its_version_covers_the_models(tmp_path):
    assert KINDS["midwin"].live == () and {"midwindow.py", "midwindow_model.json"} <= set(KINDS["midwin"].modules)
    for name in KINDS["midwin"].modules:
        (tmp_path / name).write_bytes((MODEL.parent / name).read_bytes())
    same = fingerprint.__wrapped__(KINDS["midwin"].modules, tmp_path)
    assert same == fingerprint(KINDS["midwin"].modules)
    (tmp_path / "midwindow_model.json").write_text("{}")
    assert fingerprint.__wrapped__(KINDS["midwin"].modules, tmp_path) != same
    assert not set(KINDS["midwin"].modules) & {"taker.py", "risk.py", "paper.py", "strategy.py", "fair.py"}


def test_the_proposed_record_is_valid_and_writes_every_parameter_out():
    raw = json.loads(RECORD.read_text())
    record = Record(raw["id"], raw["kind"], raw["stage"], raw["params"])
    assert (record.id, record.kind, record.stage) == ("mid1", "midwin", "paper") and record.version and record.live_version is None
    assert set(raw["params"]) == {f.name for f in dataclasses.fields(MidConfig)} - set(FIXED)
    cfg = record.config
    assert cfg == MidConfig() and cfg.stake_usd / 0.99 >= cfg.min_shares  # a stake always buys the smallest order
    with pytest.raises(ValueError, match="no live runner"):
        Record("mid1", "midwin", "live", raw["params"])
