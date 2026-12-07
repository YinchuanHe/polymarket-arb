"""Operator commands change the registry branch, one checked and logged commit at a time."""

import json
import shutil
import subprocess
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import pytest

from pmarb.live_options import authorize, qualify
from pmarb.pipeline import Checkout, Status, add, approve, retune, stage, trial_score, trial_start
from pmarb.registry import status_runs
from pmarb.status import serve

FIXTURE = Path(__file__).parent / "data" / "registry"


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path):
    """A clone whose origin has a registry branch holding the fixture registry."""
    origin, seed, clone = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "clone"
    git(tmp_path, "init", "--quiet", "--bare", str(origin))
    shutil.copytree(FIXTURE, seed)
    git(seed, "init", "--quiet", "-b", "registry")
    git(seed, "config", "user.name", "test")
    git(seed, "config", "user.email", "test@example.invalid")
    git(seed, "add", "-A")
    git(seed, "commit", "--quiet", "-m", "seed")
    git(seed, "push", "--quiet", str(origin), "registry")
    git(tmp_path, "clone", "--quiet", str(origin), str(clone))
    git(clone, "config", "user.name", "test")
    git(clone, "config", "user.email", "test@example.invalid")
    return clone


def remote_registry(repo):
    with Checkout(repo) as checkout:
        return checkout.registry()


def opened(repo, clock=lambda: 2_000_000_000):
    return Checkout(repo, clock=clock)


def test_records_are_added_retuned_and_moved_by_pushed_commits(repo):
    with opened(repo) as c:
        add(c, {"id": "farm3", "kind": "farm", "stage": "retired", "note": "never ran"})
    with opened(repo) as c:
        retune(c, "options", "opt2", {"edge_in": 0.06, "stake_usd": 10})
    with opened(repo) as c:
        stage(c, "farm2", "retired")
    reg = remote_registry(repo)
    assert reg.record("opt2").params["edge_in"] == 0.06 and reg.record("opt2").stage == "paper"
    assert reg.record("opt2").note == 'Retuned from opt1: edge_in=0.06, stake_usd=10.'
    assert reg.record("farm2").stage == "retired" and reg.record("farm2").aliases == ("farm",)
    assert [(e["action"], e["subject"]) for e in reg.log[1:]] == [
        ("record.add", "farm3"), ("record.add", "opt2"), ("record.stage", "farm2")]
    assert reg.log[-1]["from"] == "paper" and reg.log[2]["version"] == reg.record("opt2").version
    messages = git(repo, "log", "--format=%s", "origin/registry").splitlines()
    assert messages[:3] == ["Move strategy farm2 from paper to retired", "Add strategy opt2 (options, paper)",
                            "Add strategy farm3 (farm, retired)"]


@pytest.mark.parametrize("change, message", [
    (lambda c: retune(c, "opt1", "opt2", {"edge": 0.1}), r"no parameters \['edge'\]"),
    (lambda c: retune(c, "opt1", "opt2", {"edge_in": 0.05}), "leave the params as they are"),
    (lambda c: retune(c, "run2", "run3", {"edge_in": 0.05}), "not a record with params"),
    (lambda c: add(c, {"id": "opt1", "kind": "options", "stage": "retired"}), "already exists"),
    (lambda c: stage(c, "opt1", "paper"), "already paper"),
    (lambda c: stage(c, "run2", "paper"), "a paper record needs params"),
    (lambda c: stage(c, "opt1", "live"), "live without an approval of a trial of opt1"),
    (lambda c: stage(c, "farm2", "live"), "kind farm has no live runner"),
])
def test_bad_changes_are_refused_before_anything_is_pushed(repo, change, message):
    head = git(repo, "rev-parse", "origin/registry")
    with opened(repo) as c, pytest.raises(ValueError, match=message):
        change(c)
    git(repo, "fetch", "--quiet")
    assert git(repo, "rev-parse", "origin/registry") == head


def test_a_dry_run_pushes_nothing_and_a_stale_checkout_cannot_overwrite(repo, capsys):
    head = git(repo, "rev-parse", "origin/registry")
    with opened(repo) as c:
        assert stage(c, "farm2", "retired", dry_run=True) == ""
    assert '"stage": "retired"' in capsys.readouterr().out
    git(repo, "fetch", "--quiet")
    assert git(repo, "rev-parse", "origin/registry") == head
    with opened(repo) as first, opened(repo) as second:
        stage(first, "farm2", "retired")
        with pytest.raises(ValueError, match="push"):
            stage(second, "opt1", "retired")
    assert remote_registry(repo).record("opt1").stage == "paper"


class FakeStatus:
    def __init__(self, view):
        self.view = view

    def get(self, route, **query):
        assert route == "status"
        return self.view


def service_view(reg, run="opt1", ts=1_999_999_990, equity=1500.25, **changes):
    return {"strategy": reg.record(run).describe(), "latest": {"ts": ts, "equity": equity}, "halted": False,
            "registry": reg.commit, **changes}


def test_a_trial_starts_at_the_services_latest_poll_and_version(repo):
    reg = remote_registry(repo)
    view = service_view(reg)
    view["strategy"]["version"] = "deployedversion1"
    with opened(repo) as c:
        trial_start(c, FakeStatus(view), "opt1-w3", "options", "paper-trials", 72, "opened_in_window", 300,
                    2_000_000_000)
    trial = remote_registry(repo).trials["opt1-w3"]
    assert (trial.run, trial.version, trial.start_ts, trial.baseline_equity) == ("opt1", "deployedversion1",
                                                                                1_999_999_990, 1500.25)
    assert trial.duration_s == 259200 and trial.service == "paper-trials" and trial.tier == 0
    with opened(repo) as c, pytest.raises(ValueError, match="opt1-w3 of opt1 on paper-trials is still open"):
        trial_start(c, FakeStatus(view), "opt1-w4", "opt1", "paper-trials", 72, "equity", 300, 2_000_000_000)


@pytest.mark.parametrize("changes, message", [
    ({"ts": 1_999_999_000}, "has not polled"),
    ({"halted": True}, "halted"),
    ({"strategy": {"id": "farm2", "stage": "paper", "version": "v"}}, "does not report opt1"),
])
def test_a_trial_needs_a_live_unhalted_run_of_that_record(repo, changes, message):
    reg = remote_registry(repo)
    view = service_view(reg, **({k: v for k, v in changes.items() if k != "ts"}))
    if "ts" in changes:
        view["latest"]["ts"] = changes["ts"]
    with opened(repo) as c, pytest.raises(ValueError, match=message):
        trial_start(c, FakeStatus(view), "opt1-w3", "opt1", "paper-trials", 72, "equity", 300, 2_000_000_000)
    with opened(repo) as c, pytest.raises(ValueError, match="not a record the paper service trades"):
        trial_start(c, FakeStatus(view), "run2-w1", "run2", "paper-trials", 72, "equity", 300, 2_000_000_000)


def test_pages_that_cut_a_timestamp_in_two_are_refetched_whole():
    rows = [{"ts": t} for t in range(1, 500)] + [{"ts": 500, "n": n} for n in range(3)] + [{"ts": 501}]

    class Pages(Status):
        def get(self, route, run, since, order, limit):
            assert order == "asc"
            return [r for r in rows if r["ts"] > since][:limit]

    assert Pages("http://x", "t").rows("fills", "opt1", 0) == rows
    assert Pages("http://x", "t").rows("fills", "opt1", 0, until=10)[-1]["ts"] < 500


@pytest.fixture
def paper(tmp_path, repo):
    """A status server for an opt1 paper run that traded one market inside a finished window."""
    reg = remote_registry(repo)
    opt1 = reg.record("opt1")
    out = tmp_path / "paper"
    run = out / "opt1"
    run.mkdir(parents=True)
    rows = [{"ts": 10_000 + 300 * i, "equity": 1000.0 + i / 100, "halted": False, "version": opt1.version}
            for i in range(871)]  # 72 hours of polls 5 minutes apart, and a little more
    (run / "equity.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    fills = [{"ts": 10_100, "slug": "m1", "side": "bid", "shares": 10.0, "price": 0.4, "fee": 0.0},
             {"ts": 10_200, "slug": "m1", "side": "ask", "shares": 10.0, "price": 0.5, "fee": 0.0}]
    (run / "fills.jsonl").write_text("".join(json.dumps(f) + "\n" for f in fills))
    (run / "state.json").write_text(json.dumps({"started": 10_000, "halted": False, "books": [
        {"slug": "m1", "pos": 0.0, "cash": 1.0, "orders": {}, "last_mid": 0.5, "active": False}]}))
    srv = serve(None, None, "s3cret", 0, host="127.0.0.1", runs=status_runs(list(reg.records), out),
                registry=lambda: {"commit": reg.commit})
    status = Status(f"http://127.0.0.1:{srv.server_address[1]}", "s3cret", build_opener(ProxyHandler({})))
    yield status, opt1
    srv.shutdown()


def open_trial(repo, opt1, scoring="opened_in_window", duration=259_200):
    with opened(repo, clock=lambda: 10_000) as c:
        c.write("trials/opt1-w3.json", {"strategy": "options", "run": "opt1", "version": opt1.version, "tier": 0,
                                        "start_ts": 10_000, "duration_s": duration, "baseline_equity": 1000.0,
                                        "max_gap_s": 300, "scoring": scoring, "id": "opt1-w3",
                                        "service": "paper-trials"})
        c.commit("open", "trial.start", "opt1-w3")


def test_a_finished_trial_is_scored_on_complete_evidence_and_recorded(repo, paper, tmp_path):
    status, opt1 = paper
    open_trial(repo, opt1)
    with opened(repo) as c:
        report, commit = trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")
    assert commit and report["status"] == "eligible" and report["snapshots"] == 865
    assert report["opened_in_window"] == {"scored_through": 271_000, "markets": 1, "carried_in_markets": 0,
                                          "realized": 1.0, "open": 0.0, "pnl": 1.0}
    assert report["evidence"]["equity_rows"] == 865 and report["evidence"]["fills_rows"] == 2
    saved = (tmp_path / "evidence" / "opt1-w3" / "equity.jsonl").read_text().splitlines()
    assert len(saved) == 865 and json.loads(saved[-1])["ts"] == 269_200
    reg = remote_registry(repo)
    assert reg.reports["opt1-w3"]["status"] == "eligible" and reg.log[-1]["pnl"] == 1.0
    with opened(repo) as c, pytest.raises(ValueError, match="already has a recorded report"):
        trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")


def test_an_unfinished_trial_is_reported_but_not_recorded(repo, paper, tmp_path):
    status, opt1 = paper
    open_trial(repo, opt1, duration=300_000)
    with opened(repo) as c:
        report, commit = trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")
    assert report["status"] == "pending" and commit == "" and "opt1-w3" not in remote_registry(repo).reports


def test_an_approval_rests_on_an_eligible_report_and_reads_as_live_options_expects(repo, paper, tmp_path):
    status, opt1 = paper
    open_trial(repo, opt1, scoring="equity")
    with opened(repo) as c:
        trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")
    with opened(repo) as c:
        approve(c, "opt1-w3", 100, 20)
    reg = remote_registry(repo)
    approval, trial = reg.approvals["opt1-w3"], reg.trials["opt1-w3"]
    assert approval == {"strategy": "options", "qualified_run": "opt1", "qualified_version": opt1.version, "tier": 1,
                        "capital_limit": 100, "loss_limit": 20, "trial": "opt1-w3", "trial_start_ts": 10_000}
    rows = [json.loads(line) for line in (tmp_path / "evidence" / "opt1-w3" / "equity.jsonl").read_text().splitlines()]
    assert qualify(trial, rows, approval, None, 300_000)["plan"]["capital_limit"] == 100
    with opened(repo) as c, pytest.raises(ValueError, match="already has an approval"):
        approve(c, "opt1-w3", 100, 20)
    with opened(repo) as c:
        stage(c, "opt1", "live")
    # what the execution host checks before activating: the evidence trial-score kept, against the recorded digests
    decision, record = authorize(remote_registry(repo), "opt1", "opt1-w3", 100, 20, None, 300_000,
                                 tmp_path / "evidence" / "opt1-w3")
    assert decision["plan"] == {k: v for k, v in approval.items() if k not in ("trial", "trial_start_ts")}
    assert record.stage == "live" and record.version == trial.version


def test_a_failed_trial_cannot_be_approved(repo, paper, tmp_path):
    status, opt1 = paper
    open_trial(repo, opt1, scoring="equity")
    with opened(repo) as c:  # equity rose but the trial was pinned to another version
        trial = json.loads((c.dir / "trials" / "opt1-w3.json").read_text())
        c.write("trials/opt1-w3.json", {**trial, "version": "another-version"})
        c.commit("repin", "trial.start", "opt1-w3")
    with opened(repo) as c:
        report, _ = trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")
    assert report["status"] == "failed" and report["reasons"] == ["the strategy version changed"]
    with opened(repo) as c, pytest.raises(ValueError, match="has not qualified"):
        approve(c, "opt1-w3", 100, 20)
