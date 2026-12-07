"""Strategies as entities: each strategy is a kind (code) plus a record (data).

A kind is a strategy implementation registered in KINDS: its parameter type, the paper runner that
trades it, and the pmarb modules whose source decides its behaviour. Adding or changing a kind is a
code change. Everything after that is a record change.

A record is one JSON file in strategies/, named after its id:

    {"id": "opt1", "kind": "options", "stage": "paper", "aliases": ["options"], "params": {...}, "note": "..."}

- id names the strategy everywhere: its state directory, the status API and trial manifests.
- stage is "paper" (traded by the paper service) or "retired" (its history is served, nothing trades).
- params lists every parameter of the kind, so a record states exactly what it runs and a changed
  default in code cannot alter it. Retired records may leave them out.
- aliases are other status API names for the same run; "" is the API's default run.

A strategy's version is a hash of its kind's modules and its params. Each equity snapshot carries the
version that produced it. Retuning is a new record with a new id. Changing a kind's modules gives
every record of that kind a new version; deploying anything else leaves versions unchanged.

    python -m pmarb.registry list               # records, stages and versions
    python -m pmarb.registry run [--cycles N]   # trade every paper-stage record and serve their status
    python -m pmarb.registry report             # summarise each record's paper log
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import math
import os
import re
import time
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Callable

from .api import Api
from .paper import Paper
from .strategy import Config
from .taker import Taker, TakerConfig

PACKAGE = Path(__file__).resolve().parent
RECORDS = PACKAGE.parent / "strategies"
STAGES = ("paper", "retired")
FIXED = ("run", "strategy")  # config fields set from the record's id and kind, never from params
FIELDS = {"id", "kind", "stage", "params", "aliases", "note"}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


@dataclass(frozen=True)
class Kind:
    params: type  # the parameter dataclass
    modules: tuple[str, ...]  # pmarb modules whose source decides behaviour; orchestration and views are excluded
    paper: Callable[..., object]  # (api, config, out, version, **deps) -> runner with cycle() and step()


def _maker(api: Api, cfg: Config, out: Path, version: str, **deps) -> Paper:
    return Paper(api, cfg, out, version=version, **deps)


def _options(api: Api, cfg: TakerConfig, out: Path, version: str, **deps) -> Taker:
    return Taker(api, cfg, out, version=version, **deps)


MAKER = ("api.py", "fills.py", "markout.py", "paper.py", "strategy.py")
KINDS = {
    "options": Kind(TakerConfig, ("api.py", "fair.py", "fills.py", "taker.py"), _options),
    "farm": Kind(Config, MAKER, _maker),
    "spread": Kind(Config, MAKER, _maker),
}


@cache
def fingerprint(modules: tuple[str, ...], root: Path = PACKAGE) -> str:
    """Hash of the modules' bytes. Any edit, comments included, changes it."""
    digest = hashlib.sha256()
    for name in sorted(modules):
        digest.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    return digest.hexdigest()


def _coerce(name: str, value, default):
    """Check a JSON value against the type of the parameter's default and convert it to that type."""
    if isinstance(default, bool):
        ok = isinstance(value, bool)
    elif isinstance(default, int):
        ok = isinstance(value, int) and not isinstance(value, bool)
    elif isinstance(default, float):
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
        value = float(value) if ok else value
    elif isinstance(default, str):
        ok = isinstance(value, str)
    elif isinstance(default, tuple):
        ok = isinstance(value, (list, tuple)) and (not default or isinstance(default[0], str) or len(value) == len(default))
        if ok:
            value = tuple(_coerce(name, v, default[0]) for v in value) if default else tuple(value)
    else:
        raise ValueError(f"parameter {name} has a type records cannot hold")
    if not ok:
        raise ValueError(f"parameter {name} must look like {list(default) if isinstance(default, tuple) else default!r}")
    return value


@dataclass(frozen=True)
class Record:
    id: str
    kind: str
    stage: str
    params: dict | None = None
    aliases: tuple[str, ...] = ()
    note: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not NAME.fullmatch(self.id):
            raise ValueError(f"id {self.id!r} must be 1-40 lowercase letters, digits or dashes")
        if self.kind not in KINDS:
            raise ValueError(f"{self.id}: kind must be one of {', '.join(KINDS)}")
        if self.stage not in STAGES:
            raise ValueError(f"{self.id}: stage must be one of {', '.join(STAGES)}")
        if not isinstance(self.note, str) or any(not isinstance(a, str) or (a and not NAME.fullmatch(a)) for a in self.aliases):
            raise ValueError(f"{self.id}: aliases must be ids or \"\", and note must be text")
        if self.params is None:
            if self.stage != "retired":
                raise ValueError(f"{self.id}: a {self.stage} record needs params")
            return
        if not isinstance(self.params, dict):
            raise ValueError(f"{self.id}: params must be an object")
        cls = KINDS[self.kind].params
        defaults = {f.name: getattr(cls(), f.name) for f in dataclasses.fields(cls) if f.name not in FIXED}
        missing, unknown = sorted(set(defaults) - set(self.params)), sorted(set(self.params) - set(defaults))
        if missing or unknown:
            raise ValueError(f"{self.id}: params are missing {missing} and have unknown {unknown}")
        try:
            params = {name: _coerce(name, self.params[name], defaults[name]) for name in sorted(defaults)}
        except ValueError as error:
            raise ValueError(f"{self.id}: {error}") from None
        object.__setattr__(self, "params", params)

    @property
    def config(self):
        """The kind's parameter object, or just the fixed fields for a retired record without params."""
        fixed = {"run": self.id, "strategy": self.kind}
        if self.params is None:
            return fixed
        cls = KINDS[self.kind].params
        names = {f.name for f in dataclasses.fields(cls)}
        return cls(**self.params, **{k: v for k, v in fixed.items() if k in names})

    @property
    def version(self) -> str | None:
        if self.params is None:
            return None
        canonical = json.dumps({"kind": self.kind, "params": self.params}, sort_keys=True, separators=(",", ":"))
        code = fingerprint(KINDS[self.kind].modules)
        return hashlib.sha256(f"{code}\n{canonical}".encode()).hexdigest()[:16]

    def describe(self) -> dict:
        return {"id": self.id, "kind": self.kind, "stage": self.stage, "version": self.version}

    def paper(self, api: Api, root: Path, **deps):
        """The paper runner for this record, keeping its state in root/<id>."""
        if self.stage != "paper":
            raise ValueError(f"{self.id} is {self.stage}, not paper")
        return KINDS[self.kind].paper(api, self.config, root / self.id, self.version, **deps)


def load(directory: Path = RECORDS) -> list[Record]:
    """Read and check every record in the directory. Ids and aliases must be unique."""
    files = sorted(directory.glob("*.json"))
    if not files:
        raise ValueError(f"no strategy records in {directory}")
    records, names = [], {}
    for path in files:
        try:
            raw = json.loads(path.read_text())
            if not isinstance(raw, dict) or set(raw) - FIELDS:
                raise ValueError(f"fields must be among {sorted(FIELDS)}")
            aliases = raw.get("aliases", [])
            if not isinstance(aliases, list):
                raise ValueError("aliases must be a list")
            record = Record(raw.get("id"), raw.get("kind"), raw.get("stage"), raw.get("params"), tuple(aliases),
                            raw.get("note", ""))
            if path.stem != record.id:
                raise ValueError(f"the file must be named {record.id}.json")
            for name in (record.id, *record.aliases):
                if name in names:
                    raise ValueError(f"{name!r} is already used by {names[name]}")
                names[name] = record.id
        except ValueError as error:
            raise ValueError(f"{path.name}: {error}") from None
        records.append(record)
    return records


def run(traders: list, cycles: int | None) -> None:
    """Poll every trader in turn, forever or for a fixed number of rounds."""
    n = 0
    while cycles is None or n < cycles:
        t0 = time.time()
        for trader in traders:
            trader.step()
        n += 1
        if cycles is None or n < cycles:
            time.sleep(max(0.0, min(t.cfg.poll_s for t in traders) - (time.time() - t0)))


def report(out: Path, cfg) -> str:
    def rows(name):
        path = out / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    fills, equity = rows("fills.jsonl"), rows("equity.jsonl")
    if not equity:
        return "no paper-trading data yet"
    hours = (equity[-1]["ts"] - equity[0]["ts"]) / 3600
    volume = sum(f["shares"] * f["price"] for f in fills)
    # Spread captured at the fill, against the midpoint seen in the same poll.
    captured = sum(f["shares"] * (f["mid"] - f["price"]) * (1 if f["side"] == "bid" else -1) for f in fills)
    last = equity[-1]
    lines = [
        f"Paper run: {hours:.1f} h, {len(equity)} polls, {last['markets']} markets quoted{' (HALTED by stop-loss)' if last['halted'] else ''}",
        f"Fills: {len(fills)}  traded ${volume:,.2f}  spread captured at fill ${captured:+.2f}",
        f"P&L: {last['pnl']:+.2f} on ${cfg.start_cash:,.0f}  (deployed now ${last['deployed']:.2f}, "
        f"worst {min(e['pnl'] for e in equity):+.2f}, best {max(e['pnl'] for e in equity):+.2f})",
        f"Estimated liquidity rewards: ${last.get('rewards', 0.0):.2f} (not included in P&L)",
    ]
    by = {}
    for f in fills:
        g = by.setdefault(f["slug"], [0, 0.0])
        g[0] += 1
        g[1] += f["shares"] * f["price"]
    for slug, (n, vol) in sorted(by.items(), key=lambda kv: -kv[1][1])[:10]:
        lines.append(f"  {n:>3} fills  ${vol:>8,.2f}  {slug[:70]}")
    return "\n".join(lines)


def status_runs(records: list[Record], root: Path) -> dict:
    """Status API names (ids and aliases) -> (state directory, config, strategy description)."""
    return {name: (root / r.id, r.config, r.describe()) for r in records for name in (r.id, *r.aliases)}


def main() -> None:
    p = argparse.ArgumentParser(description="Strategy records: list them, or run the paper-stage ones (no real orders)")
    p.add_argument("command", nargs="?", choices=("run", "list", "report"), default="run")
    p.add_argument("--strategies", type=Path, default=RECORDS, help="directory of strategy records")
    p.add_argument("--out", type=Path, default=Path("data/paper"), help="paper state root; each record uses <out>/<id>")
    p.add_argument("--cycles", type=int, help="stop after this many polls")
    p.add_argument("--report", action="store_true", help=argparse.SUPPRESS)  # the old pmarb.paper flag
    args = p.parse_args()
    try:
        records = load(args.strategies)
    except (OSError, ValueError) as error:
        p.exit(1, f"{error}\n")
    command = "report" if args.report else args.command
    if command == "list":
        for r in records:
            aliases = ", ".join(repr(a) for a in r.aliases)
            print(f"{r.id:<12} {r.kind:<8} {r.stage:<8} {r.version or '-':<16}  {aliases}")
        return
    if command == "report":
        for r in records:
            if r.params is not None:
                print(f"\n{r.id} ({r.kind}, {r.stage})\n" + report(args.out / r.id, r.config))
        return
    active = [r for r in records if r.stage == "paper"]
    if not active:
        p.exit(1, "no paper-stage records to run\n")
    for r in records:
        print(f"strategy {r.id} kind={r.kind} stage={r.stage} version={r.version or '-'}", flush=True)
    token = os.environ.get("STATUS_TOKEN")
    if token:  # optional read-only view of every record; see pmarb/status.py
        from .status import serve

        port = int(os.environ.get("PORT", "8080"))
        serve(None, None, token, port, runs=status_runs(records, args.out))
        print(f"status endpoint listening on :{port}", flush=True)
    api = Api()
    run([r.paper(api, args.out) for r in active], args.cycles)


if __name__ == "__main__":
    main()
