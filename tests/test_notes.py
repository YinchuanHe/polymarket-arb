"""The clarification-note kind: which notes count, what the reader is asked, when it bets, how a bet is booked and closed."""

import dataclasses
import json
import math
from concurrent.futures import Future
from pathlib import Path

import pytest

from pmarb.notes import PROMPT, Book, NoteConfig, Notes, item_text, note_key, parse_label, stamp
from pmarb.promotion import Trial, opened_in_window
from pmarb.registry import FIXED, KINDS, Record

STUDY = Path(__file__).resolve().parents[1] / "research" / "clarifications"
T0 = 1797810307  # 2026-12-20 23:45:07 UTC
POSTED = "2026-12-20T23:45:07.15542Z"
MARKET = {"id": 11, "slug": "will-x-happen", "question": "Will X happen?", "description": "Resolves Yes if X.", "conditionId": "c1",
          "clobTokenIds": '["y1", "n1"]', "volume": "5000", "feesEnabled": True, "feeSchedule": {"rate": 0.05}, "closed": False}
SMALL = {**MARKET, "id": 12, "slug": "will-x-happen-early", "conditionId": "c2", "clobTokenIds": '["y2", "n2"]', "volume": "40"}


def post(market=11, text="X on Tuesday will count.", event=7, at=POSTED):
    return {"id": f"{market}-{at}", "marketId": market, "eventId": event, "content": text, "txTimestamp": at, "queuedAt": at, "clearBook": True}


class FakeApi:
    """Books by token: bids and asks as (price, shares), best first."""

    def __init__(self):
        self.ladders = {"y1": ([(0.60, 300.0)], [(0.62, 80.0), (0.63, 500.0), (0.70, 500.0)]),
                        "n1": ([(0.36, 300.0)], [(0.38, 400.0)])}

    def books(self, tokens):
        return {t: {"bids": list(self.ladders[t][0]), "asks": list(self.ladders[t][1]), "ts": 0} for t in tokens}


def now_or_raise(fn, *args, **kw):
    done = Future()
    try:
        done.set_result(fn(*args, **kw))
    except Exception as e:
        done.set_exception(e)
    return done


def make(tmp_path, label="YES", pre=0.40, now=T0 + 5, feed=None, **cfg):
    """A runner five seconds after a note was posted to one market. `box` holds what the fakes serve and what the reader was asked."""
    box = {"now": now, "feed": [post()] if feed is None else feed, "markets": [MARKET, SMALL], "pre": pre, "label": label, "asked": [], "resolved": {}}

    def reader(cfg, item):
        box["asked"].append(item)
        return box["label"]

    api = FakeApi()
    runner = Notes(api, NoteConfig(**cfg), tmp_path, version="v1", clock=lambda: box["now"], feed=lambda api, cfg: box["feed"],
                   markets=lambda api, ids: [m for m in box["markets"] if m["id"] in ids], price=lambda api, condition, t0: box["pre"],
                   reader=reader, resolve=lambda api, slug: box["resolved"].get(slug), submit=now_or_raise)
    return runner, box, api


def rows(tmp_path, name="fills.jsonl"):
    path = tmp_path / name
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def run_to(runner, box, seconds_after_post):
    box["now"] = T0 + seconds_after_post
    return runner.cycle()


def test_the_feeds_time_stamps_are_read_to_the_second():
    assert stamp(POSTED) == T0 == stamp("2026-12-20 23:45:07+00") == stamp("2026-12-20T23:45:07.123456789Z")


def test_the_reader_gets_the_prompt_and_the_item_of_the_trial():
    assert PROMPT + "\n" == (STUDY / "trial43_reader_prompt.txt").read_text()
    item = item_text("note " * 2000, "Q?", None, 0.4)
    assert item.startswith("ITEM 1\nNOTE: note") and len(item.split("\nQUESTION: ")[0]) == len("ITEM 1\nNOTE: ") + 3000
    assert item.endswith("QUESTION: Q?\nRULES: \nLAST PRICE OF YES: 0.40")
    assert [parse_label(t) for t in ("1 YES", "ITEM 1: NO", " 1. NONE\n", "YES", "2 YES", "", "1 MAYBE")] == ["YES", "NO", "NONE"] + ["UNREAD"] * 4


def test_one_text_on_several_markets_of_an_event_is_one_note_and_other_events_are_others():
    assert note_key(post(11)) == note_key(post(12)) != note_key(post(11, event=8))
    assert note_key(post(11)) != note_key(post(11, text="Another text."))


def test_a_yes_label_is_bought_once_at_the_asks_near_the_best_one_inside_the_window(tmp_path):
    runner, box, api = make(tmp_path, feed=[post(11), post(12)])
    assert runner.cycle()["notes"] == 0 and box["asked"] == [] and runner.books == {}  # the note's other posts are waited for
    snap = run_to(runner, box, 25)
    assert snap["notes"] == 1 and snap["priced"] == 1 and snap["bets"] == 0  # labelled, and the window has not opened
    assert len(box["asked"]) == 1 and "NOTE: X on Tuesday will count.\nQUESTION: Will X happen?\nRULES: Resolves Yes if X.\nLAST PRICE OF YES: 0.40" in box["asked"][0]
    book = runner.books["will-x-happen"]  # the market with the most volume of the two posted
    assert (book.label, book.pre, book.t0, book.end, book.fee_rate) == ("YES", 0.40, T0, T0 + 604800, 0.05)
    snap = run_to(runner, box, 45)
    fills = rows(tmp_path)
    assert [(f["side"], f["price"], f["shares"], f["via"]) for f in fills] == [("bid", 0.62, 80.0, "take"), ("bid", 0.63, 80.0, "take")]
    assert fills[0]["wait_s"] == 45 and fills[0]["label"] == "YES" and fills[0]["ask"] == 0.62  # 0.70 is over the best ask plus the sweep
    cost = 80 * 0.62 * (1 + 0.05 * 0.38) + 80 * 0.63 * (1 + 0.05 * 0.37)
    assert math.isclose(book.cost, cost) and cost <= 100 * 1.02 and book.done and snap["bets"] == 1 and math.isclose(snap["deployed"], cost, abs_tol=0.006)
    run_to(runner, box, 65)
    assert len(rows(tmp_path)) == 2 and len(box["asked"]) == 1  # one bet and one question a note
    assert rows(tmp_path, "notes.jsonl")[0]["markets"] == 2 and rows(tmp_path, "notes.jsonl")[0]["slug"] == "will-x-happen"


def test_a_no_label_is_booked_as_a_short_position_in_yes(tmp_path):
    runner, box, api = make(tmp_path, label="NO")
    run_to(runner, box, 25)
    run_to(runner, box, 40)
    fill, book = rows(tmp_path)[0], runner.books["will-x-happen"]
    assert (fill["side"], fill["price"], fill["bet"], fill["ask"]) == ("ask", 0.62, 1, 0.38)
    assert math.isclose(fill["shares"], 263.16) and math.isclose(book.pos, -263.16)
    assert math.isclose(book.cost, 263.16 * 0.38 * (1 + 0.05 * 0.62))


@pytest.mark.parametrize("label,pre,why,unread", [("NONE", 0.40, "the note decides nothing", 0), ("UNREAD", 0.40, "the reader could not be asked", 1),
                                                    ("YES", 0.97, "price outside the band", 0), ("YES", None, "no fill before the post", 0)])
def test_a_note_without_a_side_or_a_price_in_the_band_is_logged_and_not_bet(tmp_path, label, pre, why, unread):
    runner, box, api = make(tmp_path, label=label, pre=pre)
    run_to(runner, box, 25)
    snap = run_to(runner, box, 60)
    note = rows(tmp_path, "notes.jsonl")
    assert len(note) == 1 and note[0]["skip"] == why and runner.books == {} and rows(tmp_path) == []
    assert (snap["notes"], snap["priced"], snap["bets"], snap["unread"]) == (1, 0, 0, unread)
    assert len(box["asked"]) == (1 if pre == 0.40 else 0)  # the reader is not asked about a market it would not bet on


def test_a_label_whose_side_stays_above_the_ceiling_is_a_miss(tmp_path):
    runner, box, api = make(tmp_path)
    api.ladders["y1"] = ([(0.97, 100.0)], [(0.99, 500.0)])
    run_to(runner, box, 25)
    for after in (40, 200, 299):
        assert run_to(runner, box, after)["bets"] == 0
    snap = run_to(runner, box, 301)
    miss = rows(tmp_path, "misses.jsonl")
    assert snap["gone"] == 1 and len(miss) == 1 and (miss[0]["label"], miss[0]["tries"], miss[0]["last_ask"]) == ("YES", 3, 0.99)
    assert runner.books == {} and rows(tmp_path) == []


def test_notes_already_old_on_the_first_poll_and_markets_already_held_are_left_alone(tmp_path):
    runner, box, api = make(tmp_path, now=T0 + 400)
    assert runner.cycle()["notes"] == 0 and box["asked"] == [] and runner.pending == {} and len(runner.seen) == 1
    runner, box, api = make(tmp_path / "b")
    run_to(runner, box, 25)
    box["feed"] = [post(), post(11, text="A second text on the same market.", at="2026-12-20T23:45:20Z")]
    run_to(runner, box, 45)
    run_to(runner, box, 65)
    notes = rows(tmp_path / "b", "notes.jsonl")
    assert [n.get("skip") for n in notes] == [None, "market already held"] and len(rows(tmp_path / "b")) == 2


def test_a_bet_settles_at_the_outcome_and_trial_scoring_reads_it(tmp_path):
    runner, box, api = make(tmp_path)
    run_to(runner, box, 25)
    opened = run_to(runner, box, 45)
    book = runner.books["will-x-happen"]
    cost, shares = book.cost, book.pos
    box["resolved"]["will-x-happen"] = 1.0
    snap = run_to(runner, box, 45 + 601)
    settled = rows(tmp_path)[-1]
    assert (settled["via"], settled["side"], settled["price"], settled["fee"]) == ("settle", "ask", 1.0, 0)
    assert book.pos == 0 and book.cost == 0 and not book.active and math.isclose(snap["pnl"], shares - cost, abs_tol=0.006)
    trial = Trial("notes", "note1", "v1", 0, opened["ts"], 600, 1000.0, 300, scoring="opened_in_window")
    status = {"latest": snap, "books": [dataclasses.asdict(b) for b in runner.books.values()]}
    assert math.isclose(opened_in_window(trial, rows(tmp_path), status, snap["ts"])["pnl"], shares - cost, abs_tol=0.006)
    run_to(runner, box, 45 + 601 + 86400)
    assert runner.books == {} and math.isclose(runner.banked, shares - cost, abs_tol=1e-3)
    again = Notes(api, NoteConfig(), tmp_path, version="v1", clock=lambda: box["now"], submit=now_or_raise)
    assert math.isclose(again.banked, shares - cost, abs_tol=1e-3) and again.counts["bets"] == 1 and len(again.seen) == 1


def test_a_bet_not_resolved_after_seven_days_is_sold_at_the_bid_with_the_fee(tmp_path):
    runner, box, api = make(tmp_path, label="NO")
    run_to(runner, box, 25)
    run_to(runner, box, 40)
    book = runner.books["will-x-happen"]
    cost, shares = book.cost, -book.pos
    api.ladders["n1"] = ([(0.50, 200.0)], [(0.52, 400.0)])
    run_to(runner, box, 604800)
    first = rows(tmp_path)[-1]
    assert (first["via"], first["side"], first["price"], first["shares"]) == ("exit", "bid", 0.50, 200.0) and first["fee"] == 2.5
    assert book.active and math.isclose(book.pos, -(shares - 200))  # the bid took 200 shares; the rest waits for the next poll
    snap = run_to(runner, box, 604820)
    assert not book.active and book.pos == 0
    assert math.isclose(snap["pnl"], shares * 0.50 * (1 - 0.05 * 0.50) - cost, abs_tol=0.01)


def test_a_restart_keeps_a_note_that_was_waiting_and_asks_about_it_once(tmp_path):
    runner, box, api = make(tmp_path)
    runner.cycle()  # seen at five seconds, not yet handed on
    again, box2, _ = make(tmp_path, now=T0 + 25)
    assert list(again.pending) == [note_key(post())]
    assert again.cycle()["priced"] == 1 and len(box2["asked"]) == 1


def test_a_failed_read_does_not_leave_a_hole_in_the_equity_log_and_a_loss_past_the_budget_halts(tmp_path, capsys):
    runner, box, api = make(tmp_path, stake_usd=400.0, stop_loss=200.0)

    def broken(api, cfg):
        raise RuntimeError("giving up on the feed")

    feed, runner.read_feed = runner.read_feed, broken
    assert runner.cycle()["equity"] == 1000 and len(rows(tmp_path, "equity.jsonl")) == 1 and "scan failed" in capsys.readouterr().out
    runner.read_feed = feed
    run_to(runner, box, 25)
    run_to(runner, box, 45)
    box["resolved"]["will-x-happen"] = 0.0
    assert run_to(runner, box, 700)["halted"] is True and runner.halted


def test_the_kind_is_paper_only_and_shares_no_module_with_another_kinds_decisions():
    kind = KINDS["notes"]
    assert kind.live == () and set(kind.modules) == {"api.py", "fills.py", "notes.py"}


def test_the_proposed_record_is_valid_and_writes_every_parameter_out():
    raw = json.loads((STUDY / "note1.json").read_text())
    record = Record(raw["id"], raw["kind"], raw["stage"], raw["params"])
    assert (record.id, record.kind, record.stage) == ("note1", "notes", "paper") and record.version and record.live_version is None
    assert set(raw["params"]) == {f.name for f in dataclasses.fields(NoteConfig)} - set(FIXED)
    cfg = record.config
    assert cfg == NoteConfig() and cfg.stake_usd / cfg.max_price >= cfg.min_shares and cfg.max_open_usd >= cfg.stake_usd * 1.05
    with pytest.raises(ValueError, match="no live runner"):
        Record("note1", "notes", "live", raw["params"])
    assert Book("s", "q", "c", "y", "n", 0).orders == {}
