"""The options strategy, run from its record, makes exactly the decisions the recorded code version made.

A legitimate change to the options decisions gives opt1 a new version and needs a regenerated fixture;
see tests/options_replay.py.
"""

import json
import lzma
from pathlib import Path

import pytest
from options_replay import FIXTURE, VARIANTS, replay, rows

from pmarb.registry import Record, load


@pytest.fixture(scope="module")
def recorded():
    with lzma.open(FIXTURE, "rt") as f:
        return json.load(f)


@pytest.mark.parametrize("variant", sorted(VARIANTS))
def test_options_decisions_match_the_recorded_version(recorded, variant, tmp_path):
    opt1 = next(r for r in load(Path(__file__).parent / "data" / "registry" / "strategies") if r.id == "opt1")
    record = Record("opt1" if variant == "opt1" else f"opt1-{variant}", "options", "paper",
                    {**opt1.params, **VARIANTS[variant]})
    expected = recorded["expected"][variant]
    assert record.params == Record("check", "options", "paper", expected["params"]).params
    replay(recorded["inputs"], lambda api, feeds: record.paper(api, tmp_path, feeds=feeds))
    equity = rows(tmp_path / record.id / "equity.jsonl")
    assert {row.pop("version") for row in equity} == {record.version}
    assert rows(tmp_path / record.id / "fills.jsonl") == expected["fills"]
    assert equity == expected["equity"]


def test_the_recording_exercises_entries_on_both_sides_and_exits(recorded):
    """Exits from NO positions do not occur in this recording; tests/test_taker.py covers that rule directly."""
    eager, opt1 = recorded["expected"]["eager"]["fills"], recorded["expected"]["opt1"]["fills"]
    assert {(f["via"], f["side"]) for f in eager} >= {("take", "bid"), ("take", "ask"), ("exit", "ask")}
    assert opt1 and len(recorded["inputs"]["ticks"]) >= 30
