import json
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest
import requests

from pmarb.live_options import Journal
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
    sources.paper_run = Mock(side_effect=lambda key, run, view, aliases=(): {"key": key, "run": run, "view": view})
    sources.registry = Mock(side_effect=lambda key: REGISTRY if key == "original" else None)
    return sources


def test_trials_come_from_the_registry_and_follow_the_trials_own_run(tmp_path):
    sources = registry_sources(tmp_path)
    result = sources.trials("isolated", "farm", "activity", "opt1-w2")
    assert result["run"] == "farm2" and result["runs"][1] == {"key": "isolated", "run": "farm2", "view": "activity"}
    assert result["trial_run"] == {"key": "original", "run": "opt1", "view": "summary"}
    assert result["trials"] == ["opt1-w2", "opt1-w3"] and result["trial"]["id"] == "opt1-w2"
    assert result["evidence"] == {"status": "eligible", "net_pnl": 5.0, "max_drawdown": 1.0, "reasons": [], "pnl": 3.5}
    assert result["approval"]["capital_limit"] == 100 and result["services"]["original"]["running"] == ["farm2", "opt1"]
    assert [e["subject"] for e in result["log"]][:2] == ["s11", "s10"] and len(result["log"]) == 10


def test_a_service_on_older_code_is_asked_for_a_record_by_its_aliases(tmp_path):
    sources = registry_sources(tmp_path)
    sources.trials("original", "opt1", "equity")
    calls = {call.args[0]: call.args[3] for call in sources.paper_run.call_args_list}
    assert calls == {"original": [], "isolated": ["options"]}  # only "original" serves a registry

    class Old(Sources):  # serves "options" and answers 404 for "opt1", like the status API before the registry
        def paper_request(self, origin, token, route, run, **query):
            from urllib.error import HTTPError
            if run != "options":
                raise HTTPError(origin, 404, "unknown run", {}, None)
            return {"latest": {"ts": 140, "equity": 1.0}, "halted": False} if route == "status" else [{"ts": 140}]

    old = Old(tmp_path, {"PORTAL_ORIGINAL_URL": "http://127.0.0.1:1", "PORTAL_ORIGINAL_TOKEN": "t"}, clock=lambda: 150)
    run = old.paper_run("original", "opt1", "equity", ["options"])
    assert (run["run"], run["status"], run["equity"]) == ("opt1", "running", [{"ts": 140}])
    assert old.paper_run("original", "opt1", "equity")["status"] == "unavailable"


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


def test_refuses_cleartext_public_paper_source(tmp_path):
    sources = Sources(tmp_path, {})
    with pytest.raises(ValueError, match="private or HTTPS"):
        sources.paper_request("http://public.example", "secret", "status", "options")


def test_portal_requires_auth_for_html_and_data(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(Sources(tmp_path, {}), "test-token"))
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
        assert requests.post(route, json=payload, headers=monitor, timeout=2).json() == {"accepted": True}
        assert requests.post(route, json=payload, headers=monitor, timeout=2).json() == {"accepted": False}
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
                         "equity", {"equity": equity, "ts": ts})
        journal.close()
    (tmp_path / "live" / "opt3").mkdir()  # a strategy directory before activation has no journal
    data = Sources(tmp_path, {}, clock=lambda: 1150).live()
    assert [(s["name"], s["pnl"], s["status"]) for s in data["strategies"]] == [("opt1", 2.0, "running"),
                                                                              ("opt2", -1.0, "running")]
    assert data["equity"] == [{"ts": 1050, "equity": 150.0}, {"ts": 1100, "equity": 151.0}] and data["status"] == "running"
    monkeypatch.setattr(worker_monitor, "preflight", lambda country: {"status": "eligible", "country": "HK"})
    sent = worker_monitor.snapshot(tmp_path, "hk-options", "HK", 1150)  # what the worker sends the portal
    assert validate(sent, "hk-options", 1150)["live"]["strategies"][1]["name"] == "opt2"
    sent["live"]["strategies"][0]["name"] = "../opt1"
    with pytest.raises(ValueError, match="invalid strategy summary"):
        validate(sent, "hk-options", 1150)
