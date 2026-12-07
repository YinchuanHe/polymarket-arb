"""A live strategy is a registry record, activated on the execution host, sized from its approval and paused by the registry."""

import json
import shutil
from pathlib import Path
from unittest.mock import Mock

import pytest

from pmarb import registry as registry_module
from pmarb.api import Api
from pmarb.live_options import MIN_FIRST_TRIAL, Gate, Journal, LiveOptions, activate, authorize, cycle, sized, units
from pmarb.promotion import assess, digest, next_tier
from pmarb.registry import parse
from pmarb.source import Directory

FIXTURE = Path(__file__).parent / "data" / "registry"
START = 1_900_000_000


def read(root: Path, path: str) -> dict:
    return json.loads((root / path).read_text())


def write(root: Path, path: str, value) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(value if isinstance(value, str) else json.dumps(value, indent=2) + "\n")


def registry_at(root: Path):
    return parse(Directory(root).read())


class Broker:
    wallet = "wallet"

    def __init__(self):
        self.balance = units(100)

    def validate_account(self):
        pass

    def has_positions(self):
        return False

    def cash(self):
        return self.balance

    def shares(self, token):
        return 0


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def approved(tmp_path):
    """opt1 after an eligible 72-hour trial, approved at $100 capital and a $20 loss limit and staged live."""
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE, root)
    opt1 = registry_at(root).record("opt1")
    write(root, "trials/opt1-w3.json", {
        "strategy": "options", "run": "opt1", "version": opt1.version, "tier": 0, "start_ts": START,
        "duration_s": MIN_FIRST_TRIAL, "baseline_equity": 1000.0, "max_gap_s": 300, "scoring": "equity",
        "id": "opt1-w3", "service": "paper-trials"})
    trial = registry_at(root).trials["opt1-w3"]
    equity = [{"ts": START + 300 * i, "equity": 1000.0 + i / 100, "halted": False, "version": opt1.version}
              for i in range(MIN_FIRST_TRIAL // 300 + 1)]
    status = {"strategy": opt1.describe(), "latest": equity[-1]}
    now = trial.end_ts + 60
    report = {**assess(trial, equity, now), "scored_at": now,
              "evidence": {"equity_rows": len(equity), "equity_sha256": digest(equity), "status_sha256": digest([status])}}
    write(root, "reports/opt1-w3.json", report)
    write(root, "approvals/opt1-w3.json", {**next_tier(report, trial, 100, 20), "trial": "opt1-w3", "trial_start_ts": START})
    write(root, "strategies/opt1.json", {**read(root, "strategies/opt1.json"), "stage": "live"})
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (evidence / "equity.jsonl").write_text("".join(json.dumps(r) + "\n" for r in equity))
    (evidence / "status.json").write_text(json.dumps(status, indent=2))
    return root, evidence, now


def activated(root: Path, evidence: Path, now: int, path: Path):
    decision, record = authorize(registry_at(root), "opt1", "opt1-w3", 100, 20, None, now, evidence)
    journal, broker = Journal(path), Broker()
    activate(journal, broker, decision, now, record)
    return journal, broker, record


def test_a_first_tier_is_activated_from_the_registry_and_runs_the_records_params_at_the_approved_size(approved, tmp_path):
    root, evidence, now = approved
    journal, broker, record = activated(root, evidence, now, tmp_path / "opt1.sqlite")
    state = journal.load()
    assert state["code"] == record.live_version and state["code"] != record.version
    assert state["strategy"] == {"id": "opt1", "kind": "options", "version": record.version,
                                 "params": json.loads(json.dumps(record.params))}
    assert state["plan"]["qualified_run"] == "opt1" and state["run"] == f"opt1-live-{now}"
    live = LiveOptions(journal, broker, Api())
    assert live.cfg == sized(record, 100, 20)
    assert (live.cfg.stake_usd, live.cfg.max_pos_usd, live.cfg.max_deployed_usd, live.cfg.stop_loss) == (2.0, 4.0, 30.0, 20.0)
    assert (live.cfg.edge_in, live.cfg.price_band, live.cfg.reentry_s) == (0.05, (0.03, 0.97), 1800)


def test_sizing_keeps_a_retuned_records_decisions_and_scales_only_its_money():
    base = registry_at(FIXTURE).record("opt1")
    retuned = registry_module.Record("opt2", "options", "live", {**base.params, "start_cash": 2000.0, "edge_in": 0.07})
    cfg = sized(retuned, 100, 20)
    assert (cfg.start_cash, cfg.stake_usd, cfg.max_pos_usd, cfg.max_deployed_usd) == (100.0, 1.0, 2.0, 15.0)
    assert cfg.edge_in == 0.07 and cfg.run == "opt2"


@pytest.mark.parametrize("change, message", [
    ({"capital": 200}, "restate exactly those"),
    ({"loss_limit": 25}, "restate exactly those"),
    ({"trial_id": "opt1-w2"}, "no approved trial opt1-w2"),
    ({"strategy": "farm2"}, "does not observe the record farm2"),
    ({"folder": None}, "needs the trial's evidence"),
])
def test_activation_refuses_anything_but_the_approved_trial_and_its_limits(approved, change, message):
    root, evidence, now = approved
    args = {"strategy": "opt1", "trial_id": "opt1-w3", "capital": 100, "loss_limit": 20, "current": None, "now": now,
            "folder": evidence, **change}
    with pytest.raises(ValueError, match=message):
        authorize(registry_at(root), **args)


def test_activation_refuses_evidence_other_than_what_the_report_recorded(approved):
    root, evidence, now = approved
    rows = [json.loads(line) for line in (evidence / "equity.jsonl").read_text().splitlines()]
    rows[100]["equity"] += 5
    (evidence / "equity.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    with pytest.raises(ValueError, match="not the evidence the registry's report recorded"):
        authorize(registry_at(root), "opt1", "opt1-w3", 100, 20, None, now, evidence)


def test_activation_needs_a_live_record_with_the_version_the_trial_observed(approved, monkeypatch):
    root, evidence, now = approved
    write(root, "strategies/opt1.json", {**read(root, "strategies/opt1.json"), "stage": "paper"})
    with pytest.raises(ValueError, match="paper options record"):
        authorize(registry_at(root), "opt1", "opt1-w3", 100, 20, None, now, evidence)
    write(root, "strategies/opt1.json", {**read(root, "strategies/opt1.json"), "stage": "live"})
    monkeypatch.setattr(registry_module, "fingerprint", lambda modules: "edited code")
    with pytest.raises(ValueError, match="but trial opt1-w3 observed version"):
        authorize(registry_at(root), "opt1", "opt1-w3", 100, 20, None, now, evidence)


def test_the_runner_refuses_a_journal_activated_under_other_code(approved, tmp_path, monkeypatch):
    root, evidence, now = approved
    journal, broker, _ = activated(root, evidence, now, tmp_path / "opt1.sqlite")
    monkeypatch.setattr(registry_module, "fingerprint", lambda modules: "edited code")
    with pytest.raises(ValueError, match="runs opt1 as another version"):
        LiveOptions(journal, broker, Api())


def test_the_registry_pauses_and_resumes_a_live_strategy_but_cannot_change_it(approved, tmp_path):
    root, _, _ = approved
    clock = Clock()
    gate = Gate(Directory(root), tmp_path / "registry.json", registry_at(root).record("opt1"), every_s=300, clock=clock)
    record = read(root, "strategies/opt1.json")
    assert gate.check() == ""
    write(root, "strategies/opt1.json", {**record, "stage": "paper"})
    assert gate.check() == ""  # read again only after the interval
    clock.now += 300
    assert gate.check().startswith("opt1 is paper in the registry")
    write(root, "strategies/opt1.json", record)
    clock.now += 300
    assert gate.check() == ""
    write(root, "strategies/opt1.json", {**record, "params": {**record["params"], "edge_in": 0.01}})
    clock.now += 300
    assert "not the activated" in gate.check()
    write(root, "strategies/opt1.json", record)
    clock.now += 300
    assert gate.check() == ""
    write(root, "strategies/opt9.json", "{not json")
    clock.now += 300
    assert gate.check() == "" and "opt9.json" in gate.error  # a broken snapshot leaves the last good one in force


def test_a_restarted_runner_without_the_registry_uses_its_cache_or_waits(approved, tmp_path):
    root, _, _ = approved
    record = registry_at(root).record("opt1")
    assert Gate(Directory(root), tmp_path / "registry.json", record).check() == ""
    shutil.rmtree(root)
    assert Gate(Directory(root), tmp_path / "registry.json", record).check() == ""
    assert Gate(Directory(root), tmp_path / "other.json", record).check().startswith("no registry snapshot")


class Fixed:
    def __init__(self, reason):
        self.reason = reason

    def check(self):
        return self.reason


def test_a_paused_strategy_settles_what_it_sent_and_sends_nothing_new(approved, tmp_path):
    root, evidence, now = approved
    journal, broker, _ = activated(root, evidence, now, tmp_path / "opt1.sqlite")
    live = LiveOptions(journal, broker, Api())
    live.poll, live.reconcile = Mock(return_value={"ts": now}), Mock(return_value=True)
    assert cycle(live, Fixed("opt1 is paper in the registry"), tmp_path / "STOP", now) == (None, "opt1 is paper in the registry")
    assert live.reconcile.called and not live.poll.called
    assert cycle(live, Fixed(""), tmp_path / "STOP", now) == ({"ts": now}, "")
    (tmp_path / "STOP").touch()
    assert cycle(live, Fixed(""), tmp_path / "STOP", now) == (None, "")
    assert journal.load()["halt"] == "STOP file"


def promoted(root: Path, tier: int, capital: float, loss: float, **changes) -> str:
    """An owner's manual promotion of opt1, as `pipeline promote` writes it."""
    opt1 = registry_at(root).record("opt1")
    name = f"opt1-manual-{tier}"
    write(root, f"approvals/{name}.json", {
        "strategy": "options", "qualified_run": "opt1", "qualified_version": opt1.version, "tier": tier,
        "capital_limit": capital, "loss_limit": loss, "manual": True, "reason": "the owner's judgement",
        "approved_at": START, **changes})
    return name


@pytest.fixture
def manual(tmp_path):
    """opt1 promoted by hand to tier 1 at $100 and a $20 loss limit, with no trial, and staged live."""
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE, root)
    promoted(root, 1, 100, 20)
    write(root, "strategies/opt1.json", {**read(root, "strategies/opt1.json"), "stage": "live"})
    return root


def test_a_manual_promotion_is_activated_only_when_the_operator_confirms_it_on_the_host(manual, tmp_path):
    with pytest.raises(ValueError, match="rests on no trial; confirm it with --manual"):
        authorize(registry_at(manual), "opt1", "opt1-manual-1", 100, 20, None, START)
    with pytest.raises(ValueError, match="restate exactly those"):
        authorize(registry_at(manual), "opt1", "opt1-manual-1", 100, 25, None, START, manual=True)
    with pytest.raises(ValueError, match="has no evidence to check"):
        authorize(registry_at(manual), "opt1", "opt1-manual-1", 100, 20, None, START, tmp_path, manual=True)
    decision, record = authorize(registry_at(manual), "opt1", "opt1-manual-1", 100, 20, None, START, manual=True)
    assert decision["plan"]["manual"] is True and decision["plan"]["reason"] == "the owner's judgement"
    journal, broker = Journal(tmp_path / "opt1.sqlite"), Broker()
    state = activate(journal, broker, decision, START, record)
    assert (state["plan"]["tier"], state["plan"]["capital_limit"], state["code"]) == (1, 100, record.live_version)
    assert LiveOptions(journal, broker, Api()).cfg == sized(record, 100, 20)

    promoted(manual, 2, 250, 40)  # the next tier, by hand too, once the first is running
    with pytest.raises(ValueError, match="no manual promotion opt1-w3"):
        authorize(registry_at(manual), "opt1", "opt1-w3", 250, 40, journal.load(), START, manual=True)
    decision, record = authorize(registry_at(manual), "opt1", "opt1-manual-2", 250, 40, journal.load(), START, manual=True)
    broker.balance = units(250)
    assert activate(journal, broker, decision, START + 60, record)["plan"]["tier"] == 2


def test_a_manual_promotion_must_be_the_next_tier_of_the_version_the_owner_promoted(manual, monkeypatch):
    promoted(manual, 2, 250, 40)
    with pytest.raises(ValueError, match="is tier 2, but opt1 has no active tier"):
        authorize(registry_at(manual), "opt1", "opt1-manual-2", 250, 40, None, START, manual=True)
    monkeypatch.setattr(registry_module, "fingerprint", lambda modules: "edited code")
    with pytest.raises(ValueError, match="but opt1-manual-1 promoted version"):
        authorize(registry_at(manual), "opt1", "opt1-manual-1", 100, 20, None, START, manual=True)


@pytest.mark.parametrize("tier, changes, message", [
    (1, {"reason": "  "}, "must give the owner's reason"),
    (1, {"loss_limit": 150}, "positive loss limit no greater than its capital"),
    (1, {"qualified_run": "farm2", "strategy": "farm"}, "must be named farm2-manual-<tier>"),
    (1, {"extra": 1}, "must have exactly the fields"),
    (2, {}, "approves tier 2 of opt1 without an approved tier 1"),
])
def test_the_registry_accepts_a_manual_promotion_only_with_a_reason_and_as_the_next_tier(tmp_path, tier, changes, message):
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE, root)
    promoted(root, tier, 100, 20, **changes)
    with pytest.raises(ValueError, match=message):
        registry_at(root)


def test_a_pause_file_holds_a_strategy_until_it_is_removed(approved, tmp_path):
    from pmarb.live_options import pause_mark, write_pause

    root, evidence, now = approved
    journal, broker, _ = activated(root, evidence, now, tmp_path / "opt1.sqlite")
    live = LiveOptions(journal, broker, Api())
    live.poll, live.reconcile = Mock(return_value={"ts": now}), Mock(return_value=True)
    pause = tmp_path / "PAUSE"
    write_pause(pause, "portal", now, requested_at=now - 5)
    assert cycle(live, Fixed(""), tmp_path / "STOP", now, pause) == (None, "paused by the portal")
    assert live.reconcile.called and not live.poll.called
    assert write_pause(pause, "operator", now + 60)["since"] == now  # a later pause keeps when the first began
    pause.write_text("not json")
    assert cycle(live, Fixed(""), tmp_path / "STOP", now, pause) == (None, "paused by the operator")
    pause.unlink()
    assert pause_mark(pause) is None and cycle(live, Fixed(""), tmp_path / "STOP", now, pause) == ({"ts": now}, "")
