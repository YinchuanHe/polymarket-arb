"""Replay recorded market inputs through an options paper runner, deterministically.

The fixture holds real public inputs recorded from the venues (target-price events, Deribit option
marks, Coinbase spot and the top of each target's book) and the fills and equity snapshots that a
named version of the options code produced from them. test_options_replay.py checks the current
code makes the same decisions.

    python tests/options_replay.py record INPUTS.json.xz [TICKS] [INTERVAL_S]   # needs network
    python tests/options_replay.py expect INPUTS.json.xz FIXTURE.json.xz COMMIT  # run with that commit's pmarb on PYTHONPATH

Only the standard library is imported at module level, so `expect` can run against older code.
"""

from __future__ import annotations

import json
import lzma
import sys
import tempfile
import time
from pathlib import Path

FIXTURE = Path(__file__).parent / "data" / "options-replay.json.xz"
MARKET_FIELDS = ("groupItemTitle", "clobTokenIds", "acceptingOrders", "closed", "startDate", "endDate",
                 "conditionId", "slug", "question", "feeSchedule", "feesEnabled")
# Replayed parameter sets: the opt1 record as it runs, and a variant that trades far more often
# so that entries, exits, both sides and the deployment caps are all exercised.
VARIANTS = {"opt1": {}, "eager": {"edge_in": 0.0, "reentry_s": 60, "max_deployed_usd": 600.0}}


class Clock:
    def __init__(self, ts: float):
        self.ts = ts

    def __call__(self) -> float:
        return self.ts


class Feeds:
    """pmarb.taker.Feeds served from a recording. Resolution lookups find nothing."""

    def __init__(self, inputs: dict, clock: Clock):
        self.inputs, self.clock, self.tick = inputs, clock, inputs["ticks"][0]

    def spot(self, asset: str) -> float:
        return self.tick["spots"][asset]

    def chain(self, asset: str) -> list[dict]:
        rows = [rows for ts, rows in self.inputs["chains"][asset] if ts <= self.clock.ts]
        return rows[-1] if rows else []

    def events(self, asset: str) -> list[dict]:
        return self.inputs["events"][asset]

    def market(self, condition_id: str) -> None:
        return None


class Books:
    """The order-book part of pmarb.api.Api, served from a recording."""

    def __init__(self, feeds: Feeds):
        self.feeds = feeds

    def books(self, token_ids: list[str]) -> dict[str, dict]:
        recorded = self.feeds.tick["books"]
        return {t: {"bids": [tuple(x) for x in recorded[t]["bids"]], "asks": [tuple(x) for x in recorded[t]["asks"]], "ts": 0}
                for t in token_ids if t in recorded}


def replay(inputs: dict, make_runner) -> None:
    """Run make_runner(api, feeds) through every recorded tick with the clock at the tick's time."""
    clock = Clock(float(inputs["ticks"][0]["ts"]))
    feeds = Feeds(inputs, clock)
    real = time.time
    time.time = clock
    try:
        runner = make_runner(Books(feeds), feeds)
        for tick in inputs["ticks"]:
            clock.ts, feeds.tick = float(tick["ts"]), tick
            runner.cycle()
    finally:
        time.time = real


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def record(out: str, ticks: int = 45, interval: float = 20.0) -> None:
    from pmarb.api import Api
    from pmarb.taker import ASSETS, Feeds as LiveFeeds, parse_targets

    api = Api()
    feeds = LiveFeeds(api)
    events = {}
    for asset in ASSETS:
        events[asset] = [{"slug": ev["slug"], "markets": [{k: m[k] for k in MARKET_FIELDS if k in m} for m in ev.get("markets") or []]}
                         for ev in feeds.events(asset)
                         if (ev.get("slug") or "").startswith((f"{asset}-above-on-", f"what-price-will-{asset}-hit-"))]
    tokens = sorted({t.yes_token for asset in ASSETS for t in parse_targets(asset, events[asset])})
    inputs = {"recorded_at": int(time.time()), "events": events, "chains": {a: [] for a in ASSETS}, "ticks": []}
    last_chain = 0.0
    for i in range(ticks):
        started = time.time()
        if started - last_chain >= 290:
            for asset in ASSETS:
                inputs["chains"][asset].append([int(started), [{"instrument_name": r.get("instrument_name"), "mark_iv": r.get("mark_iv")}
                                                               for r in feeds.chain(asset)]])
            last_chain = started
        books = {t: {"bids": [list(ob["bids"][0])] if ob["bids"] else [], "asks": [list(ob["asks"][0])] if ob["asks"] else []}
                 for t, ob in api.books(tokens).items()}
        inputs["ticks"].append({"ts": int(started), "spots": {a: feeds.spot(a) for a in ASSETS}, "books": books})
        print(f"tick {i + 1}/{ticks}: {len(books)} books", flush=True)
        if i + 1 < ticks:
            time.sleep(max(0.0, interval - (time.time() - started)))
    with lzma.open(out, "wt", preset=9 | lzma.PRESET_EXTREME) as f:
        json.dump(inputs, f, separators=(",", ":"))


def expect(inputs_path: str, out: str, commit: str) -> None:
    """Replay the inputs through the importable pmarb's Taker and store what it did."""
    from dataclasses import asdict

    import pmarb
    from pmarb.taker import Taker, TakerConfig

    print(f"replaying through {Path(pmarb.__file__).parent}")
    with lzma.open(inputs_path, "rt") as f:
        inputs = json.load(f)
    base = {k: v for k, v in asdict(TakerConfig()).items() if k not in ("run", "strategy")}
    expected = {}
    for name, overrides in VARIANTS.items():
        with tempfile.TemporaryDirectory() as tmp:
            cfg = TakerConfig(**{**base, **overrides})
            replay(inputs, lambda api, feeds: Taker(api, cfg, Path(tmp), feeds))
            expected[name] = {"params": {**base, **overrides}, "fills": rows(Path(tmp) / "fills.jsonl"),
                              "equity": rows(Path(tmp) / "equity.jsonl")}
        print(f"{name}: {len(expected[name]['fills'])} fills, {len(expected[name]['equity'])} snapshots")
    with lzma.open(out, "wt", preset=9 | lzma.PRESET_EXTREME) as f:
        json.dump({"commit": commit, "inputs": inputs, "expected": expected}, f, separators=(",", ":"))


if __name__ == "__main__":
    command, *args = sys.argv[1:] or [""]
    if command == "record":
        record(args[0], *(int(args[1]),) if len(args) > 1 else (), *(float(args[2]),) if len(args) > 2 else ())
    elif command == "expect" and len(args) == 3:
        expect(*args)
    else:
        raise SystemExit(__doc__)
