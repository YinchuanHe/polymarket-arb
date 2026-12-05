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


WINDOWED = replace(PAPER, scoring="opened_in_window")


def fill(ts, slug, side, shares, price, fee=0.0):
    return {"ts": ts, "slug": slug, "side": side, "shares": shares, "price": price, "fee": fee}


def snapshot(books, ts=1720):
    return {"latest": {"ts": ts}, "books": [{"slug": s, "pos": p, "last_mid": m} for s, p, m in books]}


def test_carried_in_winner_cannot_qualify_a_window_whose_own_trades_lost():
    fills = [
        fill(900, "carried", "bid", 100, 0.08),     # bought before the window
        fill(1100, "carried", "ask", 100, 1.0),     # settles inside it: +92 of equity gain
        fill(1200, "loser", "bid", 10, 0.5, 0.05),  # opened inside the window
        fill(1500, "loser", "ask", 10, 0.3, 0.05),
    ]
    report = assess(WINDOWED, rows(last_equity=1090), 1720, fills, snapshot([("carried", 0, None), ("loser", 0, 0.3)]))
    assert report["net_pnl"] == 90
    assert report["opened_in_window"] == {"scored_through": 1720, "markets": 1, "carried_in_markets": 1,
                                          "realized": -2.1, "open": 0.0, "pnl": -2.1}
    assert report["status"] == "failed"
    assert "P&L on positions opened in the window was not positive" in report["reasons"]


def test_open_positions_opened_in_the_window_are_valued_at_the_snapshot_mark():
    fills = [fill(1100, "open", "bid", 10, 0.4, 0.024), fill(1300, "late", "bid", 5, 0.5)]
    window = assess(WINDOWED, rows(), 1720, fills, snapshot([("open", 10, 0.6), ("late", 5, 0.5)]))["opened_in_window"]
    assert window["markets"] == 2
    assert window["open"] == round(-4.024 + 6 - 2.5 + 2.5, 2)
    assert window["pnl"] > 0


def test_windowed_scoring_requires_complete_and_reconciled_evidence():
    with pytest.raises(ValueError, match="supply fills"):
        assess(WINDOWED, rows(), 1720)
    assert assess(WINDOWED, rows()[:2], 1300)["status"] == "pending"
    with pytest.raises(ValueError, match="reconcile"):
        assess(WINDOWED, rows(), 1720, [fill(1100, "a", "ask", 10, 0.5)], snapshot([("a", 0, 0.5)]))
    with pytest.raises(ValueError, match="no mark"):
        assess(WINDOWED, rows(), 1720, [fill(1100, "a", "bid", 10, 0.5)], snapshot([("a", 10, None)]))
    with pytest.raises(ValueError, match="before the window ended"):
        assess(WINDOWED, rows(), 1720, [], snapshot([], ts=1700))


def test_markets_first_entered_after_the_window_do_not_count():
    fills = [fill(1100, "in", "bid", 10, 0.5), fill(1700, "in", "ask", 10, 0.6), fill(1719, "after", "bid", 10, 0.5)]
    report = assess(replace(WINDOWED, duration_s=600), rows(), 1720, fills, snapshot([("in", 0, 0.6), ("after", 10, 0.1)]))
    assert report["opened_in_window"]["markets"] == 1
    assert report["opened_in_window"]["pnl"] == 1.0


def test_unknown_scoring_rule_is_rejected():
    with pytest.raises(ValueError, match="scoring"):
        replace(PAPER, scoring="best_case")
