"""Strategies as entities: each strategy is a kind (code) plus a record (data).

A kind is a strategy implementation registered in KINDS: its parameter type, the paper runner that
trades it, and the pmarb modules whose source decides its behaviour. Adding or changing a kind is a
code change. Everything after that is a registry change, which needs no deploy.

A record is one JSON file in the registry's strategies/ folder (pmarb/source.py), named after its id:

    {"id": "opt1", "kind": "options", "stage": "paper", "aliases": ["options"], "params": {...}, "note": "..."}

- id names the strategy everywhere: its state directory, the status API and trial manifests.
- stage is "paper" (traded by the paper service), "live" (traded with real money by the execution host,
  within a tier activated there; see pmarb/live_options.py) or "retired" (nothing trades it). A live record
  needs an approval in the registry, and its kind needs a live runner. The paper service stops trading a
  record when it goes live, and the execution host closes its open paper trials (pmarb/operate.py); the
  paper history of a live or retired record is still served.
- params lists every parameter of the kind, so a record states exactly what it runs and a changed
  default in code cannot alter it. Retired records may leave them out.
- aliases are other status API names for the same run; "" is the API's default run.

A strategy's version is a hash of its kind's modules and its params. Each equity snapshot carries the
version that produced it. Its live version adds the modules that execute it with real money. A record's params never change: retuning is a new record with a new id.
Changing a kind's modules gives every record of that kind a new version; deploying anything else
leaves versions unchanged. pmarb/pipeline.py has the commands that change the registry.

    python -m pmarb.registry list               # records, stages and versions
    python -m pmarb.registry run [--cycles N]   # paper-trade paper-stage records, following changes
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
from .promotion import Trial, next_tier
from .source import DEFAULT, LOG, Snapshot, open_source
from .closefav import CloseConfig, CloseFav
from .midwindow import MidConfig, MidWindow
from .notes import NoteConfig, Notes
from .risk import RiskConfig, RiskTaker
from .strategy import Config
from .taker import Taker, TakerConfig

PACKAGE = Path(__file__).resolve().parent
STAGES = ("paper", "live", "retired")
TRADED = ("paper", "live")  # stages a record trades in: on paper, or with real money
PAPER = "paper"  # the only stage the paper service trades
FIXED = ("run", "strategy")  # config fields set from the record's id and kind, never from params
FIELDS = {"id", "kind", "stage", "params", "aliases", "note"}
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")


@dataclass(frozen=True)
class Kind:
    params: type  # the parameter dataclass
    modules: tuple[str, ...]  # pmarb modules whose source decides behaviour; orchestration and views are excluded
    paper: Callable[..., object]  # (api, config, out, version, **deps) -> runner with cycle() and step()
    live: tuple[str, ...] = ()  # further modules that execute it with real money; empty if it cannot trade live


def _maker(api: Api, cfg: Config, out: Path, version: str, **deps) -> Paper:
    return Paper(api, cfg, out, version=version, **deps)


def _options(api: Api, cfg: TakerConfig, out: Path, version: str, **deps) -> Taker:
    return Taker(api, cfg, out, version=version, **deps)


def _risk(api: Api, cfg: RiskConfig, out: Path, version: str, **deps) -> RiskTaker:
    return RiskTaker(api, cfg, out, version=version, **deps)


def _midwin(api: Api, cfg: MidConfig, out: Path, version: str, **deps) -> MidWindow:
    return MidWindow(api, cfg, out, version=version, **deps)


def _closefav(api: Api, cfg: CloseConfig, out: Path, version: str, **deps) -> CloseFav:
    return CloseFav(api, cfg, out, version=version, **deps)


def _notes(api: Api, cfg: NoteConfig, out: Path, version: str, **deps) -> Notes:
    return Notes(api, cfg, out, version=version, **deps)


MAKER = ("api.py", "fills.py", "markout.py", "paper.py", "strategy.py")
KINDS = {
    "options": Kind(TakerConfig, ("api.py", "fair.py", "fills.py", "taker.py"), _options,
                    ("live_options.py", "orders.py", "promotion.py")),
    # The options rule sized by a loss budget, with an optional stop. Paper only: it has no live runner yet (docs/PIPELINE.md).
    "optrisk": Kind(RiskConfig, ("api.py", "fair.py", "fills.py", "risk.py", "taker.py"), _risk),
    # Mid-window bets on 5-minute Bitcoin markets from Binance seconds (trial 27). Paper only. Its models are data, and part of the version.
    "midwin": Kind(MidConfig, ("api.py", "fills.py", "midwindow.py", "midwindow_model.json"), _midwin),
    # Following a taker into the favourite in the last ten minutes of daily share and index markets (trial 40). Paper only.
    "closefav": Kind(CloseConfig, ("api.py", "closefav.py", "fills.py"), _closefav),
    # Buying the side a clarification note favours, as a model reads it, 30 to 300 seconds after the post (trial 43). Paper only.
    "notes": Kind(NoteConfig, ("api.py", "fills.py", "notes.py"), _notes),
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
        if self.stage == "live" and not KINDS[self.kind].live:
            raise ValueError(f"{self.id}: kind {self.kind} has no live runner")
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

    @property
    def live_version(self) -> str | None:
        """The version of the strategy as the execution host runs it: its version plus the live modules."""
        live = KINDS[self.kind].live
        if self.params is None or not live:
            return None
        return hashlib.sha256(f"{self.version}\n{fingerprint(live)}".encode()).hexdigest()[:16]

    def describe(self) -> dict:
        return {"id": self.id, "kind": self.kind, "stage": self.stage, "version": self.version}

    def paper(self, api: Api, root: Path, **deps):
        """The paper runner for this record, keeping its state in root/<id>."""
        if self.stage != PAPER:
            raise ValueError(f"{self.id} is {self.stage}, so the paper service does not trade it")
        return KINDS[self.kind].paper(api, self.config, root / self.id, self.version, **deps)


def records_from(texts: dict[str, str]) -> list[Record]:
    """Read and check records given as {file stem: JSON text}. Ids and aliases must be unique."""
    if not texts:
        raise ValueError("no strategy records")
    records, names = [], {}
    for stem, text in sorted(texts.items()):
        try:
            raw = json.loads(text)
            if not isinstance(raw, dict) or set(raw) - FIELDS:
                raise ValueError(f"fields must be among {sorted(FIELDS)}")
            aliases = raw.get("aliases", [])
            if not isinstance(aliases, list):
                raise ValueError("aliases must be a list")
            record = Record(raw.get("id"), raw.get("kind"), raw.get("stage"), raw.get("params"), tuple(aliases),
                            raw.get("note", ""))
            if stem != record.id:
                raise ValueError(f"the file must be named {record.id}.json")
            for name in (record.id, *record.aliases):
                if name in names:
                    raise ValueError(f"{name!r} is already used by {names[name]}")
                names[name] = record.id
        except ValueError as error:
            raise ValueError(f"{stem}.json: {error}") from None
        records.append(record)
    return records


def load(directory: Path) -> list[Record]:
    """Read and check every record in a directory of record files."""
    files = sorted(Path(directory).glob("*.json"))
    if not files:
        raise ValueError(f"no strategy records in {directory}")
    return records_from({path.stem: path.read_text() for path in files})


def _objects(folder: dict[str, str], what: str) -> dict[str, dict]:
    parsed = {}
    for stem, text in folder.items():
        try:
            value = json.loads(text)
        except ValueError as error:
            raise ValueError(f"{what}/{stem}.json: {error}") from None
        if not isinstance(value, dict):
            raise ValueError(f"{what}/{stem}.json must hold an object")
        parsed[stem] = value
    return parsed


@dataclass(frozen=True)
class Registry:
    """A checked registry snapshot: the records and everything recorded about them."""

    commit: str
    records: tuple[Record, ...]
    trials: dict[str, Trial]
    reports: dict[str, dict]
    approvals: dict[str, dict]
    log: tuple[dict, ...]

    def record(self, name: str) -> Record | None:
        """A record by id or alias."""
        return next((r for r in self.records if name == r.id or name in r.aliases), None)

    def view(self, log_rows: int = 50) -> dict:
        return {
            "commit": self.commit,
            "records": [{**r.describe(), "aliases": list(r.aliases), "note": r.note} for r in self.records],
            "trials": [dataclasses.asdict(t) for t in sorted(self.trials.values(), key=lambda t: t.start_ts)],
            "reports": self.reports,
            "approvals": self.approvals,
            "log": list(self.log[-log_rows:]),
        }


MANUAL = ("strategy", "qualified_run", "qualified_version", "tier", "capital_limit", "loss_limit", "manual", "reason",
          "approved_at")


def manual_approval(stem: str, approval: dict, ids: dict, trials: dict) -> None:
    """An owner's promotion without a trial (pipeline promote): named <record>-manual-<tier>, with a reason."""
    where = f"approvals/{stem}.json"
    if set(approval) != set(MANUAL):
        raise ValueError(f"{where} must have exactly the fields {', '.join(MANUAL)}")
    record = ids.get(approval["qualified_run"])
    if record is None or record.kind != approval["strategy"]:
        raise ValueError(f"{where} promotes {approval['qualified_run']!r}, which is not a {approval['strategy']} record")
    tier = approval["tier"]
    if type(tier) is not int or tier < 1 or stem != f"{record.id}-manual-{tier}" or stem in trials:
        raise ValueError(f"{where} must be named {record.id}-manual-<tier> for a tier of 1 or more, and not be a trial")
    capital, loss = approval["capital_limit"], approval["loss_limit"]
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (capital, loss)) or not 0 < loss <= capital:
        raise ValueError(f"{where} needs a positive loss limit no greater than its capital")
    reason, version = approval["reason"], approval["qualified_version"]
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
        raise ValueError(f"{where} must give the owner's reason")
    if not isinstance(version, str) or not version or type(approval["approved_at"]) is not int:
        raise ValueError(f"{where} must name the promoted version and when it was approved")


def parse(snapshot: Snapshot) -> Registry:
    """Check a whole registry snapshot. Any problem rejects all of it, so a service never runs half a change."""
    records = records_from(snapshot.folder("strategies"))
    ids = {r.id: r for r in records}
    trials = {}
    for stem, raw in _objects(snapshot.folder("trials"), "trials").items():
        try:
            trial = Trial(**raw)
        except (TypeError, ValueError) as error:
            raise ValueError(f"trials/{stem}.json: {error}") from None
        record = ids.get(trial.run)
        if trial.id != stem or not trial.service:
            raise ValueError(f"trials/{stem}.json must have id {stem!r} and name its service")
        if record is None or record.kind != trial.strategy:
            raise ValueError(f"trials/{stem}.json observes {trial.run!r}, which is not a {trial.strategy} record")
        trials[stem] = trial
    reports = _objects(snapshot.folder("reports"), "reports")
    for stem, report in reports.items():
        if stem not in trials or report.get("trial") != dataclasses.asdict(trials[stem]):
            raise ValueError(f"reports/{stem}.json must assess the trial manifest trials/{stem}.json as recorded")
        if report.get("status") not in ("eligible", "failed", "incomplete"):
            raise ValueError(f"reports/{stem}.json must record a finished assessment")
    approvals = _objects(snapshot.folder("approvals"), "approvals")
    for stem, approval in approvals.items():
        if approval.get("manual") is True:
            manual_approval(stem, approval, ids, trials)
            continue
        trial, report = trials.get(stem), reports.get(stem)
        if trial is None or (report or {}).get("status") != "eligible":
            raise ValueError(f"approvals/{stem}.json must rest on an eligible report for trial {stem}")
        try:
            if any(type(approval.get(k)) not in (int, float) for k in ("capital_limit", "loss_limit")):
                raise ValueError("capital_limit and loss_limit must be numbers")
            expected = next_tier(report, trial, approval["capital_limit"], approval["loss_limit"])
        except ValueError as error:
            raise ValueError(f"approvals/{stem}.json: {error}") from None
        expected.update(trial=stem, trial_start_ts=trial.start_ts)
        if {k: approval.get(k) for k in expected} != expected:
            raise ValueError(f"approvals/{stem}.json must name trial {stem}, its run, version, start and next tier")
    for stem, approval in approvals.items():  # one tier at a time: each tier above the first follows an approved one
        if approval["tier"] > 1 and not any(a["qualified_run"] == approval["qualified_run"]
                                            and a["tier"] == approval["tier"] - 1 for a in approvals.values()):
            raise ValueError(f"approvals/{stem}.json approves tier {approval['tier']} of {approval['qualified_run']} "
                             f"without an approved tier {approval['tier'] - 1}")
    approved = {a["qualified_run"] for a in approvals.values()}
    for record in records:
        if record.stage == "live" and record.id not in approved:
            raise ValueError(f"strategies/{record.id}.json is live without an approval of {record.id}")
    log, last = [], 0
    for n, line in enumerate(snapshot.files.get(LOG, "").splitlines(), 1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except ValueError as error:
            raise ValueError(f"{LOG} line {n}: {error}") from None
        if (not isinstance(entry, dict) or type(entry.get("ts")) is not int or entry["ts"] < last
                or not all(isinstance(entry.get(k), str) and entry[k] for k in ("action", "subject"))):
            raise ValueError(f"{LOG} line {n} needs a ts no earlier than the line before, an action and a subject")
        last = entry["ts"]
        log.append(entry)
    return Registry(snapshot.commit, tuple(records), trials, reports, approvals, tuple(log))


class Service:
    """The paper service: paper-trades every paper-stage record of the newest valid registry snapshot.

    It checks the source for a new commit every sync_every_s seconds. A snapshot that fails its checks is
    ignored and the last good one keeps running; the last good snapshot is cached in <out>/registry.json
    for restarts while the source is unreachable. A record's params are pinned to its state directory on
    its first run (<out>/<id>/record.json): a record that comes back with other params is refused, since
    a retune belongs under a new id.
    """

    def __init__(self, source, out: Path, api, sync_every_s: float = 300.0, clock=time.time, sleep=time.sleep, **deps):
        self.source, self.out, self.api, self.sync_every_s = source, Path(out), api, sync_every_s
        self.clock, self.sleep, self.deps = clock, sleep, deps
        self.registry: Registry | None = None
        self.runners: dict[str, object] = {}
        self.refused: dict[str, str] = {}
        self.error, self.synced_at, self.checked_at = "", None, None

    @property
    def cache(self) -> Path:
        return self.out / "registry.json"

    def sync(self) -> None:
        """Run the source's newest snapshot if it is new and valid."""
        self.checked_at = self.clock()
        try:
            commit = self.source.head()
            if self.registry is None or commit != self.registry.commit:
                snapshot = self.source.fetch(commit)
                self.apply(parse(snapshot))
                tmp = self.cache.with_suffix(".tmp")
                tmp.write_text(snapshot.to_json())
                tmp.replace(self.cache)
            self.error, self.synced_at = "", self.clock()
        except Exception as error:  # an unreachable or broken registry must not stop the strategies already running
            self.error = f"{type(error).__name__}: {error}"
            print(f"registry {self.source} not loaded: {self.error}", flush=True)
            if self.registry is None and self.cache.exists():
                try:
                    self.apply(parse(Snapshot.from_json(self.cache.read_text())))
                    print(f"running the cached registry at {self.registry.commit}", flush=True)
                except Exception as cached:
                    print(f"cached registry not loaded: {type(cached).__name__}: {cached}", flush=True)

    def _pinned(self, record: Record) -> str:
        """Why the record cannot run on its state directory, or "" if it can (pinning it on first use)."""
        pin = self.out / record.id / "record.json"
        mine = {"kind": record.kind, "params": record.params}
        if pin.exists():
            stored = json.loads(pin.read_text())
            if stored != json.loads(json.dumps(mine)):
                return "its params differ from those its state was started with; retune under a new id"
            return ""
        pin.parent.mkdir(parents=True, exist_ok=True)
        pin.write_text(json.dumps(mine, indent=2, sort_keys=True) + "\n")
        return ""

    def apply(self, registry: Registry) -> None:
        runners, refused = {}, {}
        for record in registry.records:
            if record.stage != PAPER:
                continue
            current = self.runners.get(record.id)
            if current is not None and current.version == record.version:
                runners[record.id] = current
                continue
            reason = self._pinned(record)
            if reason:
                refused[record.id] = reason
                print(f"strategy {record.id} refused: {reason}", flush=True)
                continue
            runners[record.id] = record.paper(self.api, self.out, **self.deps)
        before = self.registry.commit if self.registry else "-"
        for record in registry.records:
            state = "running" if record.id in runners else "refused" if record.id in refused else record.stage
            print(f"strategy {record.id} kind={record.kind} {state} version={record.version or '-'}", flush=True)
        print(f"registry {before} -> {registry.commit}", flush=True)
        self.out.mkdir(parents=True, exist_ok=True)
        self.registry, self.runners, self.refused = registry, runners, refused

    def runs(self) -> dict:
        return status_runs(list(self.registry.records), self.out) if self.registry else {}

    def view(self) -> dict:
        """What the service runs, for the status API's /registry."""
        base = self.registry.view() if self.registry else {"commit": None, "records": [], "trials": [], "reports": {},
                                                            "approvals": {}, "log": []}
        return {"source": str(self.source), **base, "synced_at": self.synced_at, "error": self.error,
                "running": sorted(self.runners), "refused": dict(self.refused)}

    def run(self, cycles: int | None = None) -> None:
        """Poll every running record in turn, forever or for a fixed number of rounds."""
        n = 0
        while cycles is None or n < cycles:
            started = self.clock()
            if self.checked_at is None or started - self.checked_at >= self.sync_every_s:
                self.sync()
            runners = list(self.runners.values())
            for runner in runners:
                runner.step()
            n += 1
            if cycles is None or n < cycles:
                poll = min((r.cfg.poll_s for r in runners), default=min(60.0, self.sync_every_s))
                self.sleep(max(0.0, poll - (self.clock() - started)))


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
    p = argparse.ArgumentParser(description="Strategy records: list them, or paper-trade the paper-stage ones (no real orders)")
    p.add_argument("command", nargs="?", choices=("run", "list", "report"), default="run")
    p.add_argument("--registry", default=os.environ.get("REGISTRY", DEFAULT),
                   help=f"registry directory or github:OWNER/REPO#BRANCH (default $REGISTRY or {DEFAULT})")
    p.add_argument("--out", type=Path, default=Path("data/paper"), help="paper state root; each record uses <out>/<id>")
    p.add_argument("--cycles", type=int, help="stop after this many polls")
    p.add_argument("--sync-every", type=float, default=300.0, help="seconds between checks for a new registry commit")
    p.add_argument("--report", action="store_true", help=argparse.SUPPRESS)  # the old pmarb.paper flag
    args = p.parse_args()
    try:
        source = open_source(args.registry)
    except ValueError as error:
        p.exit(1, f"{error}\n")
    command = "report" if args.report else args.command
    if command in ("list", "report"):
        try:
            registry = parse(source.fetch(source.head()))
        except (OSError, ValueError) as error:
            p.exit(1, f"{source}: {error}\n")
        if command == "list":
            print(f"registry {source} at {registry.commit}")
            for r in registry.records:
                aliases = ", ".join(repr(a) for a in r.aliases)
                print(f"{r.id:<12} {r.kind:<8} {r.stage:<8} {r.version or '-':<16}  {aliases}")
        else:
            for r in registry.records:
                if r.params is not None:
                    print(f"\n{r.id} ({r.kind}, {r.stage})\n" + report(args.out / r.id, r.config))
        return
    service = Service(source, args.out, Api(), args.sync_every)
    token = os.environ.get("STATUS_TOKEN")
    if token:  # optional read-only view of every record; see pmarb/status.py
        from .status import serve

        port = int(os.environ.get("PORT", "8080"))
        serve(None, None, token, port, runs=service.runs, registry=service.view)
        print(f"status endpoint listening on :{port}", flush=True)
    service.run(args.cycles)


if __name__ == "__main__":
    main()
