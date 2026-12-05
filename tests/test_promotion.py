from dataclasses import replace

import pytest

from pmarb.promotion import Trial, assess, next_tier


PAPER = Trial("options", "opt1", "commit", 0, 1000, 720, 1000.0, 300)
LIVE = replace(PAPER, tier=1, current_capital=100, max_drawdown=20)


def rows(last_equity=1001, middle_equity=999, halted=False):
    return [
        {"ts": 1000, "equity": 1000, "halted": False},
        {"ts": 1240, "equity": 1003, "halted": False},
        {"ts": 1480, "equity": middle_equity, "halted": halted},
        {"ts": 1720, "equity": last_equity, "halted": False},
    ]


def test_trial_cannot_advance_before_the_full_observation_window():
    report = assess(PAPER, rows()[:2], 1300)
    assert report["status"] == "pending"
    with pytest.raises(ValueError, match="has not qualified"):
        next_tier(report, PAPER, 100, 20)


def test_positive_paper_trial_can_propose_only_the_next_authorized_tier():
    report = assess(PAPER, rows(), 1720)
    assert report["status"] == "eligible"
    assert report["net_pnl"] == 1
    assert next_tier(report, PAPER, 100, 20)["tier"] == 1


def test_missing_halted_and_flat_evidence_fail_the_gate():
    assert assess(PAPER, rows()[::2] + rows()[-1:], 1720)["status"] == "failed"
    assert assess(PAPER, rows(halted=True), 1720)["status"] == "failed"
    assert assess(PAPER, rows(last_equity=1000), 1720)["status"] == "failed"
    assert assess(PAPER, rows()[:-1], 1800)["status"] == "incomplete"


def test_live_trial_requires_drawdown_to_stay_below_its_limit():
    report = assess(LIVE, rows(middle_equity=983), 1720)
    assert report["max_drawdown"] == 20
    assert report["status"] == "failed"


def test_higher_tier_requires_a_new_capital_and_loss_limit():
    report = assess(LIVE, rows(), 1720)
    with pytest.raises(ValueError, match="exceed the current tier"):
        next_tier(report, LIVE, 100, 20)
    with pytest.raises(ValueError, match="loss limit"):
        next_tier(report, LIVE, 200, 201)
    assert next_tier(report, LIVE, 200, 20) == {
        "strategy": "options",
        "qualified_run": "opt1",
        "qualified_version": "commit",
        "tier": 2,
        "capital_limit": 200,
        "loss_limit": 20,
    }
