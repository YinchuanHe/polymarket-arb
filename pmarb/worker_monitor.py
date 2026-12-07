"""Publish options worker health and journal summaries to the Railway portal, and act on what the portal relays.

The portal answers each heartbeat with the strategies its operator asked to pause, and with the owner's
passkey-signed actions. The monitor writes the pauses' PAUSE files (pmarb/live_options.py), which make the
runners settle what they sent and send nothing new; it never removes one. It hands each signed action to the
operator helper (pmarb/operate.py), which runs as root, checks the signature itself and carries the action out,
and every five minutes asks it to score the trials whose windows have ended. The heartbeat reports the installed
passkey and the helper's results.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from portal.sources import Sources
from portal.telemetry import PATH

from .live_options import JOURNAL, PAUSE, UNKNOWN, Journal, pause_mark, write_pause
from .orders import direct_options_eligibility
from .registry import NAME, Record

OPERATOR = Path("/var/lib/polytrading-operator")  # the helper's state; passkey.json and results.json are readable
HELPER = ("sudo", "-n", "/usr/local/sbin/polytrading-operate")
HEX = re.compile(r"[0-9a-f]{64}")
CREDENTIAL = re.compile(r"[A-Za-z0-9_-]{16,1400}")


def preflight(country: str) -> dict:
    try:
        return direct_options_eligibility(country)
    except (ValueError, requests.RequestException):
        return {"status": "unavailable", "country": None}


def unit_running(strategy: str) -> bool | None:
    """Whether systemd has the strategy's runner up; None if systemd cannot say."""
    try:
        state = subprocess.run(["systemctl", "is-active", f"polytrading-live@{strategy}.service"],
                               capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return state in {"active", "activating", "reloading"} if state else None


def offers(path: Path) -> tuple[str | None, str | None]:
    """What the owner can sign for the journal's strategy: the live version this host's code would run it at, when
    its tier can be re-activated onto it (only the live modules changed since activation), and the live version to
    reconcile onto when it halted on an order whose outcome is unknown. None for either otherwise."""
    try:
        journal = Journal(path, read_only=True)
        try:
            state = journal.load()
        finally:
            journal.close()
        pin = state["strategy"]
        record = Record(pin["id"], pin["kind"], "live", pin["params"])
        live = record.live_version
        same = bool(live) and record.version == pin["version"]
        unknown = state["halt"] == UNKNOWN and bool(state["pending"]) and state["pending"].get("receipt") is None
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError):
        return None, None
    return (live if same and live != state["code"] else None), (live if same and unknown else None)


def operator_state(directory: Path) -> dict:
    """The passkey the helper trusts (its credential id only) and its latest results, as the portal shows them."""
    try:
        passkey = json.loads((directory / "passkey.json").read_text())
        passkey = {"credential_id": passkey["credential_id"]} if CREDENTIAL.fullmatch(passkey["credential_id"]) else None
    except (OSError, ValueError, KeyError, TypeError):
        passkey = None
    try:
        results = json.loads((directory / "results.json").read_text())
        results = [{k: r[k] for k in ("id", "kind", "subject", "status", "detail", "at")} for r in results][-20:]
    except (OSError, ValueError, KeyError, TypeError):
        results = []
    return {"passkey": passkey, "results": results}


class Operator:
    """Hands the portal's signed actions to the root helper one at a time, and asks it every every_s seconds to score
    the trials that have ended. It never waits for the helper, so heartbeats continue while an action runs."""

    def __init__(self, directory: Path = OPERATOR, command=HELPER, every_s: float = 300, popen=subprocess.Popen,
                 clock=time.time):
        self.directory, self.command, self.every_s, self.popen, self.clock = directory, command, every_s, popen, clock
        self.job, self.scored_at, self.sent = None, None, set()

    def step(self, actions) -> str | None:
        """Start the helper on the next action not yet handled, or on scoring when it is due. Returns what it started."""
        if self.job is not None and self.job.poll() is None:
            return None
        self.job = None
        done = {r["id"] for r in operator_state(self.directory)["results"]}
        for item in actions if isinstance(actions, list) else []:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str) or not HEX.fullmatch(item["id"])
                    or item["id"] in done or item["id"] in self.sent):
                continue
            self.sent.add(item["id"])
            self.job = self.popen([*self.command, "run"], stdin=subprocess.PIPE)
            self.job.stdin.write(json.dumps({"action": item.get("action"), "assertion": item.get("assertion")}).encode())
            self.job.stdin.close()
            return item["id"]
        if self.scored_at is None or self.clock() - self.scored_at >= self.every_s:
            self.scored_at = self.clock()
            self.job = self.popen([*self.command, "score"], stdin=subprocess.DEVNULL)
            return "score"
        return None


def snapshot(data: Path, worker: str, country: str, now: int, operator: Path | None = None, units=None) -> dict:
    """What the worker reports. units(strategy) says whether its runner is up (None if unknown); a strategy whose
    runner has exited, and that has not halted, is reported stopped, so the owner can start it again."""
    eligibility = preflight(country)
    try:
        live = Sources(data, {}, clock=lambda: now).local_live(orders=True)
    except (OSError, sqlite3.Error, ValueError, KeyError):
        live = {"status": "waiting", "strategies": [], "equity": [], "orders": []}
    live["equity"] = [{"ts": row["ts"], "equity": row["equity"]} for row in live["equity"]]
    for row in live["strategies"]:
        if row["latest"]:
            row["latest"] = {k: row["latest"][k] for k in ("ts", "equity", "version") if k in row["latest"]}
        mark = pause_mark(data / "live" / row["name"] / PAUSE) if NAME.fullmatch(row["name"]) else None
        row["paused"] = None if mark is None else {
            "by": mark.get("by") if mark.get("by") in ("portal", "operator") else "operator",
            "requested_at": mark.get("requested_at") if type(mark.get("requested_at")) is int else None,
            "since": mark.get("since") if type(mark.get("since")) is int else now}
        if mark is not None and row["status"] != "halted":
            row["status"] = "paused"
        if units is not None and row["status"] != "halted" and NAME.fullmatch(row["name"]) and units(row["name"]) is False:
            row["status"] = "stopped"
        if NAME.fullmatch(row["name"]):
            row["reactivate"], row["reconcile"] = offers(data / "live" / row["name"] / JOURNAL)
    states = {row["status"] for row in live["strategies"]}
    if "stopped" in states and "halted" not in states:
        live["status"] = "stopped"
    elif states == {"paused"}:
        live["status"] = "paused"
    result = {"worker": worker, "sent_at": now, "preflight": eligibility, "live": live}
    if operator is not None:
        result["operator"] = operator_state(operator)
    return result


def apply_pauses(data: Path, requests: list, now: int) -> list[str]:
    """Pause each live strategy the portal asked to, once per request. Returns the strategies newly paused."""
    paused = []
    for request in requests if isinstance(requests, list) else []:
        name, at = (request or {}).get("strategy"), (request or {}).get("requested_at")
        if not isinstance(name, str) or not NAME.fullmatch(name) or type(at) is not int:
            continue
        directory = data / "live" / name
        if not (directory / "options.sqlite").is_file():
            continue
        try:
            if (pause_mark(directory / PAUSE) or {}).get("requested_at") != at:
                write_pause(directory / PAUSE, "portal", now, at)
                paused.append(name)
        except OSError as error:
            print(json.dumps({"pause_failed": name, "error": str(error)}), flush=True)
    return paused


def publish(session, origin: str, token: str, data: dict) -> dict:
    url = urlsplit(origin)
    if (url.scheme != "https" or not url.hostname or url.username is not None
            or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("PORTAL_MONITOR_URL must be an HTTPS origin")
    if len(token) < 24:
        raise ValueError("set the monitor's PORTAL_WORKER_TOKEN")
    response = session.post(origin.rstrip("/") + PATH, json=data,
                            headers={"Authorization": "Bearer " + token}, timeout=8, allow_redirects=False)
    if response.status_code != 200:
        raise RuntimeError(f"monitoring server returned HTTP {response.status_code}")
    answer = response.json()
    if not isinstance(answer, dict) or not isinstance(answer.get("accepted"), bool):
        raise RuntimeError("monitoring server returned an unexpected answer")
    return answer


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("command", choices=("preflight", "publish", "watch"))
    args = parser.parse_args()
    country = os.environ.get("PMARB_EXECUTION_COUNTRY", "HK")
    if args.command == "preflight":
        result = preflight(country)
        print(json.dumps(result))
        if result["status"] != "eligible":
            raise SystemExit(1)
        return
    origin = os.environ.get("PORTAL_MONITOR_URL", "")
    token = os.environ.get("PORTAL_WORKER_TOKEN", "")
    worker = os.environ.get("PORTAL_WORKER_ID", "hk-options")
    operator = Operator()
    with requests.Session() as session:
        session.trust_env = False
        while True:
            try:
                data = snapshot(args.data, worker, country, int(time.time()), OPERATOR, unit_running)
                answer = publish(session, origin, token, data)
                paused = apply_pauses(args.data, answer.get("pause") or [], int(time.time()))
                started = operator.step(answer.get("actions")) if args.command == "watch" else None
                print(json.dumps({"accepted": answer["accepted"], **data["preflight"],
                                  **({"paused": paused} if paused else {}),
                                  **({"started": started} if started and started != "score" else {})}), flush=True)
            except ValueError as error:
                parser.exit(1, f"{error}\n")
            except (RuntimeError, requests.RequestException):
                if args.command == "publish":
                    parser.exit(1, "Could not publish worker telemetry.\n")
                print("Could not publish worker telemetry", flush=True)
            if args.command == "publish":
                break
            time.sleep(30)


if __name__ == "__main__":
    main()
