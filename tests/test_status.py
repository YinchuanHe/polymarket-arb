import json
import urllib.error
import urllib.request

import pytest

from pmarb.paper import Config
from pmarb.status import serve


@pytest.fixture
def server(tmp_path):
    (tmp_path / "state.json").write_text(json.dumps({
        "started": 100, "halted": False,
        "books": [
            {"slug": "a", "question": "A?", "category": "economics", "pos": 10.0, "cash": -4.0,
             "orders": {"bid": {"side": "bid", "price": 0.4, "size": 50, "queue": 100, "ts": 1}},
             "last_mid": 0.41, "cooldown_until": 0, "active": True, "seen": ["0xabc"], "condition_id": "0x1"},
            {"slug": "gone", "question": "G?", "category": "sports", "pos": 0.0, "cash": 0.0, "orders": {},
             "last_mid": 0.5, "cooldown_until": 0, "active": False, "seen": [], "condition_id": "0x2"},
            {"slug": "closed", "question": "C?", "category": "politics", "pos": 0.0, "cash": 2.5, "orders": {},
             "last_mid": 0.5, "cooldown_until": 0, "active": False, "seen": [], "condition_id": "0x3"},
        ],
    }))
    (tmp_path / "equity.jsonl").write_text('{"ts": 1, "equity": 1000}\n{"ts": 2, "equity": 1001.5}\n')
    (tmp_path / "fills.jsonl").write_text('{"ts": 1, "slug": "a"}\n{"ts": 5, "slug": "a"}\n')
    srv = serve(tmp_path, Config(), "s3cret", 0, host="127.0.0.1")
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def get(url, token=None):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # talk to localhost directly
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_health_is_open_and_everything_else_needs_the_token(server):
    assert get(server + "/health") == (200, "ok")
    assert get(server + "/status")[0] == 401
    assert get(server + "/fills", "wrong")[0] == 401


def test_status_shows_live_books_without_internals(server):
    code, body = get(server + "/status", "s3cret")
    data = json.loads(body)
    assert code == 200 and data["latest"]["equity"] == 1001.5 and data["config"]["quote_usd"] == 20.0
    assert [b["slug"] for b in data["books"]] == ["a", "closed"]  # a market that never traded is left out; one closed at a profit stays
    assert "seen" not in data["books"][0]


def test_rows_can_be_fetched_incrementally(server):
    assert json.loads(get(server + "/fills?since=1", "s3cret")[1]) == [{"ts": 5, "slug": "a"}]
    assert len(json.loads(get(server + "/equity?limit=1", "s3cret")[1])) == 1
    assert get(server + "/fills?since=abc", "s3cret")[0] == 400
    assert get(server + "/nope", "s3cret")[0] == 404


def test_rows_can_be_paged_oldest_first(server):
    assert json.loads(get(server + "/equity?limit=1", "s3cret")[1]) == [{"ts": 2, "equity": 1001.5}]
    assert json.loads(get(server + "/equity?limit=1&order=asc", "s3cret")[1]) == [{"ts": 1, "equity": 1000}]
    assert json.loads(get(server + "/fills?since=0&order=asc", "s3cret")[1])[0]["ts"] == 1
    assert get(server + "/fills?order=sideways", "s3cret")[0] == 400
    assert get(server + "/registry", "s3cret")[0] == 404  # served only by a registry-backed service


def test_a_second_run_is_served_under_its_name(tmp_path):
    main, farm = tmp_path / "main", tmp_path / "farm"
    for d, pnl in ((main, 1.0), (farm, 2.0)):
        d.mkdir()
        (d / "equity.jsonl").write_text(json.dumps({"ts": 1, "pnl": pnl}) + "\n")
    srv = serve(main, Config(), "s3cret", 0, host="127.0.0.1", runs={"farm": (farm, Config(strategy="farm"))})
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert json.loads(get(url + "/status", "s3cret")[1])["latest"]["pnl"] == 1.0
        farm_status = json.loads(get(url + "/status?run=farm", "s3cret")[1])
        assert farm_status["latest"]["pnl"] == 2.0 and farm_status["config"]["strategy"] == "farm"
        assert json.loads(get(url + "/equity?run=farm", "s3cret")[1]) == [{"ts": 1, "pnl": 2.0}]
        assert get(url + "/status?run=nope", "s3cret")[0] == 404
    finally:
        srv.shutdown()


def test_refuses_to_start_without_a_token(tmp_path):
    with pytest.raises(ValueError):
        serve(tmp_path, Config(), "", 0)
