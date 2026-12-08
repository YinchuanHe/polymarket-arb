import ast
import dataclasses
import json
import sys
import urllib.request
from pathlib import Path

import pytest

from pmarb import registry
from pmarb.paper import Paper
from pmarb.registry import KINDS, PACKAGE, Record, fingerprint, load, status_runs
from pmarb.status import serve
from pmarb.strategy import FARM
from pmarb.taker import Taker, TakerConfig

FIXTURE = Path(__file__).parent / "data" / "registry"  # a copy of the registry branch when the records moved there
SHIPPED = {r.id: r for r in load(FIXTURE / "strategies")}
OPT1 = SHIPPED["opt1"].params


def options(**changes) -> dict:
    return {"id": "opt9", "kind": "options", "stage": "paper",
            "params": {k: list(v) if isinstance(v, tuple) else v for k, v in OPT1.items()}, **changes}


def write(directory, *records) -> None:
    for record in records:
        (directory / f"{record['id']}.json").write_text(json.dumps(record))


def test_the_shipped_records_reproduce_the_configs_that_ran_before_them():
    assert SHIPPED["opt1"].config == TakerConfig()
    assert SHIPPED["farm2"].config == FARM
    assert sorted(r.id for r in SHIPPED.values() if r.stage == "paper") == ["farm2", "opt1"]
    assert SHIPPED["run2"].aliases == ("",) and SHIPPED["farm1"].version is None


def test_runners_are_built_from_records_with_their_state_under_the_id(tmp_path):
    opt1, farm2 = SHIPPED["opt1"].paper(None, tmp_path), SHIPPED["farm2"].paper(None, tmp_path)
    assert isinstance(opt1, Taker) and opt1.cfg == TakerConfig() and opt1.out == tmp_path / "opt1"
    assert isinstance(farm2, Paper) and farm2.cfg == FARM and farm2.out == tmp_path / "farm2"
    assert (opt1.version, farm2.version) == (SHIPPED["opt1"].version, SHIPPED["farm2"].version)
    with pytest.raises(ValueError, match="retired, so the paper service does not trade it"):
        SHIPPED["run2"].paper(None, tmp_path)
    with pytest.raises(ValueError, match="live, so the paper service does not trade it"):  # it trades with real money
        dataclasses.replace(SHIPPED["opt1"], stage="live").paper(None, tmp_path)


class NoMarkets:
    def top_markets(self, n):
        return []

    def books(self, tokens):
        return {}


def test_equity_snapshots_carry_the_version_that_produced_them(tmp_path):
    Paper(NoMarkets(), FARM, tmp_path, version="v1").cycle()
    Paper(NoMarkets(), FARM, tmp_path / "plain").cycle()
    assert json.loads((tmp_path / "equity.jsonl").read_text())["version"] == "v1"
    assert "version" not in json.loads((tmp_path / "plain" / "equity.jsonl").read_text())


@pytest.mark.parametrize("record, message", [
    (options(kind="momentum"), "kind must be one of"),
    (options(stage="trading"), "stage must be one of"),
    (options(kind="farm", stage="live"), "kind farm has no live runner"),
    (options(id="Opt 9"), "lowercase letters"),
    (options(params=None), "a paper record needs params"),
    (options(params={**options()["params"], "edge": 0.1}), r"unknown \['edge'\]"),
    (options(params={**options()["params"], "run": "opt9"}), r"unknown \['run'\]"),
    (options(params={k: v for k, v in options()["params"].items() if k != "edge_in"}), r"missing \['edge_in'\]"),
    (options(params={**options()["params"], "edge_in": True}), "edge_in must look like"),
    (options(params={**options()["params"], "reentry_s": 1800.5}), "reentry_s must look like"),
    (options(params={**options()["params"], "price_band": [0.03]}), "price_band must look like"),
    (options(params={**options()["params"], "stake_usd": "20"}), "stake_usd must look like"),
    (options(aliases=["Options"]), "aliases must be ids"),
    (options(owner="me"), "fields must be among"),
])
def test_records_are_checked_before_anything_runs(tmp_path, record, message):
    write(tmp_path, record)
    with pytest.raises(ValueError, match=message):
        load(tmp_path)


def test_names_must_be_unique_and_match_the_file(tmp_path):
    write(tmp_path, options(id="opt9", aliases=["options"]), options(id="opt8", aliases=["options"]))
    with pytest.raises(ValueError, match="opt9.json: 'options' is already used by opt8"):
        load(tmp_path)
    (tmp_path / "opt9.json").unlink()
    (tmp_path / "opt8.json").rename(tmp_path / "other.json")
    with pytest.raises(ValueError, match="must be named opt8.json"):
        load(tmp_path)
    (tmp_path / "other.json").unlink()
    with pytest.raises(ValueError, match="no strategy records"):
        load(tmp_path)


def test_the_version_follows_params_but_not_their_spelling():
    base = Record("opt9", "options", "paper", options()["params"])
    spelled = Record("opt9", "options", "paper", {**options()["params"], "start_cash": 1000})
    renamed = Record("opt8", "options", "retired", options()["params"])
    retuned = Record("opt9", "options", "paper", {**options()["params"], "edge_in": 0.06})
    assert spelled.params["start_cash"] == 1000.0 and isinstance(spelled.params["price_band"], tuple)
    assert base.version == spelled.version == renamed.version == SHIPPED["opt1"].version
    assert retuned.version != base.version and len(base.version) == 16


def test_the_version_follows_the_kinds_code(tmp_path, monkeypatch):
    modules = KINDS["options"].modules
    same, edited = tmp_path / "same", tmp_path / "edited"
    for root in (same, edited):
        root.mkdir()
        for name in modules:
            (root / name).write_bytes((PACKAGE / name).read_bytes())
    (edited / "fair.py").write_bytes((PACKAGE / "fair.py").read_bytes() + b"# a comment\n")
    assert fingerprint(modules, same) == fingerprint(modules) != fingerprint(modules, edited)
    before = SHIPPED["opt1"].version
    monkeypatch.setattr(registry, "fingerprint", lambda modules: "changed")
    assert SHIPPED["opt1"].version != before


def relative_imports(name: str) -> set[str]:
    if not name.endswith(".py"):  # a kind's data file, such as midwin's models
        return set()
    tree = ast.parse((PACKAGE / name).read_text())
    return {f"{n.module}.py" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.level == 1 and n.module}


@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_kinds_modules_include_everything_its_code_imports(kind):
    """Otherwise an edit to an imported module could change behaviour without changing the version."""
    modules = set(KINDS[kind].modules)
    orchestration = {"registry.py", "status.py"}  # run loop and read-only view: they decide nothing
    for name in modules:
        assert relative_imports(name) - orchestration <= modules, name


@pytest.mark.parametrize("kind", sorted(k for k in KINDS if KINDS[k].live))
def test_a_live_version_covers_everything_the_live_code_imports(kind):
    modules = set(KINDS[kind].modules) | set(KINDS[kind].live)
    orchestration = {"registry.py", "source.py", "status.py"}  # reading the registry decides nothing about trades
    for name in modules:
        assert relative_imports(name) - orchestration <= modules, name


def test_options_and_maker_kinds_do_not_share_strategy_code():
    assert not {"paper.py", "strategy.py", "orders.py", "live_options.py"} & set(KINDS["options"].modules)
    assert not {"taker.py", "fair.py", "orders.py"} & set(KINDS["farm"].modules)


def test_status_serves_each_record_under_its_id_and_aliases(tmp_path):
    srv = serve(None, None, "s3cret", 0, host="127.0.0.1", runs=status_runs(list(SHIPPED.values()), tmp_path))
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        def status(run):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.server_address[1]}/status?run={run}",
                                         headers={"Authorization": "Bearer s3cret"})
            with opener.open(req, timeout=5) as r:
                return json.loads(r.read())
        by_alias, by_id, default = status("options"), status("opt1"), status("")
    finally:
        srv.shutdown()
    assert by_alias["strategy"] == by_id["strategy"] == SHIPPED["opt1"].describe()
    assert by_alias["config"]["run"] == "opt1" and by_alias["config"]["edge_in"] == 0.05
    assert default["strategy"]["id"] == "run2" and default["config"] == {"run": "run2", "strategy": "spread"}


def test_list_shows_every_record_with_its_version(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["pmarb.registry", "list", "--registry", str(FIXTURE)])
    registry.main()
    out = capsys.readouterr().out
    assert SHIPPED["opt1"].version in out and "farm1" in out and "retired" in out
