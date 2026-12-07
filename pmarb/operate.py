"""Carry out the owner's passkey-signed actions on the execution host, and score trials as their windows end.

The portal's page signs each action with the owner's passkey (pmarb/passkey.py); the portal only relays it. The
worker monitor hands each relayed action to this program, which runs as root through one sudo rule:

    sudo /usr/local/sbin/polytrading-operate run      # one signed action, as JSON on stdin
    sudo /usr/local/sbin/polytrading-operate score    # score every trial whose window has ended

An action must carry the signature of the passkey installed in /var/lib/polytrading-operator/passkey.json (over
SSH, by deploy/hk-worker/azure/worker.py trust-passkey), be less than ten minutes old, and runs at most once:

- promote: record the approval of the strategy's next tier, on its qualifying trial or as the owner's promotion
  without one (with the reason), stage the record live, activate the tier with the signed limits, which allocates
  its capital from the shared wallet's unallocated cash, and start it. A running strategy is stopped for the activation and started again,
  at its old tier if the activation fails.
- resume: remove a pause and start the strategy if it is stopped.
- reactivate: carry the active tier onto the live code deployed here, for the live version signed, when only the
  live modules changed (pmarb.live_options reactivate), and start it. The book, limits and tier stay as they are.
- reconcile: lift a halt on an order whose submission outcome is unknown, when the wallet shows no trace of it
  (pmarb.live_options reconcile); then carry the tier onto the signed live version if the code changed, and start it.
- trial: open a trial of a paper record on paper-trials, or of a live record's running tier on its journal.

Registry changes are pushed with this host's deploy key: like any registry change they are checked whole, logged
and public. Every outcome is written to results.json, which the monitor reports to the portal.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import math
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

from .live_options import PAUSE, UNKNOWN, Journal, export, units
from .passkey import verify
from .pipeline import (LIVE_SERVICE, Checkout, Status, approve, git, live_trial_score, live_trial_start, promote,
                       stage, trial_score, trial_start)
from .registry import NAME, TRADED, Record, Registry, parse
from .source import DEFAULT, open_source

STATE = Path("/var/lib/polytrading-operator")  # root's; passkey.json and results.json are readable by the monitor
LIVE = Path("/var/lib/polytrading/live")
EVIDENCE = Path("/var/lib/polytrading/evidence")
ETC = Path("/etc/polytrading")
WALLET = "live.env"  # in ETC: the session key of the wallet every live strategy shares
PYTHON = "/opt/polytrading/.venv/bin/python"
REMOTE = "git@github.com:YinchuanHe/polymarket-arb.git"
PAPER_SERVICE = "paper-trials"
MAX_AGE = 600  # seconds a signed action stays valid
GRACE = 120  # seconds after a window ends before it is scored, so the poll that closes it is in
KINDS = {"promote": {"tier", "capital", "loss_limit", "basis", "reason"}, "resume": set(),
         "reactivate": {"version"}, "reconcile": {"version"}, "trial": {"hours", "max_drawdown"}}
HEX = re.compile(r"[0-9a-f]{64}")
VERSION = re.compile(r"[0-9a-f]{16}")
NONCE = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEPT = 30  # results kept for the portal


def parse_action(text: str, now: int) -> dict:
    """The signed action's fields, checked. Raises ValueError for anything the portal's page would not send."""
    action = json.loads(text)
    kind = action.get("kind") if isinstance(action, dict) else None
    if kind not in KINDS or set(action) != {"kind", "strategy", "issued_at", "nonce"} | KINDS[kind]:
        raise ValueError("not an operator action")
    if not isinstance(action["strategy"], str) or not NAME.fullmatch(action["strategy"]):
        raise ValueError("the action names no strategy")
    if not isinstance(action["nonce"], str) or not NONCE.fullmatch(action["nonce"]):
        raise ValueError("the action has no nonce")
    issued = action["issued_at"]
    if type(issued) is not int or issued > now + 60:
        raise ValueError("the action is dated in the future")
    if now - issued > MAX_AGE:
        raise ValueError(f"the action was signed {now - issued} s ago; sign it again")

    def amount(name, low=0.0, high=1e6):
        value = action[name]
        if type(value) not in (int, float) or not math.isfinite(value) or not low < value <= high:
            raise ValueError(f"invalid {name.replace('_', ' ')}")
        return float(value)

    if kind == "promote":
        if type(action["tier"]) is not int or not 1 <= action["tier"] <= 100:
            raise ValueError("invalid tier")
        action["capital"] = amount("capital")
        action["loss_limit"] = amount("loss_limit", high=action["capital"])
        if not isinstance(action["basis"], str) or not (action["basis"] == "manual" or NAME.fullmatch(action["basis"])):
            raise ValueError("a promotion rests on a trial or is manual")
        if not isinstance(action["reason"], str) or len(action["reason"]) > 1000:
            raise ValueError("invalid reason")
        if action["basis"] == "manual" and not action["reason"].strip():
            raise ValueError("give the reason for promoting without a trial")
    elif kind == "reactivate":
        if not isinstance(action["version"], str) or not VERSION.fullmatch(action["version"]):
            raise ValueError("invalid live version")
    elif kind == "reconcile":  # the live version to run afterwards: the deployed one, which may be the journal's
        if not isinstance(action["version"], str) or not VERSION.fullmatch(action["version"]):
            raise ValueError("invalid live version")
    elif kind == "trial":
        action["hours"] = amount("hours", 0.99, 720)
        if action["max_drawdown"] is not None:
            action["max_drawdown"] = amount("max_drawdown")
    return action


class Host:
    """This worker's registry clone, journals, wallet and units. Tests replace it with a fake."""

    def __init__(self, state: Path = STATE, live: Path = LIVE, evidence: Path = EVIDENCE, etc: Path = ETC):
        self.state, self.live, self.evidence_root, self.etc = state, live, evidence, etc
        self.private = state / "private"
        self.trials = self.private / "trials"  # the evidence this worker scored, by trial
        self.repo = self.private / "registry"
        self.source = open_source(DEFAULT)

    # what the owner trusts and what has been done
    def passkey(self) -> dict | None:
        path = self.state / "passkey.json"
        return json.loads(path.read_text()) if path.is_file() else None

    def used(self, action_id: str) -> bool:
        path = self.private / "used"
        return path.is_file() and action_id in path.read_text().split()

    def use(self, action_id: str) -> None:
        with (self.private / "used").open("a") as stream:
            stream.write(action_id + "\n")

    def record(self, entry: dict) -> None:
        path = self.state / "results.json"
        kept = json.loads(path.read_text()) if path.is_file() else []
        kept = (kept + [entry])[-KEPT:]
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(kept))
        temporary.chmod(0o644)
        temporary.replace(path)

    def results(self) -> list[dict]:
        path = self.state / "results.json"
        return json.loads(path.read_text()) if path.is_file() else []

    # the registry
    def checkout(self) -> Checkout:
        if not (self.repo / ".git").is_dir():
            self.repo.mkdir(parents=True, exist_ok=True)
            git(self.repo, "init", "--quiet")
            git(self.repo, "remote", "add", "origin", REMOTE)
            git(self.repo, "config", "core.sshCommand",
                f"ssh -i {self.etc / 'registry_deploy_key'} -o IdentitiesOnly=yes -o BatchMode=yes "
                f"-o UserKnownHostsFile={self.etc / 'github_known_hosts'} -o StrictHostKeyChecking=yes")
            git(self.repo, "config", "user.name", "PolyTrading worker")
            git(self.repo, "config", "user.email", "worker@polytrading.invalid")
        git(self.repo, "worktree", "prune")
        return Checkout(self.repo)

    def registry(self) -> Registry:
        return parse(self.source.fetch(self.source.head()))

    def published(self, commit: str, timeout: float = 120) -> None:
        """Wait until GitHub serves commit as the registry's head, which the activation reads."""
        deadline = time.time() + timeout
        while self.source.head() != commit:
            if time.time() > deadline:
                raise ValueError("GitHub did not serve the registry change within two minutes")
            time.sleep(3)

    def status(self) -> Status:
        env = {}
        path = self.etc / "operator.env"
        if path.is_file():
            env = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
        return Status(env.get("STATUS_URL", ""), env.get("STATUS_TOKEN", ""))

    # journals
    def journal_state(self, strategy: str) -> dict | None:
        path = self.live / strategy / "options.sqlite"
        if not path.is_file():
            return None
        with closing(Journal(path, read_only=True)) as journal:
            return journal.load()

    def export(self, strategy: str, now: int) -> Path:
        path = self.live / strategy / "options.sqlite"
        if not path.is_file():
            raise ValueError(f"{strategy} has no live journal on this worker")
        with closing(Journal(path, read_only=True)) as journal:
            data = export(journal, now)
        target = self.private / "exports" / f"{strategy}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(data))
        return target

    def paused(self, strategy: str) -> bool:
        return (self.live / strategy / PAUSE).exists()

    def unpause(self, strategy: str) -> bool:
        path = self.live / strategy / PAUSE
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed

    # the wallet and units
    def has_wallet(self) -> bool:
        return (self.etc / WALLET).is_file()

    @staticmethod
    def unit(strategy: str) -> str:
        return f"polytrading-live@{strategy}.service"

    def running(self, strategy: str) -> bool:
        return subprocess.run(["systemctl", "is-active", "--quiet", self.unit(strategy)]).returncode == 0

    def start(self, strategy: str) -> None:
        # a unit that stopped restarting has reached its start limit, which would refuse this start too
        subprocess.run(["systemctl", "reset-failed", self.unit(strategy)], capture_output=True, timeout=60)
        subprocess.run(["systemctl", "start", self.unit(strategy)], check=True, capture_output=True, timeout=120)
        time.sleep(8)
        if not self.running(strategy):
            tail = subprocess.run(["journalctl", "-u", self.unit(strategy), "-n", "3", "--no-pager", "-o", "cat"],
                                  capture_output=True, text=True).stdout.strip().replace("\n", " · ")
            raise ValueError(f"{strategy} stopped right after starting: {tail[-300:]}")

    def stop(self, strategy: str) -> None:
        subprocess.run(["systemctl", "stop", self.unit(strategy)], check=True, capture_output=True, timeout=120)

    def activate(self, strategy: str, name: str, capital: float, loss_limit: float, folder: Path | None,
                 manual: bool) -> None:
        """Run pmarb.live_options activate as the strategy, with the wallet, as worker.py activate does over SSH."""
        flags = ["--manual"] if manual else []
        if folder is not None:
            target = self.evidence_root / name
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(folder, target)
            owner = pwd.getpwnam("polytrading")
            for path in (target, *target.iterdir()):
                os.chown(path, owner.pw_uid, owner.pw_gid)
            flags += ["--evidence", str(target)]
        done = subprocess.run(
            ["systemd-run", "--quiet", "--pipe", "--wait", "--collect", f"--unit=polytrading-activate-{strategy}",
             "-p", "User=polytrading", "-p", "WorkingDirectory=/opt/polytrading",
             "-p", f"EnvironmentFile={self.etc / WALLET}",
             "-E", "PMARB_EXECUTION_COUNTRY=HK", "-E", "PMARB_LIVE=yes", PYTHON, "-m", "pmarb.live_options",
             "--root", str(self.live), "activate", strategy, name, "--capital", repr(capital),
             "--loss-limit", repr(loss_limit), *flags],
            capture_output=True, text=True, timeout=300)
        if done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise ValueError(lines[-1] if lines else f"the activation exited {done.returncode}")

    def reconcile(self, strategy: str) -> None:
        """Run pmarb.live_options reconcile as the strategy, with the wallet, whose balances it reads."""
        done = subprocess.run(
            ["systemd-run", "--quiet", "--pipe", "--wait", "--collect", f"--unit=polytrading-reconcile-{strategy}",
             "-p", "User=polytrading", "-p", "WorkingDirectory=/opt/polytrading",
             "-p", f"EnvironmentFile={self.etc / WALLET}",
             "-E", "PMARB_EXECUTION_COUNTRY=HK", "-E", "PMARB_LIVE=yes", PYTHON, "-m", "pmarb.live_options",
             "--root", str(self.live), "reconcile", strategy],
            capture_output=True, text=True, timeout=300)
        if done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise ValueError(lines[-1] if lines else f"the reconciliation exited {done.returncode}")

    def reactivate(self, strategy: str, version: str) -> None:
        """Run pmarb.live_options reactivate as the strategy. It changes only the journal, so it needs no wallet."""
        done = subprocess.run(
            ["systemd-run", "--quiet", "--pipe", "--wait", "--collect", f"--unit=polytrading-reactivate-{strategy}",
             "-p", "User=polytrading", "-p", "WorkingDirectory=/opt/polytrading", PYTHON, "-m", "pmarb.live_options",
             "--root", str(self.live), "reactivate", strategy, version],
            capture_output=True, text=True, timeout=300)
        if done.returncode:
            lines = (done.stderr or done.stdout).strip().splitlines()
            raise ValueError(lines[-1] if lines else f"the re-activation exited {done.returncode}")


def approval_for(checkout: Checkout, registry: Registry, record: Record, action: dict, now: int) -> tuple[str, str]:
    """The registry approval of the promoted tier: recorded now unless an earlier try already did, with the same
    limits. Returns its name and the pushed commit ("" when nothing was pushed)."""
    tier, capital, loss_limit, basis = action["tier"], action["capital"], action["loss_limit"], action["basis"]
    mine = {name: a for name, a in registry.approvals.items() if a["qualified_run"] == record.id}
    name = f"{record.id}-manual-{tier}" if basis == "manual" else basis
    if basis != "manual":
        trial = registry.trials.get(basis)
        if trial is None or trial.run != record.id or trial.tier != tier - 1:
            raise ValueError(f"trial {basis} does not qualify {record.id} for tier {tier}")
    existing = mine.get(name)
    if existing is not None:
        if (units(existing["capital_limit"]), units(existing["loss_limit"])) != (units(capital), units(loss_limit)):
            raise ValueError(f"the registry already approves tier {tier} as {name}, with ${existing['capital_limit']:g} "
                             f"capital and a ${existing['loss_limit']:g} loss limit")
        return name, ""
    other = next((n for n, a in mine.items() if a["tier"] >= tier), None)
    if other:
        raise ValueError(f"the registry already approves tier {mine[other]['tier']} of {record.id} as {other}")
    if basis == "manual":
        return name, promote(checkout, record.id, capital, loss_limit, action["reason"], now)
    return name, approve(checkout, basis, capital, loss_limit)


def do_promote(host: Host, action: dict, now: int) -> str:
    strategy, tier = action["strategy"], action["tier"]
    current = host.journal_state(strategy)
    active = current["plan"]["tier"] if current else 0
    if tier != active + 1:
        raise ValueError(f"{strategy} runs tier {active}, so it can be promoted to tier {active + 1}, not {tier}")
    if not host.has_wallet():
        raise ValueError(f"this worker has no wallet: install its session key in /etc/polytrading/{WALLET}")
    pushed = ""
    with host.checkout() as checkout:
        registry = checkout.registry()
        record = registry.record(strategy)
        if record is None or record.id != strategy:
            raise ValueError(f"the registry has no strategy {strategy}")
        if record.stage not in TRADED or record.live_version is None:
            raise ValueError(f"{strategy} is a {record.stage} {record.kind} record, which cannot trade live")
        folder = None
        trial = registry.trials.get(action["basis"])
        if trial is not None and trial.id not in registry.approvals:
            report = registry.reports.get(trial.id)
            if report is None:
                raise ValueError(f"trial {trial.id} has no recorded report")
            if report["status"] != "eligible":
                raise ValueError(f"trial {trial.id} did not qualify: {report['status']}")
        if trial is not None and trial.tier == 0:  # a first tier rests on the paper trial's evidence
            folder = host.trials / trial.id
            if not (folder / "status.json").is_file():
                raise ValueError(f"this worker did not score {trial.id}, so it holds no evidence for it; "
                                 "promote without a trial instead")
        name, pushed = approval_for(checkout, registry, record, action, now)
        if checkout.registry().record(strategy).stage != "live":
            pushed = stage(checkout, strategy, "live")
    if pushed:
        host.published(pushed)
    was_running = host.running(strategy)
    host.stop(strategy)  # also cancels a restart systemd has scheduled after a runner exited
    try:
        host.activate(strategy, name, action["capital"], action["loss_limit"], folder, action["basis"] == "manual")
    except Exception as error:
        if was_running:
            host.start(strategy)
        raise ValueError(f"the activation failed: {error}" + (f"; tier {active} trades on" if was_running else "")) from None
    host.start(strategy)
    paused = " It is paused: resume it to trade." if host.paused(strategy) else ""
    return f"Tier {tier} is live with ${action['capital']:g} capital and a ${action['loss_limit']:g} loss limit.{paused}"


def do_resume(host: Host, action: dict, now: int) -> str:
    strategy = action["strategy"]
    state = host.journal_state(strategy)
    if state is None:
        raise ValueError(f"{strategy} has no live journal on this worker")
    if state["halt"]:
        raise ValueError(f"{strategy} halted ({state['halt']}); resuming does not undo a halt")
    was_paused = host.unpause(strategy)
    if not host.running(strategy):
        host.start(strategy)
        return "Resumed and started." if was_paused else "Started."
    return "Resumed." if was_paused else "It was not paused."


def do_reactivate(host: Host, action: dict, now: int) -> str:
    strategy, version = action["strategy"], action["version"]
    state = host.journal_state(strategy)
    if state is None:
        raise ValueError(f"{strategy} has no live journal on this worker")
    if state["halt"]:
        raise ValueError(f"{strategy} halted ({state['halt']}); re-activating does not undo a halt")
    was_running = host.running(strategy)
    host.stop(strategy)  # also cancels a restart systemd has scheduled
    try:
        host.reactivate(strategy, version)
    except Exception as error:
        if was_running:
            host.start(strategy)
        raise ValueError(f"the re-activation failed: {error}") from None
    host.start(strategy)
    paused = " It is paused: resume it to trade." if host.paused(strategy) else ""
    return f"Tier {state['plan']['tier']} runs on live version {version}.{paused}"


def do_reconcile(host: Host, action: dict, now: int) -> str:
    strategy, version = action["strategy"], action["version"]
    state = host.journal_state(strategy)
    if state is None:
        raise ValueError(f"{strategy} has no live journal on this worker")
    if state["halt"] != UNKNOWN:
        raise ValueError(f"{strategy} is not halted on an order whose outcome is unknown")
    host.stop(strategy)  # a halted runner exits at once; this also cancels a restart systemd has scheduled
    host.reconcile(strategy)
    done = "Reconciled: the wallet shows no trace of the order, so it was not filled."
    if state["code"] != version:
        try:
            host.reactivate(strategy, version)
        except Exception as error:
            raise ValueError(f"{done} The re-activation failed: {error}") from None
        done += f" Tier {state['plan']['tier']} runs on live version {version}."
    host.start(strategy)
    paused = " It is paused: resume it to trade." if host.paused(strategy) else ""
    return done + paused


def next_trial_id(registry: Registry, record: str) -> str:
    numbers = [int(m.group(1)) for t in registry.trials for m in [re.fullmatch(rf"{re.escape(record)}-w(\d+)", t)] if m]
    return f"{record}-w{max(numbers, default=0) + 1}"


def do_trial(host: Host, action: dict, now: int) -> str:
    strategy, hours = action["strategy"], action["hours"]
    live = host.journal_state(strategy) is not None
    with host.checkout() as checkout:
        registry = checkout.registry()
        record = registry.record(strategy)
        if record is None or record.id != strategy:
            raise ValueError(f"the registry has no strategy {strategy}")
        trial_id = next_trial_id(registry, record.id)
        if live:
            live_trial_start(checkout, host.export(strategy, now), trial_id, record.id, LIVE_SERVICE, hours, 300,
                             action["max_drawdown"], now)
        else:
            if action["max_drawdown"] is not None:
                raise ValueError(f"{strategy} trades on paper; a drawdown limit is for a live tier's trial")
            trial_start(checkout, host.status(), trial_id, record.id, PAPER_SERVICE, hours, "opened_in_window", 300, now)
    return f"Trial {trial_id} opened for {hours:g} hours."


HANDLERS = {"promote": do_promote, "resume": do_resume, "reactivate": do_reactivate, "reconcile": do_reconcile,
            "trial": do_trial}


def result(action_id: str, kind: str, subject: str, status: str, detail: str, now: int) -> dict:
    return {"id": action_id, "kind": kind, "subject": subject, "status": status, "detail": detail[:400], "at": now}


def run(host: Host, raw: bytes, now: int) -> dict | None:
    """Check and carry out one relayed action. Returns its result, or None if it was handled before."""
    request = json.loads(raw)
    text, assertion = request["action"], request["assertion"]
    if not isinstance(text, str) or len(text) > 4000:
        raise ValueError("not an operator action")
    action_id = hashlib.sha256(text.encode()).hexdigest()
    if host.used(action_id):
        return None
    host.use(action_id)  # a signature works once, whatever happens next
    try:
        loose = json.loads(text)
        kind = loose.get("kind") if loose.get("kind") in KINDS else "promote"
        subject = loose.get("strategy") if isinstance(loose.get("strategy"), str) and NAME.fullmatch(loose["strategy"]) else "-"
    except (ValueError, AttributeError):
        kind, subject = "promote", "-"
    try:
        passkey = host.passkey()
        if passkey is None:
            raise ValueError("no passkey is installed on the worker")
        verify(passkey, text, assertion)
        action = parse_action(text, now)
        entry = result(action_id, kind, subject, "done", HANDLERS[kind](host, action, now), int(time.time()))
    except Exception as error:  # every failure is reported to the portal; nothing is retried without a new signature
        entry = result(action_id, kind, subject, "failed", str(error) or type(error).__name__, int(time.time()))
    host.record(entry)
    return entry


def score_due(host: Host, now: int) -> list[dict]:
    """Score each trial whose window ended more than two minutes ago and has no report, keeping its evidence."""
    registry = host.registry()
    entries = []
    for trial in sorted(registry.trials.values(), key=lambda t: t.end_ts):
        if trial.id in registry.reports or now < trial.end_ts + GRACE:
            continue
        try:
            with host.checkout() as checkout:
                if trial.tier:
                    if trial.service != LIVE_SERVICE:
                        raise ValueError(f"it observes {trial.service}, whose journal this worker does not hold")
                    report, _ = live_trial_score(checkout, host.export(trial.run, now), trial.id, now, host.trials)
                else:
                    if trial.service != PAPER_SERVICE:
                        raise ValueError(f"it observes {trial.service}, which this worker does not read")
                    report, _ = trial_score(checkout, host.status(), trial.id, now, host.trials)
            if report["status"] == "pending":
                continue
            pnl = (report.get("opened_in_window") or {}).get("pnl", report["net_pnl"])
            detail = f"{report['status'].capitalize()}: P&L {pnl:+.2f}, max drawdown {report['max_drawdown']:.2f}"
            entry = result("", "score", trial.id, "done", detail + "".join(f"; {r}" for r in report["reasons"]), now)
        except Exception as error:  # reported, and tried again at the next round
            entry = result("", "score", trial.id, "failed", f"Could not score: {error}", now)
        last = next((r for r in reversed(host.results()) if r["kind"] == "score" and r["subject"] == trial.id), None)
        if last and (last["status"], last["detail"]) == (entry["status"], entry["detail"]):
            continue  # the same failure again: already reported
        entry["id"] = hashlib.sha256(f"score {trial.id} {now}".encode()).hexdigest()
        host.record(entry)
        entries.append(entry)
    return entries


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("run", "score"))
    args = parser.parse_args()
    host = Host()
    host.private.mkdir(parents=True, exist_ok=True)
    host.private.chmod(0o700)
    with (host.private / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if args.command == "run":
                entry = run(host, sys.stdin.buffer.read(65_536), int(time.time()))
                print(json.dumps(entry or {"handled": "before"}), flush=True)
            else:
                for entry in score_due(host, int(time.time())):
                    print(json.dumps(entry), flush=True)
        except (OSError, ValueError, KeyError, TypeError) as error:
            parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
