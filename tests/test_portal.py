import json
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import Mock

import pytest
import requests

from pmarb.live_options import Journal
from portal.server import make_handler
from portal.sources import Sources


def test_selected_farm_does_not_replace_original_options_trial(tmp_path):
    sources = Sources(tmp_path, {}, clock=lambda: 150)
    source = Mock(side_effect=lambda key, run, view: {"key": key, "run": run, "view": view})
    sources.paper_run = source
    result = sources.trials("isolated", "farm", "activity")
    assert result["original"]["run"] == "options"
    assert result["runs"][1] == {"key": "isolated", "run": "farm", "view": "activity"}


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
        assert requests.get(url + "/api/trials?run=not-a-strategy", auth=credentials, timeout=2).status_code == 400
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
