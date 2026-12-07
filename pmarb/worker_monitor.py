"""Publish options worker health and journal summaries to the Railway portal, and apply the portal's pauses.

The portal answers each heartbeat with the strategies its operator asked to pause. The monitor writes their
PAUSE files (pmarb/live_options.py), which make the runners settle what they sent and send nothing new. It
never removes one: only `deploy/hk-worker/azure/worker.py resume` does.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

from portal.sources import Sources
from portal.telemetry import PATH

from .live_options import PAUSE, pause_mark, write_pause
from .orders import direct_options_eligibility
from .registry import NAME


def preflight(country: str) -> dict:
    try:
        return direct_options_eligibility(country)
    except (ValueError, requests.RequestException):
        return {"status": "unavailable", "country": None}


def snapshot(data: Path, worker: str, country: str, now: int) -> dict:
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
    states = {row["status"] for row in live["strategies"]}
    if states == {"paused"}:
        live["status"] = "paused"
    return {"worker": worker, "sent_at": now, "preflight": eligibility, "live": live}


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
    with requests.Session() as session:
        session.trust_env = False
        while True:
            try:
                data = snapshot(args.data, worker, country, int(time.time()))
                answer = publish(session, origin, token, data)
                paused = apply_pauses(args.data, answer.get("pause") or [], int(time.time()))
                print(json.dumps({"accepted": answer["accepted"], **data["preflight"],
                                  **({"paused": paused} if paused else {})}), flush=True)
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
