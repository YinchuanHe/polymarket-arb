"""The owner's passkey-signed actions are checked and carried out on the worker, and ended trials are scored there."""

import hashlib
import json
import re
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

from pmarb import operate
from pmarb.live_options import UNKNOWN
from pmarb.operate import Host, parse_action, run, score_due
from pmarb.passkey import encode, fingerprint, verify
from pmarb.pipeline import Checkout
from pmarb.worker_monitor import Operator, operator_state
from test_pipeline import FakeStatus, open_trial, opened, paper, remote_registry, repo, service_view  # noqa: F401

NOW = 2_000_000_000
KEY = ECC.generate(curve="P-256")
PASSKEY = {"credential_id": encode(b"owner-credential-0001"), "public_key": encode(KEY.public_key().export_key(format="DER")),
           "rp_id": "portal.example", "origin": "https://portal.example"}


def sign(text, key=KEY, origin="https://portal.example", rp="portal.example", flags=0x05, kind="webauthn.get",
         challenge=None, credential=PASSKEY["credential_id"]):
    """What a browser returns when the passkey signs text on the portal's page."""
    client = json.dumps({"type": kind, "challenge": challenge or encode(hashlib.sha256(text.encode()).digest()),
                         "origin": origin}).encode()
    authenticator = hashlib.sha256(rp.encode()).digest() + bytes([flags]) + (0).to_bytes(4, "big")
    signature = DSS.new(key, "fips-186-3", encoding="der").sign(SHA256.new(authenticator + hashlib.sha256(client).digest()))
    return {"credential_id": credential, "authenticator_data": encode(authenticator), "client_data": encode(client),
            "signature": encode(signature)}


def action(kind="promote", issued_at=NOW, nonce="n" * 24, **fields):
    defaults = {"promote": {"tier": 1, "capital": 100, "loss_limit": 20, "basis": "manual", "reason": "Three good days"},
                "resume": {}, "reactivate": {"version": "b" * 16}, "reconcile": {"version": "b" * 16},
                "trial": {"hours": 72, "max_drawdown": None}}[kind]
    return json.dumps({"kind": kind, "strategy": "opt1", **defaults, **fields, "issued_at": issued_at, "nonce": nonce})


def test_only_the_trusted_passkeys_signature_of_that_exact_action_on_the_portal_is_accepted():
    text = action()
    verify(PASSKEY, text, sign(text))
    other = ECC.generate(curve="P-256")
    for assertion, message in (
        (sign(action(capital=1000)), "different action"),
        (sign(text, origin="https://elsewhere.example"), "page other than the portal"),
        (sign(text, rp="elsewhere.example"), "another site"),
        (sign(text, flags=0x01), "did not verify the owner"),
        (sign(text, kind="webauthn.create"), "not a WebAuthn signature"),
        (sign(text, key=other), "does not match the trusted passkey"),
        (sign(text, credential=encode(b"someone-elses-key-01")), "does not trust"),
        ({"signature": "x"}, "incomplete"),
    ):
        with pytest.raises(ValueError, match=message):
            verify(PASSKEY, text, assertion)
    assert len(fingerprint(PASSKEY["public_key"])) == 16


@pytest.mark.parametrize("text, message", [
    (action(issued_at=NOW - 601), "signed 601 s ago"),
    (action(issued_at=NOW + 61), "dated in the future"),
    (action(reason=" "), "give the reason"),
    (action(loss_limit=101), "invalid loss limit"),
    (action(capital=0), "invalid capital"),
    (action(tier=0), "invalid tier"),
    (action(basis="../x"), "rests on a trial or is manual"),
    (action(strategy="../opt1"), "names no strategy"),
    (action(nonce="short"), "no nonce"),
    (action(extra=1), "not an operator action"),
    (action("trial", hours=0.5), "invalid hours"),
    (action("reactivate", version="B" * 16), "invalid live version"),
    (action("reactivate", version=None), "invalid live version"),
    (json.dumps(["promote"]), "not an operator action"),
])
def test_actions_are_checked_before_anything_is_done(text, message):
    with pytest.raises(ValueError, match=message):
        parse_action(text, NOW)
    assert parse_action(action(), NOW)["capital"] == 100.0


class FakeHost(Host):
    """The worker with a local registry remote, and units, activations and the paper service recorded, not run."""

    def __init__(self, tmp_path, clone, states=None):
        super().__init__(state=tmp_path / "operator", live=tmp_path / "live", evidence=tmp_path / "evidence",
                         etc=tmp_path / "etc")
        self.private.mkdir(parents=True)
        self.etc.mkdir()
        (self.state / "passkey.json").write_text(json.dumps(PASSKEY))
        (self.etc / "live.env").write_text("POLYMARKET_PRIVATE_KEY=redacted\n")
        self.clone, self.states, self.units, self.calls, self.view = clone, dict(states or {}), set(), [], None
        self.refuse = self.refuse_reconcile = ""

    def checkout(self):
        return Checkout(self.clone, clock=lambda: NOW)

    def registry(self):
        return remote_registry(self.clone)

    def published(self, commit, timeout=0):
        subprocess.run(["git", "fetch", "--quiet"], cwd=self.clone, check=True)
        heads = subprocess.run(["git", "rev-parse", "origin/registry"], cwd=self.clone, capture_output=True, text=True)
        assert heads.stdout.strip() == commit  # the activation reads exactly what was pushed
        self.calls.append(("published",))

    def status(self):
        return self.view

    def journal_state(self, strategy):
        return self.states.get(strategy)

    def running(self, strategy):
        return strategy in self.units

    def start(self, strategy):
        self.calls.append(("start", strategy))
        self.units.add(strategy)

    def stop(self, strategy):
        self.calls.append(("stop", strategy))
        self.units.discard(strategy)

    def reconcile(self, strategy):
        self.calls.append(("reconcile", strategy))
        if self.refuse_reconcile:
            raise ValueError(self.refuse_reconcile)
        self.states[strategy] = {**self.states[strategy], "halt": ""}

    def reactivate(self, strategy, version):
        self.calls.append(("reactivate", strategy, version))
        if self.refuse:
            raise ValueError(self.refuse)
        self.states[strategy] = {**self.states[strategy], "code": version}

    def activate(self, strategy, name, capital, loss_limit, folder, manual):
        self.calls.append(("activate", strategy, name, capital, loss_limit, folder, manual))
        approval = remote_registry(self.clone).approvals[name]
        self.states[strategy] = {"plan": {"tier": approval["tier"]}, "halt": ""}


def send(host, text, now=NOW, assertion=None):
    return run(host, json.dumps({"action": text, "assertion": assertion or sign(text)}).encode(), now)


def test_a_signed_manual_promotion_is_recorded_staged_activated_and_started_once(tmp_path, repo):
    host = FakeHost(tmp_path, repo)
    text = action(reason="Three good days before the pipeline existed")
    entry = send(host, text)
    assert entry["status"] == "done", entry["detail"]
    assert entry == {"id": hashlib.sha256(text.encode()).hexdigest(), "kind": "promote", "subject": "opt1", "status": "done",
                     "detail": "Tier 1 is live with $100 capital and a $20 loss limit.", "at": entry["at"]}
    reg = remote_registry(repo)
    assert reg.approvals["opt1-manual-1"]["reason"] == "Three good days before the pipeline existed"
    assert reg.record("opt1").stage == "live" and [e["action"] for e in reg.log[-2:]] == ["approval.manual", "record.stage"]
    assert (host.etc / "live.env").is_file()  # the wallet every strategy shares stays where it is
    assert host.calls == [("published",), ("stop", "opt1"),  # a no-op, or it cancels a restart systemd scheduled
                          ("activate", "opt1", "opt1-manual-1", 100.0, 20.0, None, True), ("start", "opt1")]
    assert send(host, text) is None  # the same signature never acts twice
    assert operator_state(host.state)["results"] == [entry] and operator_state(host.state)["passkey"] == {
        "credential_id": PASSKEY["credential_id"]}

    again = send(host, action(nonce="m" * 24))  # a new signature for tier 1 again
    assert again["status"] == "failed" and "runs tier 1, so it can be promoted to tier 2, not 1" in again["detail"]
    tier2 = send(host, action(nonce="k" * 24, tier=2, capital=250, loss_limit=40, reason="Tier 1 ran well"))
    assert tier2["status"] == "done", tier2["detail"]
    assert host.calls[-3:] == [("stop", "opt1"), ("activate", "opt1", "opt1-manual-2", 250.0, 40.0, None, True),
                               ("start", "opt1")]


def test_a_failed_activation_restarts_the_running_tier_and_a_retry_reuses_the_approval(tmp_path, repo):
    host = FakeHost(tmp_path, repo)
    assert send(host, action())["status"] == "done"
    activate = host.activate
    host.activate = lambda *args: (_ for _ in ()).throw(ValueError("wallet funding is outside the approved limits"))
    failed = send(host, action(nonce="p" * 24, tier=2, capital=250, loss_limit=40))
    assert failed["detail"] == "the activation failed: wallet funding is outside the approved limits; tier 1 trades on"
    assert host.calls[-2:] == [("stop", "opt1"), ("start", "opt1")] and "opt1-manual-2" in remote_registry(repo).approvals
    host.activate = activate
    changed = send(host, action(nonce="q" * 24, tier=2, capital=300, loss_limit=40))
    assert "already approves tier 2 as opt1-manual-2, with $250 capital" in changed["detail"]
    assert send(host, action(nonce="r" * 24, tier=2, capital=250, loss_limit=40))["status"] == "done"
    assert sum(1 for e in remote_registry(repo).log if e["action"] == "approval.manual") == 2



def test_a_runner_that_exits_on_an_error_is_restarted_and_the_owners_start_is_never_refused(tmp_path, monkeypatch):
    unit = (Path(__file__).parents[1] / "deploy/hk-worker/polytrading-live@.service").read_text()
    sections = dict(re.findall(r"\[(\w+)\]\n(.*?)(?=\n\[|\Z)", unit, re.S))
    assert "Restart=on-failure" in sections["Service"].split() and "RestartSec=60" in sections["Service"].split()
    assert {"StartLimitIntervalSec=3600", "StartLimitBurst=10"} <= set(sections["Unit"].split())
    commands = []
    monkeypatch.setattr("pmarb.operate.subprocess.run", lambda args, **kw: commands.append(args) or Mock(returncode=0))
    monkeypatch.setattr("pmarb.operate.time.sleep", lambda s: None)
    Host(state=tmp_path, live=tmp_path, evidence=tmp_path, etc=tmp_path).start("opt1")
    assert commands[:2] == [["systemctl", "reset-failed", "polytrading-live@opt1.service"],  # clears the start limit
                            ["systemctl", "start", "polytrading-live@opt1.service"]]


def test_reactivate_carries_the_tier_onto_new_live_code_and_starts_it_and_never_lifts_a_halt(tmp_path, repo):
    host = FakeHost(tmp_path, repo, {"opt1": {"plan": {"tier": 1}, "halt": "", "code": "a" * 16}})
    host.units.add("opt1")  # the runner from before the deploy still trades on the old code
    entry = send(host, action("reactivate"))
    assert entry["status"] == "done" and entry["detail"] == "Tier 1 runs on live version bbbbbbbbbbbbbbbb."
    assert host.calls == [("stop", "opt1"), ("reactivate", "opt1", "b" * 16), ("start", "opt1")]
    host.refuse = "opt1 already runs live version bbbbbbbbbbbbbbbb"
    failed = send(host, action("reactivate", nonce="w" * 24))
    assert failed["detail"] == "the re-activation failed: opt1 already runs live version bbbbbbbbbbbbbbbb"
    assert host.calls[-2:] == [("reactivate", "opt1", "b" * 16), ("start", "opt1")]  # it trades on as before
    host.states["opt1"]["halt"] = "loss limit reached"
    halted = send(host, action("reactivate", nonce="x" * 24))
    assert "re-activating does not undo a halt" in halted["detail"] and host.calls[-1] == ("start", "opt1")
    assert "no live journal" in send(host, action("reactivate", strategy="opt2", nonce="y" * 24))["detail"]


def test_reconcile_lifts_an_unknown_outcome_halt_carries_the_tier_onto_the_signed_code_and_starts_it(tmp_path, repo):
    host = FakeHost(tmp_path, repo, {"opt1": {"plan": {"tier": 1}, "halt": UNKNOWN, "code": "a" * 16}})
    host.refuse_reconcile = "the wallet changed since the order (cash -$1.00, 10 shares), so it stays halted"
    kept = send(host, action("reconcile"))
    assert kept["status"] == "failed" and "stays halted" in kept["detail"] and ("start", "opt1") not in host.calls
    host.refuse_reconcile = ""
    entry = send(host, action("reconcile", nonce="z" * 24))
    assert entry["detail"] == ("Reconciled: the wallet shows no trace of the order, so it was not filled. "
                               "Tier 1 runs on live version bbbbbbbbbbbbbbbb.")
    assert host.calls[-4:] == [("stop", "opt1"), ("reconcile", "opt1"), ("reactivate", "opt1", "b" * 16), ("start", "opt1")]
    host.states["opt1"]["halt"] = "loss limit reached"
    refused = send(host, action("reconcile", nonce="q" * 24))
    assert refused["detail"] == "opt1 is not halted on an order whose outcome is unknown"

@pytest.mark.parametrize("change, message", [
    ({"assertion": "other key"}, "does not match the trusted passkey"),
    ({"issued_at": NOW - 900}, "sign it again"),
    ({"strategy": "farm2"}, "cannot trade live"),
    ({"strategy": "run2"}, "retired"),
    ({"basis": "opt1-w2"}, "has no recorded report"),
])
def test_refused_actions_are_reported_and_change_nothing(tmp_path, repo, change, message):
    host = FakeHost(tmp_path, repo)
    fields = {k: v for k, v in change.items() if k != "assertion"}
    text = action(**fields)
    assertion = sign(text, key=ECC.generate(curve="P-256")) if "assertion" in change else None
    head = remote_registry(repo).commit
    entry = send(host, text, assertion=assertion)
    assert entry["status"] == "failed" and message in entry["detail"]
    assert remote_registry(repo).commit == head and host.calls == [] and (host.etc / "live.env").exists()


def test_without_a_wallet_a_promotion_changes_nothing(tmp_path, repo):
    host = FakeHost(tmp_path, repo)
    (host.etc / "live.env").unlink()
    head = remote_registry(repo).commit
    entry = send(host, action())
    assert entry["detail"] == "this worker has no wallet: install its session key in /etc/polytrading/live.env"
    assert remote_registry(repo).commit == head and host.calls == []


def test_without_an_installed_passkey_nothing_is_accepted(tmp_path, repo):
    host = FakeHost(tmp_path, repo)
    (host.state / "passkey.json").unlink()
    assert send(host, action())["detail"] == "no passkey is installed on the worker"


def test_a_promotion_on_a_trial_uses_the_evidence_this_worker_scored(tmp_path, repo, paper):
    status, opt1 = paper
    open_trial(repo, opt1)
    host = FakeHost(tmp_path, repo)
    host.view = status
    head = remote_registry(repo).commit
    text = action(basis="opt1-w3", reason="", issued_at=300_000)
    assert send(host, text, now=300_000)["detail"] == "trial opt1-w3 has no recorded report"
    assert [e["subject"] for e in score_due(host, 300_000)] == ["opt1-w3"]
    assert remote_registry(repo).reports["opt1-w3"]["status"] == "eligible"
    assert (host.trials / "opt1-w3" / "status.json").is_file()
    head = remote_registry(repo).commit
    (host.trials / "opt1-w3").rename(tmp_path / "scored-elsewhere")
    assert "holds no evidence for it" in send(host, action(basis="opt1-w3", reason="", issued_at=300_000, nonce="s" * 24),
                                              now=300_000)["detail"]
    assert remote_registry(repo).commit == head  # nothing was recorded
    (tmp_path / "scored-elsewhere").rename(host.trials / "opt1-w3")
    entry = send(host, action(basis="opt1-w3", reason="", issued_at=300_000, nonce="t" * 24), now=300_000)
    assert entry["status"] == "done", entry["detail"]
    assert host.calls[-2:] == [("activate", "opt1", "opt1-w3", 100.0, 20.0, host.trials / "opt1-w3", False),
                               ("start", "opt1")]
    assert remote_registry(repo).approvals["opt1-w3"]["tier"] == 1


def test_ended_trials_are_scored_once_and_a_repeated_failure_is_reported_once(tmp_path, repo, paper):
    status, opt1 = paper
    open_trial(repo, opt1)
    host = FakeHost(tmp_path, repo)
    assert score_due(host, 10_000 + 259_200 + 119) == []  # inside the grace period
    host.view = None  # the paper service's token is missing
    first = score_due(host, 300_000)
    assert first[0]["status"] == "failed" and score_due(host, 300_300) == []
    host.view = status
    scored = score_due(host, 300_600)
    assert scored[0]["detail"] == "Eligible: P&L +1.00, max drawdown 0.00" and score_due(host, 300_900) == []


def test_a_trial_opens_on_the_paper_service_and_resume_lifts_a_pause(tmp_path, repo):
    host = FakeHost(tmp_path, repo)
    host.view = FakeStatus(service_view(remote_registry(repo), ts=NOW - 10))
    entry = send(host, action("trial"))
    assert entry["detail"] == "Trial opt1-w3 opened for 72 hours."  # after the fixture's opt1-w2
    assert remote_registry(repo).trials["opt1-w3"].service == "paper-trials"
    assert send(host, action("resume", nonce="u" * 24))["detail"] == "opt1 has no live journal on this worker"
    host.states["opt1"] = {"plan": {"tier": 1}, "halt": ""}
    (host.live / "opt1").mkdir(parents=True)
    (host.live / "opt1" / "PAUSE").write_text("{}")
    assert send(host, action("resume", nonce="v" * 24))["detail"] == "Resumed and started."
    assert not (host.live / "opt1" / "PAUSE").exists() and host.calls[-1] == ("start", "opt1")
    host.states["opt1"]["halt"] = "loss limit"
    assert "resuming does not undo a halt" in send(host, action("resume", nonce="w" * 24))["detail"]


def test_the_monitor_hands_each_action_to_the_helper_once_and_scores_every_five_minutes(tmp_path):
    started = []

    class Job:
        def __init__(self, args, stdin):
            self.args, self.done, self.stdin = args, False, self
            self.written = b""
            started.append(self)

        def write(self, data):
            self.written += data

        def close(self):
            pass

        def poll(self):
            return 0 if self.done else None

    clock = [1000]
    monitor = Operator(tmp_path, command=("helper",), popen=Job, clock=lambda: clock[0])
    item = {"id": "a" * 64, "action": action(), "assertion": {"signature": "x"}}
    assert monitor.step([item]) == "a" * 64 and started[0].args == ["helper", "run"]
    assert json.loads(started[0].written) == {"action": item["action"], "assertion": item["assertion"]}
    assert monitor.step([item]) is None  # one job at a time
    started[0].done = True
    assert monitor.step([item, {"id": "../x"}]) == "score" and started[1].args == ["helper", "score"]
    started[1].done = True
    clock[0] += 299
    assert monitor.step([item]) is None  # handed over already, and scoring is not due
    (tmp_path / "results.json").write_text(json.dumps([{"id": "b" * 64, "kind": "promote", "subject": "opt1",
                                                        "status": "done", "detail": "", "at": 1}]))
    assert monitor.step([{"id": "b" * 64}]) is None  # the helper reported it
    clock[0] += 1
    assert monitor.step([]) == "score"
