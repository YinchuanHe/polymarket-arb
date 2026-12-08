"""Operator commands change the registry branch, one checked and logged commit at a time."""

import dataclasses
import json
import shutil
import subprocess
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

import pytest

from pmarb.live_options import Journal, activate, authorize, export, qualify, units
from pmarb.pipeline import (Checkout, Status, add, approve, live_trial_score, live_trial_start, paper_status, promote,
                            retune, stage, trial_score, trial_start)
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
    (lambda c: stage(c, "opt1", "live"), "live without an approval of opt1"),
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


def test_an_agent_reads_the_status_api_from_railway_when_it_has_no_token():
    calls = []

    def railway(command, **kwargs):
        calls.append((command, kwargs["cwd"]))
        out = json.dumps({"RAILWAY_PUBLIC_DOMAIN": "paper.example.app", "STATUS_TOKEN": "t" * 32, "OTHER": "x"})
        return subprocess.CompletedProcess(command, 0, out, "")

    status = paper_status("", "paper-trials", {"RAILWAY_LINKED_DIR": "/linked"}, railway)
    assert (status.url, status.token) == ("https://paper.example.app", "t" * 32)
    assert calls == [(["railway", "variable", "list", "--service", "paper-trials", "--environment", "production", "--json"],
                      "/linked")]
    given = paper_status("https://given", "paper-trials", {"STATUS_TOKEN": "s", "RAILWAY_LINKED_DIR": "/linked"}, railway)
    assert (given.url, given.token, len(calls)) == ("https://given", "s", 1)  # what is set wins, and Railway is not asked
    with pytest.raises(ValueError, match="RAILWAY_LINKED_DIR"):
        paper_status("", "paper-trials", {}, railway)
    failed = lambda command, **kwargs: subprocess.CompletedProcess(command, 1, "", "Unauthorized")
    with pytest.raises(ValueError, match="could not read the paper-trials service's variables from Railway: Unauthorized"):
        paper_status("", "paper-trials", {"RAILWAY_LINKED_DIR": "/linked"}, failed)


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


class Wallet:
    """A strategy's dedicated wallet as activation sees it: collateral and no positions."""
    wallet = "0xstrategy"

    def __init__(self, cash):
        self.balance = units(cash)

    def validate_account(self):
        pass

    def has_positions(self):
        return False

    def cash(self):
        return self.balance

    def shares(self, token):
        return 0


def record_equity(journal, start, count, value=lambda i: 100.0 + i / 100):
    """Equity rows as the live runner journals them, one every 20 seconds."""
    state = journal.load()
    for i in range(count):
        state["last_snapshot"] = start + 20 * i
        journal.save(state, "equity", {"ts": start + 20 * i, "equity": value(i), "halted": False, "run": state["run"],
                                       "version": state["code"], "tier": state["plan"]["tier"]})


def exported(journal, path, now):
    path.write_text(json.dumps(export(journal, now)))
    return path


@pytest.fixture
def live(repo, paper, tmp_path):
    """opt1 approved on its paper trial, staged live and activated at tier 1 with $100, then running for 200 s."""
    status, opt1 = paper
    open_trial(repo, opt1, scoring="equity")
    with opened(repo) as c:
        trial_score(c, status, "opt1-w3", 300_000, tmp_path / "evidence")
    with opened(repo) as c:
        approve(c, "opt1-w3", 100, 20)
    with opened(repo) as c:
        stage(c, "opt1", "live")
    decision, record = authorize(remote_registry(repo), "opt1", "opt1-w3", 100, 20, None, 300_000,
                                 tmp_path / "evidence" / "opt1-w3")
    journal, wallet = Journal(tmp_path / "opt1.sqlite"), Wallet(100)
    activate(journal, wallet, decision, 300_000, record)
    record_equity(journal, 300_000, 10)  # 300_000 to 300_180
    yield journal, wallet, record
    journal.close()


def test_a_live_tier_is_tried_from_its_journal_and_the_next_tier_activated_on_the_same_rows(repo, live, tmp_path):
    journal, wallet, record = live
    path = tmp_path / "opt1.json"
    with opened(repo) as c:
        live_trial_start(c, exported(journal, path, 300_200), "opt1-t1", "opt1", "hk-worker", 1, 120, 10, 300_200)
    trial = remote_registry(repo).trials["opt1-t1"]
    assert (trial.run, trial.version, trial.tier, trial.service) == ("opt1", record.live_version, 1, "hk-worker")
    assert (trial.start_ts, trial.baseline_equity, trial.current_capital, trial.max_drawdown) == (300_180, 100.09, 100, 10)
    assert "opt1-live-300000" not in json.dumps(dataclasses.asdict(trial)) and journal.load()["wallet"] not in path.read_text()

    record_equity(journal, 300_200, 30, lambda i: 100.1 + i / 100)  # to 300_780: before the window ends
    with opened(repo) as c:
        report, commit = live_trial_score(c, exported(journal, path, 300_800), "opt1-t1", 300_800, tmp_path / "evidence")
    assert report["status"] == "pending" and commit == ""
    record_equity(journal, 300_800, 160, lambda i: 100.4 + i / 100)  # to 303_980, past the end at 303_780
    with opened(repo) as c:
        report, commit = live_trial_score(c, exported(journal, path, 304_000), "opt1-t1", 304_000, tmp_path / "evidence")
    assert commit and report["status"] == "eligible" and report["last_snapshot_ts"] == 303_780
    assert report["evidence"]["equity_rows"] == len((tmp_path / "evidence" / "opt1-t1" / "equity.jsonl").read_text().splitlines())
    with opened(repo) as c:
        approve(c, "opt1-t1", 250, 40)
    reg = remote_registry(repo)
    assert reg.approvals["opt1-t1"]["tier"] == 2 and reg.approvals["opt1-t1"]["qualified_run"] == "opt1"

    # on the execution host: the journal's own rows must be the ones the registry's report assessed
    rows = list(journal.equity())
    tampered = [dict(r) for r in rows]
    tampered[20]["equity"] += 0.001
    with pytest.raises(ValueError, match="was not computed from this journal's equity"):
        authorize(reg, "opt1", "opt1-t1", 250, 40, journal.load(), 304_100, None, tampered)
    with pytest.raises(ValueError, match="use evidence from their own journal"):
        authorize(reg, "opt1", "opt1-t1", 250, 40, journal.load(), 304_100, tmp_path / "evidence" / "opt1-t1", rows)
    decision, record = authorize(reg, "opt1", "opt1-t1", 250, 40, journal.load(), 304_100, None, rows)
    wallet.balance = units(250)  # funded to the new tier
    state = activate(journal, wallet, decision, 304_100, record)
    assert (state["plan"]["tier"], state["plan"]["capital_limit"], state["funding"]) == (2, 250, units(250))


@pytest.mark.parametrize("now, change, message", [
    (300_400, {}, "export the journal again"),
    (300_200, {"halt": "STOP file"}, "is halted"),
    (300_200, {"plan": {"tier": 2, "capital_limit": 250, "loss_limit": 40}}, "no equity row from opt1's active tier 2"),
    (300_200, {"strategy": {"id": "opt2", "kind": "options", "version": "v"}}, "the journal of opt2, not opt1"),
])
def test_a_live_trial_opens_only_on_a_fresh_running_export_of_that_record(repo, live, tmp_path, now, change, message):
    journal, _, _ = live
    path = exported(journal, tmp_path / "opt1.json", 300_200)
    raw = json.loads(path.read_text())
    raw["state"].update(change)
    path.write_text(json.dumps(raw))
    with opened(repo) as c, pytest.raises(ValueError, match=message):
        live_trial_start(c, path, "opt1-t1", "opt1", "hk-worker", 72, 300, 10, now)


def test_a_live_trial_needs_a_live_record_and_a_drawdown_limit_within_the_tier(repo, live, tmp_path):
    journal, _, _ = live
    path = exported(journal, tmp_path / "opt1.json", 300_200)
    for run, drawdown, message in (("farm2", 10, "farm2 is not a live record"), ("opt1", None, "set --max-drawdown"),
                                   ("opt1", 25, r"no higher than tier 1's \$20 loss limit")):
        with opened(repo) as c, pytest.raises(ValueError, match=message):
            live_trial_start(c, path, "opt1-t1", run, "hk-worker", 72, 300, drawdown, 300_200)


def test_paper_and_live_trials_are_each_scored_only_from_their_own_evidence(repo, live, paper, tmp_path):
    journal, _, _ = live
    status, _ = paper
    path = exported(journal, tmp_path / "opt1.json", 300_200)
    with opened(repo) as c:
        live_trial_start(c, path, "opt1-t1", "opt1", "hk-worker", 1, 120, 10, 300_200)
    with opened(repo) as c, pytest.raises(ValueError, match="observes live tier 1; score it from the journal"):
        trial_score(c, status, "opt1-t1", 304_000, tmp_path / "evidence")
    open_trial_named = {"strategy": "options", "run": "opt1", "version": "v" * 16, "tier": 0, "start_ts": 10_000,
                        "duration_s": 259_200, "baseline_equity": 1000.0, "max_gap_s": 300, "scoring": "equity",
                        "id": "opt1-w4", "service": "paper-trials"}
    with opened(repo) as c:
        c.write("trials/opt1-w4.json", open_trial_named)
        c.commit("open", "trial.start", "opt1-w4")
    with opened(repo) as c, pytest.raises(ValueError, match="observes a paper run"):
        live_trial_score(c, path, "opt1-w4", 304_000, tmp_path / "evidence")


def test_the_owner_promotes_by_hand_one_tier_at_a_time_with_a_reason(repo):
    with opened(repo) as c:
        promote(c, "opt1", 100, 20, "Three good days before the pipeline existed", 2_000_000_000)
    with opened(repo) as c:
        stage(c, "opt1", "live")  # a manual approval lets the record go live
    reg = remote_registry(repo)
    assert reg.approvals["opt1-manual-1"] == {
        "strategy": "options", "qualified_run": "opt1", "qualified_version": reg.record("opt1").version, "tier": 1,
        "capital_limit": 100, "loss_limit": 20, "manual": True, "reason": "Three good days before the pipeline existed",
        "approved_at": 2_000_000_000}
    assert reg.record("opt1").stage == "live" and reg.log[-2]["action"] == "approval.manual"
    with opened(repo) as c, pytest.raises(ValueError, match="a live record's trials observe its journal"):
        trial_start(c, FakeStatus(service_view(reg)), "opt1-w9", "opt1", "paper-trials", 72, "equity", 300, 2_000_000_000)
    for capital, reason, message in ((100, "more", r"tier 2 needs more capital than tier 1's \$100"),
                                     (250, " ", "give the reason")):
        with opened(repo) as c, pytest.raises(ValueError, match=message):
            promote(c, "opt1", capital, 40, reason, 2_000_000_100)
    with opened(repo) as c:
        promote(c, "opt1", 250, 40, "Tier 1 ran well", 2_000_000_100)
    assert remote_registry(repo).approvals["opt1-manual-2"]["tier"] == 2
    with opened(repo) as c, pytest.raises(ValueError, match="farm2 is not a record of a kind that can trade live"):
        promote(c, "farm2", 100, 20, "no live runner", 2_000_000_100)
