import json
from pathlib import Path
from urllib.error import URLError
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest
import requests

from pmarb.live_options import Journal
import portal
from portal import funnel
from portal.server import make_handler
from portal.sources import Sources


REGISTRY = {
    "commit": "c" * 40, "error": "", "running": ["farm2", "opt1"], "refused": {},
    "records": [{"id": "farm2", "kind": "farm", "stage": "paper", "version": "f" * 16, "aliases": ["farm"]},
                {"id": "opt1", "kind": "options", "stage": "paper", "version": "a" * 16, "aliases": ["options"]}],
    "trials": [{"id": "opt1-w2", "run": "opt1", "service": "paper-trials", "version": "a" * 16, "start_ts": 100},
               {"id": "opt1-w3", "run": "opt1", "service": "paper-trials", "version": "a" * 16, "start_ts": 200}],
    "reports": {"opt1-w2": {"status": "eligible", "net_pnl": 5.0, "max_drawdown": 1.0, "reasons": [],
                            "opened_in_window": {"pnl": 3.5}}},
    "approvals": {"opt1-w2": {"tier": 1, "capital_limit": 100, "loss_limit": 20}},
    "log": [{"ts": n, "action": "record.add", "subject": f"s{n}"} for n in range(12)],
}


def registry_sources(tmp_path):
    sources = Sources(tmp_path, {}, clock=lambda: 150)
    sources.paper_run = Mock(side_effect=lambda key, run, view: {"key": key, "run": run, "view": view})
    sources.registry = Mock(side_effect=lambda key: REGISTRY if key == "original" else None)
    return sources


def test_trials_come_from_the_registry_and_follow_the_trials_own_run(tmp_path):
    sources = registry_sources(tmp_path)
    result = sources.trials("original", "farm", "activity", "opt1-w2")
    assert result["run"] == "farm2" and result["runs"] == [{"key": "original", "run": "farm2", "view": "activity"}]
    assert result["trial_run"] == {"key": "original", "run": "opt1", "view": "summary"}
    assert result["trials"] == ["opt1-w2", "opt1-w3"] and result["trial"]["id"] == "opt1-w2"
    assert result["evidence"] == {"status": "eligible", "net_pnl": 5.0, "max_drawdown": 1.0, "reasons": [], "pnl": 3.5}
    assert result["approval"]["capital_limit"] == 100 and result["services"]["original"]["running"] == ["farm2", "opt1"]
    assert [e["subject"] for e in result["log"]][:2] == ["s11", "s10"] and len(result["log"]) == 10


def test_without_a_choice_the_latest_trial_and_its_run_are_shown(tmp_path):
    result = registry_sources(tmp_path).trials("original", None, "equity")
    assert result["trial"]["id"] == "opt1-w3" and result["run"] == "opt1" and result["evidence"] is None
    assert result["trial_run"] == result["runs"][0] and result["approval"] is None


def test_live_dashboard_uses_its_own_journal_and_reports_stale_data(tmp_path):
    directory = tmp_path / "options-live"
    directory.mkdir()
    journal = Journal(directory / "options.sqlite")
    journal.save({"run": "options-live", "positions": {"test": {"cost": 3000000}},
                  "pending": None, "halt": "", "funding": 100000000, "peak": 112300000,
                  "plan": {"tier": 1}}, "equity", {"equity": 109.3, "ts": 1000})
    journal.close()
    data = Sources(tmp_path, {}, clock=lambda: 1201).live()
    (run,) = data["strategies"]
    assert (run["pnl"], run["exposure"], run["drawdown"], run["status"]) == (9.3, 3, 3, "stale")


def test_discovery_and_replays_read_real_artifact_formats(tmp_path):
    path = tmp_path / "scans-20261205.jsonl"
    path.write_text(json.dumps({"ts": "2026-12-05T00:00:00+00:00", "candidates": 7, "opportunities": []}) + "\n")
    replay = tmp_path / "replay"
    replay.mkdir()
    (replay / "sample.jsonl").write_text('{"fills":[{},{}]}\n{"fills":[]}\n')
    sources = Sources(tmp_path, {})
    assert sources.discovery()["scan"]["candidates"] == 7
    assert sources.backtests()["results"][0]["fills"] == 2


REPO = Path(__file__).parent.parent


def test_the_funnel_is_read_from_the_research_notes_as_they_are_written():
    stages = {s["key"]: s for s in funnel.parse((REPO / "research" / "IDEAS.md").read_text())}
    assert list(stages) == ["pool", "backtest", "paper", "dropped"]
    assert stages["pool"]["columns"] == ["#", "Idea", "Screen", "Status"] and len(stages["pool"]["rows"]) >= 5
    assert all(len(row) == len(s["columns"]) for s in stages.values() for row in s["rows"])
    assert not any("`" in cell or "](" in cell or set(cell) <= set("-: ") for s in stages.values() for r in s["rows"] for cell in r)
    states = funnel.pool_states(list(stages.values()))
    assert sum(states.values()) == len(stages["pool"]["rows"]) and set(states) <= {"unscreened", "screening", "to backtest", "waiting"}


def test_funnel_is_cached_keeps_its_last_good_copy_and_reads_only_https(tmp_path):
    clock = [1000]
    sources = Sources(tmp_path, {}, clock=lambda: clock[0])
    notes = "## Pool\n\n| # | Idea | Status |\n|---|---|---|\n| 1 | A [link](x.md) and `code` | waiting: data |\n\n| not | this | one |\n"
    sources.fetch_text = Mock(return_value=notes)
    first = sources.funnel()
    assert first["status"] == "available" and first["pool"] == {"waiting": 1} and first["fetched"] == 1000
    assert first["stages"] == [{"key": "pool", "name": "Pool", "columns": ["#", "Idea", "Status"],
                                "rows": [["1", "A link and code", "waiting: data"]]}]
    clock[0] += 299
    assert sources.funnel() is first and sources.fetch_text.call_count == 1
    clock[0] += 1
    sources.fetch_text.side_effect = URLError("down")
    stale = sources.funnel()
    assert stale["status"] == "stale" and stale["stages"] == first["stages"] and stale["fetched"] == 1000
    fresh = Sources(tmp_path, {}, clock=lambda: 1000)
    fresh.fetch_text = Mock(return_value="# Notes without tables\n")
    assert fresh.funnel() == {"status": "unavailable", "stages": [], "pool": {}, "fetched": None}
    assert Sources(tmp_path, {"PORTAL_IDEAS_URL": ""}).funnel()["status"] == "unconfigured"
    with pytest.raises(ValueError, match="HTTPS"):
        Sources(tmp_path, {}).fetch_text("http://example.com/IDEAS.md", 10)


def test_the_portal_image_holds_every_module_and_asset():
    copied = (REPO / "portal" / "Dockerfile").read_text()
    assert all(path.name in copied for path in (REPO / "portal").iterdir() if path.suffix in {".py", ".js", ".css", ".html"})


def test_refuses_cleartext_public_paper_source(tmp_path):
    sources = Sources(tmp_path, {})
    with pytest.raises(ValueError, match="private or HTTPS"):
        sources.paper_request("http://public.example", "secret", "status", "options")


def test_portal_requires_auth_for_html_and_data(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Sources(tmp_path, {"PORTAL_IDEAS_URL": ""}), "test-token"))
    thread = Thread(target=server.serve_forever)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}"
    credentials = ("operator", "test-token")
    try:
        assert requests.get(url + "/health", timeout=2).status_code == 200
        assert requests.get(url, timeout=2).status_code == 401
        assert requests.get(url + "/api/trials", timeout=2).status_code == 401
        page = requests.get(url, auth=credentials, timeout=2)
        assert page.status_code == 200 and "Live strategy performance" in page.text
        assert requests.get(url + "/api/live", auth=credentials, timeout=2).json()["status"] == "unconfigured"
        assert requests.get(url + "/api/discovery", auth=credentials, timeout=2).json()["funnel"]["status"] == "unconfigured"
        assert requests.get(url + "/api/trials?run=Not%20a%20strategy", auth=credentials, timeout=2).status_code == 400
        assert requests.get(url + "/api/trials?trial=../x", auth=credentials, timeout=2).status_code == 400
        assert requests.get(url + "/api/trials?run=opt1", auth=credentials, timeout=2).json()["records"] == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_worker_snapshot_is_write_only_and_stale_heartbeats_are_rejected(tmp_path):
    token = "a-unique-monitoring-token-longer-than-24"
    clock = [1000]
    sources = Sources(tmp_path, {"PORTAL_WORKER_ID": "hk-options", "PORTAL_WORKER_TOKEN": token}, clock=lambda: clock[0])
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sources, "portal-password"))
    thread = Thread(target=server.serve_forever)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    route = origin + "/api/worker-telemetry"
    monitor = {"Authorization": "Bearer " + token}
    payload = {
        "worker": "hk-options", "sent_at": 1000, "preflight": {"status": "eligible", "country": "HK"},
        "live": {"status": "unconfigured", "strategies": [], "orders": [], "equity": []},
    }
    try:
        assert requests.post(route, json=payload, timeout=2).status_code == 401
        assert requests.post(route, json={**payload, "wallet": "private"}, headers=monitor, timeout=2).status_code == 400
        assert requests.post(route, json=payload, headers=monitor, timeout=2).json() == {"accepted": True, "pause": [],
                                                                                          "actions": []}
        assert requests.post(route, json=payload, headers=monitor, timeout=2).json() == {"accepted": False, "pause": [],
                                                                                          "actions": []}
        assert requests.get(origin + "/api/live", headers=monitor, timeout=2).status_code == 401
        live = requests.get(origin + "/api/live", auth=("operator", "portal-password"), timeout=2).json()
        assert live["worker"]["preflight"] == {"status": "eligible", "country": "HK"}
        assert live["worker"]["fresh"] is True
        clock[0] += 121
        assert sources.live()["worker"]["fresh"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_each_live_strategy_has_its_own_journal_and_the_dashboard_totals_them(tmp_path, monkeypatch):
    from pmarb import worker_monitor
    from portal.telemetry import validate

    for name, funding, points in (("opt1", 100, [(1000, 101.0), (1100, 102.0)]), ("opt2", 50, [(1050, 49.0)])):
        directory = tmp_path / "live" / name
        directory.mkdir(parents=True)
        journal = Journal(directory / "options.sqlite")
        for ts, equity in points:
            journal.save({"run": f"{name}-live-1", "positions": {}, "pending": None, "halt": "",
                          "funding": funding * 1_000_000, "peak": funding * 1_000_000, "plan": {"tier": 1}},
                         "equity", {"equity": equity, "ts": ts, "version": "c" * 16})
        journal.close()
    (tmp_path / "live" / "opt3").mkdir()  # a strategy directory before activation has no journal
    data = Sources(tmp_path, {}, clock=lambda: 1150).live()
    assert [(s["name"], s["pnl"], s["status"]) for s in data["strategies"]] == [("opt1", 2.0, "running"),
                                                                              ("opt2", -1.0, "running")]
    assert data["equity"] == [{"ts": 1050, "equity": 150.0}, {"ts": 1100, "equity": 151.0}] and data["status"] == "running"
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150)  # what the worker sends the portal
    assert validate(sent, "hk-options", 1150)["live"]["strategies"][1]["name"] == "opt2"
    assert sent["live"]["strategies"][0]["latest"] == {"ts": 1100, "equity": 102.0, "version": "c" * 16}
    sent["live"]["strategies"][0]["name"] = "../opt1"
    with pytest.raises(ValueError, match="invalid strategy summary"):
        validate(sent, "hk-options", 1150)


def test_a_strategy_whose_runner_exited_is_reported_stopped_unless_it_halted(tmp_path, monkeypatch):
    from pmarb import worker_monitor
    from portal.telemetry import validate

    for name, halt, ts in (("opt1", "", 1000), ("opt2", "", 1140), ("opt3", "loss limit reached", 1000)):
        directory = tmp_path / "live" / name
        directory.mkdir(parents=True)
        journal = Journal(directory / "options.sqlite")
        journal.save({"run": f"{name}-live-1", "positions": {}, "pending": None, "halt": halt, "funding": 100_000_000,
                      "peak": 100_000_000, "plan": {"tier": 1}}, "equity", {"equity": 100.0, "ts": ts, "version": "c" * 16})
        journal.close()
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    up = {"opt1": False, "opt2": True, "opt3": False}
    statuses = lambda sent: [(s["name"], s["status"]) for s in sent["live"]["strategies"]]

    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150)  # nothing to ask: as before
    assert statuses(sent) == [("opt1", "stale"), ("opt2", "running"), ("opt3", "halted")]
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150, units=up.get)
    assert statuses(sent) == [("opt1", "stopped"), ("opt2", "running"), ("opt3", "halted")]
    assert sent["live"]["status"] == "halted" and validate(sent, "hk-options", 1150)
    up["opt3"] = None  # systemd could not say
    (tmp_path / "live" / "opt3" / "options.sqlite").unlink()
    worker_monitor.write_pause(tmp_path / "live" / "opt1" / "PAUSE", "portal", 1120, 1110)
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150, units=up.get)
    assert statuses(sent) == [("opt1", "stopped"), ("opt2", "running")] and sent["live"]["status"] == "stopped"
    assert sent["live"]["strategies"][0]["paused"]["by"] == "portal"  # Resume both removes the pause and starts it
    assert validate(sent, "hk-options", 1150)["live"]["status"] == "stopped"


def test_the_worker_offers_reactivation_when_only_the_live_code_changed_and_reconciliation_after_an_unknown_order(tmp_path, monkeypatch):
    from pmarb import worker_monitor
    from pmarb.registry import load
    from portal.telemetry import validate

    record = {r.id: r for r in load(Path(__file__).parent / "data" / "registry" / "strategies")}["opt1"]
    pin = {"id": "opt1", "kind": record.kind, "version": record.version, "params": record.params}
    order = {"request": {"side": "BUY"}, "shares_before": 0, "wallet_cash": 1}
    for name, version, code, halt, pending in (
            ("opt1", record.version, "0" * 16, "", None),  # only the live code changed
            ("opt2", record.version, record.live_version, "", None),  # nothing changed
            ("opt3", "1" * 16, "0" * 16, "", None),  # the strategy changed
            ("opt4", record.version, "0" * 16, worker_monitor.UNKNOWN, order),  # halted on an order of unknown outcome
            ("opt5", record.version, record.live_version, "loss limit reached", None)):
        directory = tmp_path / "live" / name
        directory.mkdir(parents=True)
        journal = Journal(directory / "options.sqlite")
        journal.save({"run": f"{name}-live-1", "positions": {}, "pending": pending, "halt": halt, "funding": 100_000_000,
                      "peak": 100_000_000, "plan": {"tier": 1}, "code": code, "strategy": {**pin, "version": version}},
                     "equity", {"equity": 100.0, "ts": 1140, "version": code})
        journal.close()
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150)
    live = record.live_version
    assert [(s["name"], s["reactivate"], s["reconcile"], s["halt"]) for s in sent["live"]["strategies"]] == [
        ("opt1", live, None, None), ("opt2", None, None, None), ("opt3", None, None, None),
        ("opt4", live, live, worker_monitor.UNKNOWN), ("opt5", None, None, "loss limit reached")]
    assert validate(sent, "hk-options", 1150)
    sent["live"]["strategies"][4]["halt"] = "line\nbreak"
    with pytest.raises(ValueError, match="invalid strategy summary"):
        validate(sent, "hk-options", 1150)
    sent["live"]["strategies"][4]["halt"] = None
    sent["live"]["strategies"][0]["reactivate"] = "<b>"
    with pytest.raises(ValueError, match="invalid strategy version"):
        validate(sent, "hk-options", 1150)


def test_the_image_gets_every_portal_file():
    """The Dockerfile copies each portal file, and .dockerignore, which ignores everything it does not name, names each one."""
    folder = Path(portal.__file__).parent
    copy = next(line for line in (folder / "Dockerfile").read_text().splitlines() if line.startswith("COPY "))
    copied = set(copy.split()[1:-1])
    rules = (folder / ".dockerignore").read_text().split()
    assert rules[0] == "*" and all(rule.startswith("!") for rule in rules[1:])
    assert copied == {rule[1:] for rule in rules[1:]}
    assert copied == {path.name for path in folder.iterdir() if path.is_file() and not path.name.startswith(".")} - {"Dockerfile"}


def test_a_live_tiers_trial_is_followed_through_the_worker_heartbeat(tmp_path):
    sources = registry_sources(tmp_path)
    live_trial = {"id": "opt1-t1", "run": "opt1", "service": "hk-worker", "version": "b" * 16, "start_ts": 300,
                  "tier": 1, "current_capital": 100, "max_drawdown": 10}
    sources.registry = Mock(side_effect=lambda key: {**REGISTRY, "trials": [*REGISTRY["trials"], live_trial]})
    summary = {"name": "opt1", "run": "opt1-live-1", "status": "running", "pnl": 1.0, "exposure": 0, "drawdown": 0,
               "last_fill": None, "tier": 1, "latest": {"ts": 340, "equity": 101.0, "version": "b" * 16}}
    sources.live = Mock(return_value={"strategies": [summary], "worker": {"fresh": True, "preflight": {"status": "eligible"}}})
    result = sources.trials("original", None, "equity")
    assert result["trial"]["id"] == "opt1-t1" and result["run"] == "opt1" and result["venue"] == {"status": "eligible"}
    assert result["trial_run"] == {"key": "live", "service": "hk-worker", "run": "opt1", "status": "running",
                                   "latest": summary["latest"], "strategy": {"version": "b" * 16}}
    sources.live = Mock(return_value={"strategies": []})
    assert sources.trials("original", None, "equity")["trial_run"] is None


def test_the_heartbeat_may_carry_each_strategys_code_version():
    from portal.telemetry import validate

    row = {"name": "opt1", "run": "opt1-live-1", "status": "running", "pnl": 1.0, "exposure": 0, "drawdown": 0,
           "last_fill": None, "tier": 1, "latest": {"ts": 1000, "equity": 101.0}}
    payload = {"worker": "hk-options", "sent_at": 1000, "preflight": {"status": "eligible", "country": "HK"},
               "live": {"status": "running", "strategies": [row], "orders": [], "equity": []}}
    assert validate(payload, "hk-options", 1000)  # a worker on the previous code
    row["latest"]["version"] = "a05294e23488eb42"
    assert validate(payload, "hk-options", 1000)
    for bad in ("<script>", "", 7):
        row["latest"]["version"] = bad
        with pytest.raises(ValueError, match="invalid strategy version"):
            validate(payload, "hk-options", 1000)


def test_a_pause_asked_on_the_portal_reaches_the_worker_and_only_ever_pauses(tmp_path, monkeypatch):
    from pmarb import worker_monitor

    token = "a-unique-monitoring-token-longer-than-24"
    clock = [1100]
    worker_data = tmp_path / "worker"
    (worker_data / "live" / "opt1").mkdir(parents=True)
    journal = Journal(worker_data / "live" / "opt1" / "options.sqlite")
    journal.save({"run": "opt1-live-1", "positions": {}, "pending": None, "halt": "", "funding": 100_000_000,
                  "peak": 100_000_000, "plan": {"tier": 1}}, "equity", {"equity": 100.0, "ts": 1090, "version": "c" * 16})
    journal.close()
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    sources = Sources(tmp_path / "portal", {"PORTAL_WORKER_ID": "hk-options", "PORTAL_WORKER_TOKEN": token},
                      clock=lambda: clock[0])
    (tmp_path / "portal").mkdir()
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sources, "portal-password"))
    thread = Thread(target=server.serve_forever)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    operator = ("operator", "portal-password")
    action = {"X-Portal-Action": "pause", "Sec-Fetch-Site": "same-origin"}

    def heartbeat():
        sent = worker_monitor.snapshot(worker_data, "hk-options", "HK", clock[0])
        answer = requests.post(origin + "/api/worker-telemetry", json=sent, timeout=2,
                               headers={"Authorization": "Bearer " + token}).json()
        return sent, answer, worker_monitor.apply_pauses(worker_data, answer["pause"], clock[0])

    try:
        heartbeat()
        pause = lambda name, **headers: requests.post(origin + "/api/pause", json={"strategy": name}, auth=operator,
                                                      headers={**action, **headers}, timeout=2)
        assert requests.post(origin + "/api/pause", json={"strategy": "opt1"}, headers=action, timeout=2).status_code == 401
        assert requests.post(origin + "/api/pause", json={"strategy": "opt1"}, auth=operator, timeout=2).status_code == 403
        assert pause("opt1", **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert pause("opt1", **{"Sec-Fetch-Site": "same-origin", "Origin": "https://elsewhere.example"}).status_code == 403
        assert pause("opt9").status_code == 400  # the worker reports no such strategy
        assert pause("opt1").json() == {"strategy": "opt1", "requested_at": 1100}
        assert requests.get(origin + "/api/live", auth=operator, timeout=2).json()["pause_requests"] == {"opt1": 1100}

        clock[0] = 1130
        _, answer, paused = heartbeat()  # the next heartbeat carries the request and the monitor applies it
        assert answer["pause"] == [{"strategy": "opt1", "requested_at": 1100}] and paused == ["opt1"]
        assert json.loads((worker_data / "live" / "opt1" / "PAUSE").read_text()) == {
            "by": "portal", "requested_at": 1100, "since": 1130}
        clock[0] = 1160
        sent, answer, paused = heartbeat()  # it reports the pause, so the request is done
        assert sent["live"]["strategies"][0]["status"] == "paused" and sent["live"]["status"] == "paused"
        assert sent["live"]["strategies"][0]["paused"] == {"by": "portal", "requested_at": 1100, "since": 1130}
        assert answer["pause"] == [] and paused == []
        live = requests.get(origin + "/api/live", auth=operator, timeout=2).json()
        assert live["pause_requests"] == {} and live["strategies"][0]["status"] == "paused"
        assert worker_monitor.apply_pauses(worker_data, [{"strategy": "../x", "requested_at": 1},
                                                         {"strategy": "opt2", "requested_at": 1}], 1170) == []
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_signed_actions_are_relayed_to_the_worker_until_it_reports_them(tmp_path):
    import base64
    import hashlib

    from Crypto.PublicKey import ECC

    from portal import telemetry

    token = "a-unique-monitoring-token-longer-than-24"
    clock = [1000]
    sources = Sources(tmp_path, {"PORTAL_WORKER_ID": "hk-options", "PORTAL_WORKER_TOKEN": token}, clock=lambda: clock[0])
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sources, "portal-password"))
    thread = Thread(target=server.serve_forever)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    operator = ("operator", "portal-password")
    b64 = lambda data: base64.urlsafe_b64encode(data).rstrip(b"=").decode()
    key = b64(ECC.generate(curve="P-256").public_key().export_key(format="DER"))
    text = json.dumps({"kind": "promote", "strategy": "opt1", "tier": 1, "capital": 100, "loss_limit": 20,
                       "basis": "manual", "reason": "r", "issued_at": 1000, "nonce": "n" * 24})
    signature = {"credential_id": b64(b"credential-0001-xyz"), "authenticator_data": "AAAA", "client_data": "AAAA",
                 "signature": "AAAA"}
    page = {"Sec-Fetch-Site": "same-origin"}

    def post(path, body, action, **headers):
        return requests.post(origin + path, json=body, auth=operator, timeout=2,
                             headers={**page, "X-Portal-Action": action, **headers})

    def heartbeat(results=()):
        payload = {"worker": "hk-options", "sent_at": clock[0], "preflight": {"status": "eligible", "country": "HK"},
                   "live": {"status": "unconfigured", "strategies": [], "orders": [], "equity": []},
                   "operator": {"passkey": {"credential_id": signature["credential_id"]}, "results": list(results)}}
        return requests.post(origin + "/api/worker-telemetry", json=payload, timeout=2,
                             headers={"Authorization": "Bearer " + token}).json()

    try:
        assert requests.post(origin + "/api/passkey", json={}, headers={**page, "X-Portal-Action": "passkey"},
                             timeout=2).status_code == 401
        assert post("/api/passkey", {"credential_id": signature["credential_id"], "public_key": key}, "pause").status_code == 403
        assert post("/api/passkey", {"credential_id": "c" * 22, "public_key": b64(b"rsa" * 30)}, "passkey").status_code == 400
        registered = post("/api/passkey", {"credential_id": signature["credential_id"], "public_key": key}, "passkey").json()
        view = requests.get(origin + "/api/operator", auth=operator, timeout=2).json()
        assert view["registered"]["fingerprint"] == registered["fingerprint"] == telemetry.fingerprint(key)
        assert view["passkey"] is None and view["pending"] == [] and view["connected"] is False

        assert post("/api/action", {"action": text, "assertion": signature}, "operate",
                    **{"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert post("/api/action", {"action": text.replace("promote", "withdraw"), "assertion": signature},
                    "operate").status_code == 400
        assert post("/api/action", {"action": text, "assertion": {**signature, "extra": "x"}}, "operate").status_code == 400
        sent = post("/api/action", {"action": text, "assertion": signature}, "operate").json()
        assert sent == {"id": hashlib.sha256(text.encode()).hexdigest()}
        assert post("/api/action", {"action": text, "assertion": signature}, "operate").status_code == 409

        answer = heartbeat()  # the worker gets the signed text and signature exactly as the browser sent them
        assert answer["actions"] == [{"id": sent["id"], "action": text, "assertion": signature}]
        view = requests.get(origin + "/api/operator", auth=operator, timeout=2).json()
        assert view["passkey"] == {"credential_id": signature["credential_id"]} and view["connected"] is True
        assert view["pending"] == [{"id": sent["id"], "kind": "promote", "strategy": "opt1", "created_at": 1000}]

        clock[0] = 1030
        done = {"id": sent["id"], "kind": "promote", "subject": "opt1", "status": "done", "detail": "Tier 1 is live.", "at": 1020}
        assert heartbeat([done])["actions"] == []
        view = requests.get(origin + "/api/operator", auth=operator, timeout=2).json()
        assert view["pending"] == [] and view["results"] == [done]
        for bad in ({**done, "status": "maybe"}, {**done, "id": "x"}, {**done, "detail": "d" * 401}, {**done, "extra": 1}):
            assert "error" in heartbeat([bad])

        for n in range(10):
            post("/api/action", {"action": text.replace("n" * 24, f"{n:0>24}"), "assertion": signature}, "operate")
        assert post("/api/action", {"action": text.replace("n" * 24, "z" * 24), "assertion": signature},
                    "operate").status_code == 429
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_each_strategy_offers_its_next_tier_on_an_approval_a_qualifying_trial_or_a_reason():
    from portal.sources import plans

    view = {"records": [{"id": "opt1", "kind": "options", "stage": "paper"}, {"id": "farm2", "kind": "farm", "stage": "paper"},
                        {"id": "run2", "kind": "spread", "stage": "retired"}],
            "trials": [{"id": "opt1-w2", "run": "opt1", "tier": 0, "start_ts": 0, "duration_s": 10},
                       {"id": "opt1-w3", "run": "opt1", "tier": 0, "start_ts": 100, "duration_s": 100},
                       {"id": "farm2-w1", "run": "farm2", "tier": 0, "start_ts": 100, "duration_s": 1000}],
            "reports": {"opt1-w2": {"status": "failed"}, "opt1-w3": {"status": "eligible"}}, "approvals": {}}
    assert plans(view, [], 300) == {
        "opt1": {"tier": 0, "next": 1, "bases": [{"basis": "opt1-w3", "name": "opt1-w3"}, {"basis": "manual", "name": None}],
                 "trial": True, "live": False},
        "farm2": {"tier": 0, "next": None, "bases": [], "trial": False, "live": False}}  # farm2's trial is still open
    view["approvals"] = {"opt1-w3": {"qualified_run": "opt1", "tier": 1, "capital_limit": 100, "loss_limit": 20}}
    assert plans(view, [], 300)["opt1"]["bases"] == [{"basis": "opt1-w3", "name": "opt1-w3", "capital": 100,
                                                      "loss_limit": 20, "reason": None}]
    live = plans({**view, "records": [{"id": "opt1", "kind": "options", "stage": "live"}]}, [{"name": "opt1", "tier": 1}], 300)
    assert live["opt1"]["next"] == 2 and live["opt1"]["bases"] == [{"basis": "manual", "name": None}] and live["opt1"]["live"]


def book(directory, name, start, allocations, equity, outcomes=(), positions=None):
    """A live journal as the runner writes it: activations with the capital they allocated, equity rows and fills."""
    directory.mkdir(parents=True)
    journal = Journal(directory / "options.sqlite")
    state = {"run": f"{name}-live-{start}", "positions": positions or {}, "pending": None, "halt": "", "peak": 0,
             "funding": 0, "cash": 0, "plan": {"tier": 1, "capital_limit": 100, "loss_limit": 50}}
    events = [("activation", {"plan": state["plan"], "allocated": amount * 1_000_000}, at) for at, amount in allocations]
    events += [("equity", {"ts": ts, "equity": value, "version": "c" * 16}, ts) for ts, value in equity]
    events += [("order_outcome", outcome, outcome["ts"]) for outcome in outcomes]
    for kind, event, at in sorted(events, key=lambda item: (item[2], item[0] != "activation")):
        if kind == "activation":
            state["funding"] += event["allocated"]
            state["peak"] += event["allocated"]
            state["cash"] += event["allocated"]
        if kind == "equity":
            state["peak"] = max(state["peak"], int(event["equity"] * 1_000_000))
        journal.save(state, kind, event)
    journal.close()


def fill(ts, condition, side, shares, cash):
    return {"ts": ts, "condition": condition, "token": "t", "side": side, "price": 0.5, "amount": 0, "reserve": 0,
            "receipt": {}, "cash_delta": int(cash * 1_000_000), "shares_delta": int(shares * 1_000_000), "status": "settled"}


def test_the_worker_reports_each_book_with_its_trades_positions_and_pnl_against_its_allocations(tmp_path, monkeypatch):
    from pmarb import worker_monitor
    from portal.telemetry import validate

    held = {"m3": {"token": "y3", "shares": 4_000_000, "cost": 2_000_000, "mark": 2_600_000, "yes": True,
                   "target": {"question": "Will Bitcoin\nbe above $100k?", "slug": "btc"}}}
    book(tmp_path / "live" / "opt1", "opt1", 1000, [(1000, 100), (1100, 150)],
         [(1000, 100.0), (1050, 101.0), (1100, 251.0), (1150, 252.5)],
         [fill(1010, "m1", "BUY", 10, -4), fill(1020, "m1", "SELL", -10, 5),       # won: $1
          fill(1030, "m2", "BUY", 5, -3), fill(1040, "m2", "REDEEM", -5, 0),        # lost: $3
          fill(1120, "m3", "BUY", 4, -2)], held)
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1160)
    (summary,) = validate(sent, "hk-options", 1160)["live"]["strategies"]
    assert summary["trades"] == {"fills": 4, "closed": 2, "won": 1}
    assert (summary["funding"], summary["pnl"], summary["since"], summary["open"]) == (250.0, 2.5, 1000, 1)
    assert summary["positions"] == [{"market": "Will Bitcoin be above $100k?", "side": "yes", "shares": 4.0,
                                     "cost": 2.0, "value": 2.6}]
    assert summary["unrealized"] == 0.6 and summary["capital"] == 100 and summary["loss_limit"] == 50
    # each row's P&L is against the capital allocated when it was taken: $100, then $250 from 1100
    assert summary["recent"] == [[1000, 100.0, 0.0], [1050, 101.0, 1.0], [1100, 251.0, 1.0], [1150, 252.5, 2.5]]

    for change, message in (({"market": "line\nbreak"}, "invalid position summary"),
                            ({"side": "both"}, "invalid position summary")):
        bad = json.loads(json.dumps(sent))
        bad["live"]["strategies"][0]["positions"][0].update(change)
        with pytest.raises(ValueError, match=message):
            validate(bad, "hk-options", 1160)
    bad = json.loads(json.dumps(sent))
    bad["live"]["strategies"][0]["recent"] *= 31
    with pytest.raises(ValueError, match="too many monitoring rows"):
        validate(bad, "hk-options", 1160)
    bad["live"]["strategies"][0]["wallet"] = "0xprivate"
    with pytest.raises(ValueError, match="unexpected monitoring fields"):
        validate(bad, "hk-options", 1160)


def test_history_is_kept_per_minute_and_charted_on_one_grid_with_the_total():
    from portal.sources import charted

    rows = {"opt1": [(1000, 100.0, 0.0), (1100, 101.0, 1.0), (1300, 103.0, 3.0)],
            "opt2": [(1200, 50.0, 0.0), (1300, 49.0, -1.0)]}
    chart = charted(rows, {}, ["opt2", "opt1"], None, 1300, points=300)
    assert chart["ts"] == [1000, 1100, 1200, 1300] and chart["order"] == ["opt2", "opt1"]
    assert chart["series"]["opt1"]["pnl"] == [0.0, 1.0, 1.0, 3.0]  # carried forward at 1200
    assert chart["series"]["opt2"]["pnl"] == [None, None, 0.0, -1.0]  # not yet started
    assert chart["total"]["pnl"] == [0.0, 1.0, 1.0, 2.0] and chart["total"]["equity"] == [100.0, 101.0, 151.0, 152.0]
    windowed = charted({"opt2": [(1300, 49.0, -1.0)]}, {"opt1": (1100, 101.0, 1.0)}, ["opt1", "opt2"], 1250, 1300)
    assert windowed["ts"] == [1250, 1300] and windowed["series"]["opt1"]["pnl"] == [1.0, 1.0]
    assert windowed["total"]["pnl"] == [1.0, 0.0]
    thinned = charted({"opt1": [(t, 100.0, t / 100) for t in range(0, 100_000, 20)]}, {}, ["opt1"], None, 100_000, points=50)
    assert len(thinned["ts"]) <= 51 and thinned["series"]["opt1"]["pnl"][-1] == 999.8


def test_the_live_view_charts_the_heartbeats_history_over_the_chosen_range(tmp_path):
    from portal import telemetry

    token = "a-unique-monitoring-token-longer-than-24"
    clock = [100_000]
    sources = Sources(tmp_path, {"PORTAL_WORKER_ID": "hk-options", "PORTAL_WORKER_TOKEN": token}, clock=lambda: clock[0])
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(sources, "portal-password"))
    thread = Thread(target=server.serve_forever)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    summary = {"name": "opt1", "run": "opt1-live-1", "status": "running", "pnl": 2.0, "exposure": 0, "drawdown": 0,
               "last_fill": None, "tier": 1, "latest": {"ts": 99_990, "equity": 102.0}, "funding": 100.0, "cash": 102.0}

    def beat(at, recent):
        clock[0] = at
        payload = {"worker": "hk-options", "sent_at": at, "preflight": {"status": "eligible", "country": "HK"},
                   "live": {"status": "running", "orders": [], "equity": [],
                            "strategies": [{**summary, "recent": recent,
                                            "latest": {"ts": recent[-1][0], "equity": recent[-1][1]}}]}}
        answer = requests.post(origin + "/api/worker-telemetry", json=payload, timeout=2,
                               headers={"Authorization": "Bearer " + token})
        assert answer.json()["accepted"]

    try:
        beat(10_000, [[9_990, 100.0, 0.0]])
        beat(100_000, [[99_900, 101.0, 1.0], [99_920, 101.5, 1.5], [99_990, 102.0, 2.0]])  # 99_900 and 99_920: one minute
        path = tmp_path / "worker-telemetry.sqlite"
        rows, before, order = telemetry.history(path, "hk-options", None)
        assert rows == {"opt1": [(9_990, 100.0, 0.0), (99_920, 101.5, 1.5), (99_990, 102.0, 2.0)]} and order == ["opt1"]
        auth = ("operator", "portal-password")
        day = requests.get(origin + "/api/live?range=24h", auth=auth, timeout=2).json()
        assert "recent" not in day["strategies"][0]
        history = day["history"]
        assert history["range"] == "24h" and history["start"] == 100_000 - 86_400
        assert history["series"]["opt1"]["pnl"] == [0.0, 2.0]  # carried in from before the range; one 288 s bucket
        hour = requests.get(origin + "/api/live?range=1h", auth=auth, timeout=2).json()["history"]
        assert hour["series"]["opt1"]["pnl"] == [0.0, 1.5, 2.0] and hour["ts"][0] == 96_400
        assert requests.get(origin + "/api/live?range=forever", auth=auth, timeout=2).status_code == 400
        assert len(requests.get(origin + "/api/live?range=all", auth=auth, timeout=2).json()["history"]["ts"]) == 3
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
