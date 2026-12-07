"""Publish read-only options worker health and journal summaries to the Railway portal."""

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

from .orders import direct_options_eligibility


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
    return {"worker": worker, "sent_at": now, "preflight": eligibility, "live": live}


def publish(session, origin: str, token: str, data: dict) -> bool:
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
    return response.json()["accepted"] is True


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
                accepted = publish(session, origin, token, data)
                print(json.dumps({"accepted": accepted, **data["preflight"]}), flush=True)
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
