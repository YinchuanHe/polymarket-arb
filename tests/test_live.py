import json
import time

import pytest

import urllib.error
import urllib.request

from pmarb.live import DryBroker, Live, LiveConfig, location_allowed, make_broker, report, serve

CFG = LiveConfig()


class Exchange:
    """Public market data for two rewarded markets: one normally quoted, one with an empty book."""

    def __init__(self):
        self.mid = 0.405

    def top_markets(self, n):
        base = {"acceptingOrders": True, "feesEnabled": True, "feeType": "economics_fees", "endDate": "2099-01-01T00:00:00Z",
                "rewardsMaxSpread": 4.5, "rewardsMinSize": 40, "orderPriceMinTickSize": 0.01, "orderMinSize": 5}
        return [{**base, "conditionId": "0xa", "slug": "normal", "events": [{"id": "e1"}], "clobTokenIds": '["ya", "na"]',
                 "clobRewards": [{"rewardsDailyRate": 100}]},
                {**base, "conditionId": "0xb", "slug": "deserted", "events": [{"id": "e2"}], "clobTokenIds": '["yb", "nb"]',
                 "clobRewards": [{"rewardsDailyRate": 500}]}]

    def books(self, tokens):
        b, a = round(self.mid - 0.005, 3), round(self.mid + 0.005, 3)
        out = {"ya": {"bids": [(b, 900.0), (round(b - 0.02, 3), 400.0)], "asks": [(a, 900.0), (round(a + 0.02, 3), 400.0)], "ts": 0},
               "yb": {"bids": [(0.20, 5.0)], "asks": [(0.60, 5.0)], "ts": 0}}
        return {t: out[t] for t in tokens if t in out}


class FakeBroker(DryBroker):
    """Records what would reach the exchange and lets a test fill or reject orders."""

    live = True

    def __init__(self):
        super().__init__()
        self.placed, self.cancelled, self.fills, self.reject = [], [], {}, False

    def place(self, token, price, size, expiration):
        if self.reject:
            return None, "rejected: would cross"
        order_id, _ = super().place(token, price, size, expiration)
        self.placed.append({"id": order_id, "token": token, "price": price, "size": size, "expiration": expiration})
        return order_id, "live"

    def cancel(self, order_ids):
        self.cancelled += order_ids
        return set(order_ids)

    def order(self, order_id):
        got = self.fills.get(order_id, 0.0)
        size = next(float(o["size"]) for o in self.placed if o["id"] == order_id)
        return {"status": "matched" if got >= size else "canceled" if order_id in self.cancelled else "live", "matched": got}

    def scoring(self, order_ids):
        return {i: True for i in order_ids}

    def earnings(self, date):
        return 1.25


def trader(tmp_path, cfg=CFG, broker=None):
    return Live(Exchange(), broker or FakeBroker(), cfg, tmp_path)


def test_nothing_is_live_unless_asked_twice_and_the_location_allows_it():
    allowed = lambda url, timeout: type("R", (), {"json": lambda self: {"blocked": False, "country": "HK", "region": "HK"}})()
    blocked = lambda url, timeout: type("R", (), {"json": lambda self: {"blocked": True, "country": "US", "region": "VA"}})()
    assert isinstance(make_broker(False, env={"PMARB_LIVE": "yes"}), DryBroker)
    with pytest.raises(SystemExit, match="PMARB_LIVE"):
        make_broker(True, env={}, get=allowed)
    with pytest.raises(SystemExit, match="restricts"):
        make_broker(True, env={"PMARB_LIVE": "yes"}, get=blocked)
    with pytest.raises(SystemExit, match="credentials|polymarket"):  # allowed, but no keys (or no SDK) here
        try:
            make_broker(True, env={"PMARB_LIVE": "yes"}, get=allowed)
        except ImportError as e:
            raise SystemExit(f"polymarket package missing: {e}")
    assert location_allowed(blocked)[0] is False
    broken = lambda url, timeout: (_ for _ in ()).throw(OSError("down"))
    assert location_allowed(broken)[0] is False  # no answer counts as no


def test_limits_have_hard_ceilings():
    with pytest.raises(ValueError):
        LiveConfig(budget_usd=5000)
    with pytest.raises(ValueError):
        LiveConfig(order_usd=80)
    with pytest.raises(ValueError):
        LiveConfig(max_pos_usd=500)


def test_quotes_are_two_post_only_buys_that_expire(tmp_path):
    t = trader(tmp_path)
    snap = t.cycle()
    placed = t.broker.placed
    assert [(o["token"], o["price"], o["size"]) for o in placed] == [("ya", "0.38", "40"), ("na", "0.57", "40")]  # ask 0.43 is a NO bid at 0.57
    now = time.time()
    assert all(now + 60 + CFG.lifetime_s - 5 <= o["expiration"] <= now + 60 + CFG.lifetime_s + 5 for o in placed)
    assert snap["resting"] == 2 and snap["committed"] == round(40 * 0.38 + 40 * 0.57, 2)
    assert "deserted" not in {b.slug for b in t.books.values()}  # we would be the whole book there


def test_orders_stay_put_then_refresh_before_they_expire(tmp_path):
    t = trader(tmp_path)
    t.cycle()
    t.cycle()
    assert len(t.broker.placed) == 2 and not t.broker.cancelled  # nothing moved: no churn
    for o in t.orders.values():
        o.expires = int(time.time()) + CFG.refresh_s - 1
    t.cycle()
    assert len(t.broker.cancelled) == 2 and len(t.broker.placed) == 4 and len(t.orders) == 2


def test_fills_build_a_position_and_a_full_one_stops_adding(tmp_path):
    t = trader(tmp_path, LiveConfig(max_pos_usd=15))
    t.cycle()
    yes_order = next(i for i, o in t.orders.items() if o.outcome == "yes")
    t.broker.fills[yes_order] = 40.0  # our YES bid is hit in full
    t.cycle()
    book = t.books["0xa"]
    assert book.yes_shares == 40 and book.cost == pytest.approx(15.2)
    assert {o.outcome for o in t.orders.values()} == {"no"}  # long and over the limit: only the reducing side rests
    rows = [json.loads(line) for line in (tmp_path / "fills.jsonl").read_text().splitlines()]
    assert [(r["outcome"], r["price"], r["shares"]) for r in rows] == [("yes", 0.38, 40.0)]


def test_the_budget_caps_what_can_rest(tmp_path):
    t = trader(tmp_path, LiveConfig(budget_usd=30, max_pos_usd=30, stop_loss_usd=10))
    t.cycle()
    assert t.committed() <= 30 and len(t.orders) <= 1  # the pair needs $38, which the selection refuses outright
    assert t.broker.placed == []


def test_a_loss_beyond_the_stop_cancels_everything_and_stays_halted(tmp_path):
    ex = Exchange()
    t = Live(ex, FakeBroker(), LiveConfig(stop_loss_usd=5, max_pos_usd=100), tmp_path)
    t.cycle()
    yes_order = next(i for i, o in t.orders.items() if o.outcome == "yes")
    t.broker.fills[yes_order] = 40.0
    ex.mid = 0.205  # the market collapses: 40 shares bought at 0.38 are worth about 0.2
    snap = t.cycle()
    assert snap["halted"].startswith("stop-loss") and t.orders == {}
    placed = len(t.broker.placed)
    t.cycle()
    assert len(t.broker.placed) == placed  # halted: nothing new
    assert Live(ex, FakeBroker(), CFG, tmp_path).halted.startswith("stop-loss")  # and a restart remembers it


def test_a_stop_file_cancels_and_halts(tmp_path):
    t = trader(tmp_path)
    t.cycle()
    (tmp_path / "STOP").write_text("")
    snap = t.cycle()
    assert snap["halted"] == "STOP file" and t.orders == {} and len(t.broker.cancelled) == 2


def test_a_fast_move_pulls_the_quotes_for_a_while(tmp_path):
    ex = Exchange()
    t = Live(ex, FakeBroker(), CFG, tmp_path)
    t.cycle()
    ex.mid = 0.445
    t.cycle()
    assert t.orders == {} and t.books["0xa"].cooldown_until > time.time()


def test_rejected_orders_are_logged_and_not_tracked(tmp_path):
    broker = FakeBroker()
    broker.reject = True
    t = trader(tmp_path, broker=broker)
    t.cycle()
    assert t.orders == {}
    events = [json.loads(line)["event"] for line in (tmp_path / "orders.jsonl").read_text().splitlines()]
    assert events.count("rejected") == 2


def test_leaving_the_loop_cancels_our_orders_and_only_ours(tmp_path):
    t = trader(tmp_path)
    t.run(cycles=1)
    assert sorted(t.broker.cancelled) == sorted(o["id"] for o in t.broker.placed) and t.orders == {}


def test_report_puts_the_estimate_beside_what_was_paid(tmp_path):
    t = trader(tmp_path)
    t.cycle()
    t.last_cycle = time.time() - 20
    t.cycle()  # too soon to ask about scoring again
    text = report(tmp_path, t.broker)
    assert "LIVE run" in text and "Orders scoring when asked: 2 of 2" in text and "paid $1.25" in text
    assert "no live-test data yet" == report(tmp_path / "empty", t.broker)


def call(url, token=None, method="GET"):
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {}, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # talk to localhost directly
    try:
        with opener.open(req, timeout=5) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_the_remote_view_reads_everything_but_can_only_stop(tmp_path):
    t = trader(tmp_path)
    t.cycle()
    srv = serve(tmp_path, "s3cret", 0, host="127.0.0.1")
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        assert call(url + "/health") == (200, "ok")
        assert call(url + "/status")[0] == 401 and call(url + "/stop", "wrong", "POST")[0] == 401
        status = json.loads(call(url + "/status", "s3cret")[1])
        assert status["latest"]["resting"] == 2 and len(status["state"]["orders"]) == 2 and status["stop_requested"] is False
        assert [o["event"] for o in json.loads(call(url + "/orders", "s3cret")[1])] == ["select", "place", "place"]
        assert call(url + "/orders", "s3cret", "POST")[0] == 404  # no other way to change anything
        assert call(url + "/stop", "s3cret", "POST")[0] == 200
        snap = t.cycle()
        assert snap["halted"] == "STOP file" and t.orders == {}
        assert json.loads(call(url + "/status", "s3cret")[1])["stop_requested"] is True
    finally:
        srv.shutdown()
    with pytest.raises(ValueError):
        serve(tmp_path, "", 0)


def test_it_picks_markets_by_the_rules_of_the_paper_run_that_was_tested():
    farm = LiveConfig().farm()
    assert "weather" in farm.exclude and farm.min_hours_to_end == 72.0
