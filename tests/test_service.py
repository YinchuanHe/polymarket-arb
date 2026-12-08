"""The registry is checked as a whole, and the paper service follows its changes without a deploy."""

import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from pmarb.promotion import assess
from pmarb.registry import Record, Service, parse
from pmarb.source import Directory

FIXTURE = Path(__file__).parent / "data" / "registry"


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "registry"
    shutil.copytree(FIXTURE, root)
    return root


def write(root: Path, path: str, value) -> None:
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(value if isinstance(value, str) else json.dumps(value))


def read(root: Path, path: str) -> dict:
    return json.loads((root / path).read_text())


def check(root: Path):
    return parse(Directory(root).read())


def eligible_trial(root: Path) -> dict:
    """A finished trial of opt1 with a genuine eligible report, written into the registry."""
    opt1 = check(root).record("opt1")
    trial = {"strategy": "options", "run": "opt1", "version": opt1.version, "tier": 0, "start_ts": 1000,
             "duration_s": 3600, "baseline_equity": 1000.0, "max_gap_s": 300, "id": "opt1-w9", "service": "paper-trials"}
    write(root, "trials/opt1-w9.json", trial)
    t = check(root).trials["opt1-w9"]
    rows = [{"ts": 1000 + 300 * i, "equity": 1000.0 + i, "halted": False, "version": opt1.version} for i in range(13)]
    write(root, "reports/opt1-w9.json", {**assess(t, rows, 9999), "scored_at": 9999, "evidence": {}})
    return trial


def test_the_fixture_registry_parses_with_its_trial_and_log(tree):
    reg = check(tree)
    assert [r.id for r in reg.records] == ["farm1", "farm2", "opt1", "run2"]
    assert reg.trials["opt1-w2"].service == "paper-trials" and reg.log[0]["action"] == "registry.init"
    assert reg.record("options").id == "opt1" and reg.record("").id == "run2" and reg.record("x") is None


@pytest.mark.parametrize("breakage, message", [
    (lambda r: write(r, "trials/opt1-w2.json", {**read(r, "trials/opt1-w2.json"), "run": "opt9"}), "not a options record"),
    (lambda r: write(r, "trials/opt1-w2.json", {**read(r, "trials/opt1-w2.json"), "id": "w2"}), "must have id 'opt1-w2'"),
    (lambda r: write(r, "trials/opt1-w2.json", {**read(r, "trials/opt1-w2.json"), "colour": "red"}), "unexpected keyword"),
    (lambda r: write(r, "trials/opt1-w2.json", "{"), r"trials/opt1-w2.json: Expecting"),
    (lambda r: write(r, "reports/opt1-w2.json", {"trial": {}, "status": "eligible"}), "must assess the trial manifest"),
    (lambda r: write(r, "approvals/opt1-w2.json", {"capital_limit": 100, "loss_limit": 20}), "must rest on an eligible report"),
    (lambda r: write(r, "log.jsonl", '{"ts": 5, "action": "a", "subject": "s"}\n{"ts": 4, "action": "a", "subject": "s"}\n'),
     "line 2 needs a ts no earlier"),
    (lambda r: write(r, "strategies/opt1.json", {**read(r, "strategies/opt1.json"), "stage": "trading"}), "stage must be one of"),
    (lambda r: write(r, "strategies/opt1.json", {**read(r, "strategies/opt1.json"), "stage": "live"}),
     "live without an approval of opt1"),
])
def test_any_problem_rejects_the_whole_registry(tree, breakage, message):
    breakage(tree)
    with pytest.raises(ValueError, match=message):
        check(tree)


def test_an_approval_must_name_its_trial_and_the_next_tier(tree):
    trial = eligible_trial(tree)
    approval = {"strategy": "options", "tier": 1, "capital_limit": 100, "loss_limit": 20, "qualified_run": "opt1",
                "qualified_version": trial["version"], "trial": "opt1-w9", "trial_start_ts": 1000}
    write(tree, "approvals/opt1-w9.json", approval)
    assert check(tree).approvals["opt1-w9"]["capital_limit"] == 100
    for wrong in ({"tier": 2}, {"qualified_version": "other"}, {"loss_limit": 200}, {"capital_limit": "100"}):
        write(tree, "approvals/opt1-w9.json", {**approval, **wrong})
        with pytest.raises(ValueError, match="approvals/opt1-w9.json"):
            check(tree)


class Runner:
    def __init__(self, record):
        self.version, self.cfg, self.steps = record.version, SimpleNamespace(poll_s=20.0), 0

    def step(self):
        self.steps += 1


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def service(tree, tmp_path, monkeypatch):
    monkeypatch.setattr(Record, "paper", lambda self, api, root, **deps: Runner(self))
    clock = Clock()
    return Service(Directory(tree), tmp_path / "paper", None, sync_every_s=300, clock=clock, sleep=clock.sleep)


def test_the_service_trades_paper_records_and_pins_their_params(service):
    service.sync()
    assert sorted(service.runners) == ["farm2", "opt1"] and not service.refused and not service.error
    pin = json.loads((service.out / "opt1" / "record.json").read_text())
    assert pin["kind"] == "options" and pin["params"]["edge_in"] == 0.05
    assert service.cache.exists() and service.view()["commit"] == service.registry.commit
    assert set(service.runs()) >= {"opt1", "options", "farm1", "run2", ""}


def test_registry_changes_start_and_stop_strategies_without_a_restart(service, tree):
    service.sync()
    opt1 = service.runners["opt1"]
    retuned = {**read(tree, "strategies/opt1.json"), "id": "opt2", "aliases": []}
    retuned["params"]["edge_in"] = 0.06
    write(tree, "strategies/opt2.json", retuned)
    write(tree, "strategies/farm2.json", {**read(tree, "strategies/farm2.json"), "stage": "retired"})
    service.sync()
    assert sorted(service.runners) == ["opt1", "opt2"] and service.runners["opt1"] is opt1
    assert service.runners["opt2"].version != opt1.version and "farm2" in service.runs()


def test_a_record_that_goes_live_leaves_the_paper_service_and_its_history_stays_served(service, tree):
    service.sync()
    write(tree, "approvals/opt1-manual-1.json", {
        "strategy": "options", "qualified_run": "opt1", "qualified_version": service.runners["opt1"].version, "tier": 1,
        "capital_limit": 100, "loss_limit": 20, "manual": True, "reason": "Three good days", "approved_at": 1000})
    write(tree, "strategies/opt1.json", {**read(tree, "strategies/opt1.json"), "stage": "live"})
    service.sync()
    assert sorted(service.runners) == ["farm2"] and not service.refused and not service.error
    assert {"opt1", "options"} <= set(service.runs())


def test_a_record_whose_params_change_in_place_is_refused(service, tree):
    service.sync()
    changed = read(tree, "strategies/opt1.json")
    changed["params"]["edge_in"] = 0.07
    write(tree, "strategies/opt1.json", changed)
    service.sync()
    assert "opt1" not in service.runners and "retune under a new id" in service.refused["opt1"]
    assert "farm2" in service.runners


def test_a_broken_registry_leaves_the_last_good_one_running(service, tree):
    service.sync()
    good = service.registry.commit
    write(tree, "strategies/opt3.json", "{not json")
    service.sync()
    assert service.registry.commit == good and "opt3.json" in service.error
    assert sorted(service.runners) == ["farm2", "opt1"] and service.view()["error"] == service.error


def test_a_restart_without_the_source_runs_the_cached_registry(service, tree, tmp_path, monkeypatch):
    service.sync()
    commit = service.registry.commit
    shutil.rmtree(tree)
    restarted = Service(Directory(tree), service.out, None, clock=service.clock, sleep=service.sleep)
    restarted.sync()
    assert restarted.registry.commit == commit and sorted(restarted.runners) == ["farm2", "opt1"]
    assert "no registry directory" in restarted.error


def test_the_run_loop_checks_the_registry_on_its_interval(service, tree, monkeypatch):
    checks = []
    original = Service.sync
    monkeypatch.setattr(Service, "sync", lambda self: checks.append(self.clock()) or original(self))
    service.run(cycles=40)  # 40 polls of 20 s
    assert checks == [1000.0, 1300.0, 1600.0] and service.runners["opt1"].steps == 40


def test_the_status_api_serves_the_registry_and_its_commit(service):
    import urllib.request

    from pmarb.status import serve

    service.sync()
    srv = serve(None, None, "s3cret", 0, host="127.0.0.1", runs=service.runs, registry=service.view)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        def get(route):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/{route}",
                                         headers={"Authorization": "Bearer s3cret"})
            with opener.open(req, timeout=5) as r:
                return json.loads(r.read())
        view, status = get("registry"), get("status?run=opt1")
    finally:
        srv.shutdown()
    assert view["running"] == ["farm2", "opt1"] and view["trials"][0]["id"] == "opt1-w2"
    assert status["registry"] == view["commit"] == service.registry.commit
    assert status["strategy"]["version"] == service.registry.record("opt1").version
