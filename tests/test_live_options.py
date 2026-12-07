import os
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from pmarb.api import Api
from pmarb.live_options import MIN_FIRST_TRIAL, Journal, LiveOptions, OrderRequest, activate, qualify, units
from pmarb.promotion import Trial
from pmarb.registry import load
from pmarb.taker import TakeOrder, Target

FIXTURE = Path(__file__).parent / "data" / "registry" / "strategies"
RECORD = replace({r.id: r for r in load(FIXTURE)}["opt1"], stage="live")


class Broker:
    wallet = "wallet"

    def __init__(self):
        self.balance = units(100)
        self.tokens = {}
        self.requests = []
        self.result = "settled"
        self.confirmed_shares = units(4)

    def validate_account(self):
        pass

    def has_positions(self):
        return any(self.tokens.values())

    def cash(self):
        return self.balance

    def shares(self, token):
        return self.tokens.get(token, 0)

    def submit(self, order):
        self.requests.append(order)
        if self.result == "unknown":
            raise TimeoutError("over the wire")
        if self.result == "empty":
            return None
        return {"order_id": "id"}

    def settled_shares(self, receipt, request):
        return self.confirmed_shares if self.result == "settled" else None


TARGET = Target("slug", "question", "market", "yes", "bitcoin", "above", 100, 0, 10_000, no_token="no")
NOW = 2500


def report(tier=1, capital=100, loss=20):
    return {"plan": {"tier": tier, "capital_limit": capital, "loss_limit": loss}, "report": {}}


@pytest.fixture
def account(tmp_path):
    journal = Journal(tmp_path / "orders.db")
    broker = Broker()
    activate(journal, broker, report(), NOW, RECORD)
    yield journal, broker
    journal.close()


def test_a_first_tier_names_how_far_the_wallet_is_from_its_approved_capital(tmp_path):
    journal, broker = Journal(tmp_path / "orders.db"), Broker()
    broker.balance = units("1000.04185")
    with pytest.raises(ValueError, match=r"holds \$1,000.04, more than the \$100.00 approved; move at least \$900.05 out"):
        activate(journal, broker, report(), NOW, RECORD)
    broker.balance = 0
    with pytest.raises(ValueError, match=r"holds no USDC; fund it with up to \$100.00"):
        activate(journal, broker, report(), NOW, RECORD)
    broker.balance, broker.tokens = units(100), {"yes": units(1)}
    with pytest.raises(ValueError, match="holds positions"):
        activate(journal, broker, report(), NOW, RECORD)
    assert journal.load() is None
    journal.close()


def test_buy_no_and_sell_no_with_price_limits_and_confirmed_wallet_deltas(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api())
    books = {"no": {"asks": [(0.6, 10)], "bids": [(0.62, 10)], "ts": NOW * 1000}}
    buy = live.make_request(TARGET, TakeOrder(-5, 0.4, "take"), books, NOW)
    assert buy == OrderRequest("market", "no", "BUY", 0.6, units(3), units(6), NOW)
    assert not live.send(buy, TARGET)  # settlement response can precede wallet balances
    broker.balance -= units(2.45)
    broker.tokens["no"] = units(4)
    live = LiveOptions(journal, broker, Api())
    assert live.reconcile()
    assert live.positions["market"]["shares"] == units(4)
    assert live.positions["market"]["cost"] == units(2.45)

    sell = live.make_request(TARGET, TakeOrder(4, 0.38, "exit"), books, NOW)
    assert (sell.side, sell.token, sell.price) == ("SELL", "no", 0.62)
    assert not live.send(sell, TARGET)
    broker.confirmed_shares = units(2)
    broker.balance += units(1.2)
    broker.tokens["no"] = units(2)
    assert live.reconcile()
    assert live.positions["market"]["cost"] == units(1.225)


def test_cash_reserve_and_drawdown_stop_block_new_orders(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api())
    oversize = OrderRequest("market", "yes", "BUY", 0.5, units(11), units(22), NOW)
    assert not live.send(oversize, TARGET)
    assert not broker.requests
    live.snapshot(NOW, units(21))
    assert live.snapshot(NOW + 20, 0)["halted"]
    assert not live.send(replace(oversize, amount=units(1), reserve=units(2)), TARGET)


def test_lost_acknowledgement_blocks_retries_even_after_restart(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api())
    request = OrderRequest("market", "yes", "BUY", 0.5, units(1), units(2), NOW)
    broker.result = "unknown"
    with pytest.raises(TimeoutError):
        live.send(request, TARGET)
    restarted = LiveOptions(journal, broker, Api())
    assert not restarted.reconcile()
    assert "unknown" in journal.load()["halt"]
    assert not restarted.send(request, TARGET)
    assert broker.requests == [request]


def test_clean_rejection_and_stale_quotes(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api())
    book = {"yes": {"asks": [(0.4, 10)], "ts": (NOW - 31) * 1000}}
    signal = TakeOrder(5, 0.4, "take")
    assert live.make_request(TARGET, signal, book, NOW) is None
    book["yes"]["ts"] = NOW * 1000
    order = live.make_request(TARGET, signal, book, NOW)
    broker.result = "empty"
    assert live.send(order, TARGET)
    assert journal.load()["pending"] is None


def test_higher_tier_requires_matching_live_evidence_and_funding(account):
    journal, broker = account
    state = journal.load()
    # the trial observes the record; its rows are the journal's run at the tier and code it activated
    trial = Trial("options", state["strategy"]["id"], state["code"], 1, NOW, 60, 100.0, 30, 100, 20)
    approval = {
        "strategy": "options", "tier": 2, "qualified_run": trial.run, "qualified_version": trial.version,
        "trial_start_ts": NOW, "capital_limit": 200, "loss_limit": 30,
    }
    observations = [
        {"ts": NOW + elapsed, "equity": 100 + elapsed / 60, "halted": False, "tier": 1,
         "run": state["run"], "version": trial.version}
        for elapsed in (0, 20, 40, 60)
    ]
    with pytest.raises(ValueError, match="does not match the active live tier"):
        qualify(replace(trial, run=state["run"]), observations, approval, state, NOW + 60)
    with pytest.raises(ValueError, match="has not qualified"):
        qualify(trial, observations[:-1], approval, state, NOW + 40)
    with pytest.raises(ValueError, match="approval"):
        qualify(trial, observations, {**approval, "qualified_run": "other"}, state, NOW + 60)
    authorized = qualify(trial, observations, approval, state, NOW + 60)
    broker.balance = units(201)
    with pytest.raises(ValueError, match="funding"):
        activate(journal, broker, authorized, NOW + 60, RECORD)
    broker.balance = units(200)
    assert activate(journal, broker, authorized, NOW + 60, RECORD)["plan"]["tier"] == 2


@pytest.mark.parametrize("run", ["opt1", "opt2"])  # any options record, not only the first
def test_first_activation_requires_complete_72_hour_paper_trial(run):
    trial = Trial("options", run, "deployed", 0, NOW, MIN_FIRST_TRIAL, 1436.03, 300)
    approval = {
        "strategy": "options", "tier": 1, "qualified_run": run, "qualified_version": "deployed",
        "trial_start_ts": NOW, "capital_limit": 100, "loss_limit": 20,
    }
    observations = [{"ts": NOW + elapsed, "equity": 1436.03 + elapsed / MIN_FIRST_TRIAL, "halted": False}
                    for elapsed in range(0, MIN_FIRST_TRIAL + 1, 300)]
    with pytest.raises(ValueError, match="has not qualified"):
        qualify(trial, observations[:-1], approval, None, trial.end_ts - 1)
    assert qualify(trial, observations, approval, None, trial.end_ts)["plan"]["capital_limit"] == 100


def test_ineligible_location_prevents_sdk_initialization():
    from pmarb.orders import make_options_broker

    response = Mock(status_code=200)
    response.json.return_value = {"blocked": True}
    session = Mock()
    session.get.return_value = response
    with (patch.dict(os.environ, {"PMARB_LIVE": "yes"}, clear=True),
          patch("pmarb.orders.requests.Session") as factory,
          patch("pmarb.orders.OptionsSdkBroker") as sdk):
        factory.return_value.__enter__.return_value = session
        with pytest.raises(ValueError, match="eligibility"):
            make_options_broker()
        sdk.assert_not_called()
        assert session.trust_env is False


def test_poll_passes_shared_strategy_signal_to_the_order_broker(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW)
    live.market.surfaces["bitcoin"] = object()
    live.market.market_data = Mock(return_value=({"bitcoin": 110}, [TARGET]))
    live.market.api.books = Mock(return_value={
        "yes": {"bids": [(0.39, 10)], "asks": [(0.4, 10)], "ts": NOW * 1000},
    })
    broker.result = "empty"
    with patch("pmarb.live_options.fair_value", return_value=0.8):
        row = live.poll(NOW)
    assert row["equity"] == 100
    assert [(order.token, order.side, order.price) for order in broker.requests] == [("yes", "BUY", 0.4)]


def test_redeemed_position_credits_confirmed_payout(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api())
    req = OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW)
    assert not live.send(req, TARGET)
    broker.balance -= units(2)
    broker.tokens["yes"] = units(5)
    broker.confirmed_shares = units(5)
    assert live.reconcile()

    def redeem(condition):
        assert condition == "market"
        broker.tokens["yes"] = 0
        broker.balance += units(5)

    broker.redeem = redeem
    request = OrderRequest("market", "yes", "REDEEM", 1, units(5), 0, NOW + 20)
    assert live.send(request, TARGET)
    assert not live.positions
    assert journal.load()["cash"] == units(103)


def test_sdk_receives_a_price_protected_market_buy():
    pytest.importorskip("polymarket")
    from decimal import Decimal
    from polymarket.models.clob.order_response import AcceptedOrder
    from pmarb.orders import OptionsSdkBroker

    broker = OptionsSdkBroker.__new__(OptionsSdkBroker)
    broker.client = Mock()
    broker.client.create_market_order.return_value = Mock(
        order_type="FAK", side="BUY", token_id="yes", maker_amount=units(2), taker_amount=units(5),
    )
    broker.client.post_order.return_value = AcceptedOrder(
        order_id="example", status="matched", making_amount=Decimal("2"), taking_amount=Decimal("5"),
        trade_ids=("a",), transactions_hashes=(),
    )
    receipt = broker.submit(OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW))
    broker.client.create_market_order.assert_called_once_with(
        asset_id="yes", side="BUY", order_type="FAK",
        amount=Decimal("2"), max_spend=Decimal("2"), max_price=Decimal("0.4"),
    )
    trade = Mock(id="a", taker_order_id="example", asset_id="yes", side="BUY",
                 trader_side="TAKER", status="CONFIRMED", size=Decimal("5"))
    broker.client.list_account_trades.return_value.iter_items.return_value = iter([trade])
    request = OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW)
    assert broker.settled_shares(receipt, request) == units(5)


def test_a_quiet_or_missing_book_is_not_booked_as_a_loss(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW)
    assert not live.send(OrderRequest("market", "yes", "BUY", 0.25, units(10), units(20), NOW), TARGET)
    broker.balance -= units(10)
    broker.tokens["yes"] = units(40)
    broker.confirmed_shares = units(40)
    assert live.reconcile()
    live.market.surfaces["bitcoin"] = object()
    live.market.market_data = Mock(return_value=({"bitcoin": 110}, [TARGET]))
    book = {"yes": {"bids": [(0.6, 100)], "asks": [(0.62, 100)], "ts": NOW * 1000}}
    live.market.api.books = Mock(return_value=book)
    with patch("pmarb.live_options.fair_value", return_value=0.61):
        assert live.poll(NOW)["equity"] == 114
        live.clock = lambda: NOW + 40  # the same book, untouched for 40 seconds
        quiet = live.poll(NOW + 40)
        live.clock = lambda: NOW + 60
        live.market.api.books = Mock(return_value={})  # and a poll that returns no book at all
        missing = live.poll(NOW + 60)
    assert (quiet["equity"], quiet["halted"]) == (114, False)
    assert (missing["equity"], missing["halted"]) == (114, False)
    assert not broker.requests[1:]  # nothing was traded on the old book


def test_direct_worker_preflight_requires_the_configured_country(monkeypatch):
    from pmarb.orders import direct_options_eligibility

    for key in list(os.environ):
        if key.lower() in {"http_proxy", "https_proxy", "all_proxy"}:
            monkeypatch.delenv(key)
    with patch("pmarb.orders.requests.Session") as factory:
        session = factory.return_value.__enter__.return_value
        response = session.get.return_value
        response.status_code = 200
        response.json.return_value = {"blocked": False, "country": "SG"}
        assert direct_options_eligibility("HK") == {"status": "mismatch", "country": "SG"}
        response.json.return_value = {"blocked": False, "country": "HK"}
        assert direct_options_eligibility("HK") == {"status": "eligible", "country": "HK"}
        assert session.trust_env is False


def test_live_tiers_keep_equity_scoring_until_the_journal_supports_positions():
    trial = Trial("options", "opt1", "deployed", 1, NOW, MIN_FIRST_TRIAL, 100, 300, 100, 20, "opened_in_window")
    with pytest.raises(ValueError, match="scored on equity"):
        qualify(trial, [], {}, None, NOW)
