"""Run a historical replay or read results from the Railway paper trader."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

import requests

REPLAY = Path(__file__).resolve().parents[1] / "research" / "replay"
REPLAY_INPUTS = {
    "maker": ("sim.py", "sel.parquet"),
    "complete-set": ("sim_events.py", "events.json"),
}


def replay(kind: str, block: Path, output: Path) -> None:
    """Run the existing simulator and publish its JSONL when the process succeeds."""
    script, selection = REPLAY_INPUTS[kind]
    required = (selection, "ch.parquet", "tr.parquet", "bk.parquet")
    missing = [name for name in required if not (block / name).is_file()]
    if missing:
        raise ValueError(f"{block} is missing {', '.join(missing)}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".replay-", dir=output.parent) as tmp:
        pending = Path(tmp) / "result.jsonl"
        subprocess.run([sys.executable, str(REPLAY / script), ".", str(pending.resolve())], cwd=block, check=True)
        pending.replace(output)


def paper_result(url: str, token: str, run: str, view: str, since: int, limit: int) -> dict | list:
    """Read a forward paper run without granting write or deployment access."""
    address = urlsplit(url)
    if (address.scheme != "https" or not address.hostname or address.username is not None
            or address.query or address.fragment or address.path not in ("", "/")):
        raise ValueError("provide the Railway service's HTTPS origin")
    if not token:
        raise ValueError("set STATUS_TOKEN to read Railway paper results")
    params = {"run": run}
    if view != "status":
        params.update(since=since, limit=limit)
    response = requests.get(
        f"{url.rstrip('/')}/{view}",
        params=params,
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
        allow_redirects=False,
    )
    response.raise_for_status()
    if response.status_code != 200:
        raise ValueError(f"unexpected status from Railway ({response.status_code})")
    return response.json()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    historical = subparsers.add_parser("replay", help="replay a prepared historical order-book block")
    historical.add_argument("kind", choices=REPLAY_INPUTS)
    historical.add_argument("block", type=Path)
    historical.add_argument("output", type=Path)
    paper = subparsers.add_parser("railway", help="read an existing forward paper run")
    paper.add_argument("--url", default=os.environ.get("PMARB_PAPER_STATUS_URL"))
    paper.add_argument("--run", choices=("farm", "farm1", "options", "spread"), default="farm")
    paper.add_argument("--view", choices=("status", "fills", "equity"), default="status")
    paper.add_argument("--since", type=int, default=0, help="Unix timestamp, exclusive")
    paper.add_argument("--limit", type=int, default=500, help="up to 500 rows")
    args = parser.parse_args()
    try:
        if args.command == "replay":
            replay(args.kind, args.block, args.output)
        else:
            if not args.url:
                parser.error("set PMARB_PAPER_STATUS_URL or pass --url")
            if args.since < 0 or not 1 <= args.limit <= 500:
                parser.error("--since must be non-negative and --limit must be between 1 and 500")
            run = "" if args.run == "spread" else args.run
            print(json.dumps(paper_result(args.url, os.environ.get("STATUS_TOKEN", ""), run, args.view,
                                          args.since, args.limit), indent=2))
    except (OSError, ValueError, subprocess.CalledProcessError, requests.RequestException) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
