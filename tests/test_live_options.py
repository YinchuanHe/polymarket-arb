import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from dataclasses import replace
from unittest.mock import Mock, patch

import pytest

from pmarb.api import Api
from pmarb.live_options import (HALTED, JOURNAL, MIN_FIRST_TRIAL, Journal, LiveOptions, OrderRequest, Pool, activate,
                                 main, qualify, reactivate, units)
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
        self.recovered = {}  # the receipt the account's trades give an order that had no definitive answer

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

    def recover(self, request):
        return self.recovered

    def close(self):
        pass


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


def test_a_first_tier_allocates_its_capital_from_whatever_the_wallet_holds(tmp_path):
    journal, broker = Journal(tmp_path / "orders.db"), Broker()
    broker.balance = units(50)
    with pytest.raises(ValueError, match=r"has \$50.00 not allocated to a strategy, less than the \$100.00 that tier 1"):
        activate(journal, broker, report(), NOW, RECORD)
    assert journal.load() is None
    broker.balance, broker.tokens = units("1000.04185"), {"elsewhere": units(7)}
    state = activate(journal, broker, report(), NOW, RECORD)
    assert (state["funding"], state["cash"], state["peak"]) == (units(100), units(100), units(100))
    live = LiveOptions(journal, broker, Api())
    assert live.debit_room() == units(20) and live.snapshot(NOW, 0)["equity"] == 100  # down to the $20 loss budget
    journal.close()


MARKET2 = Target("slug2", "question", "market2", "yes2", "bitcoin", "above", 100, 0, 10_000, no_token="no2")


def shared(root: Path, broker: Broker, *ids: str) -> dict:
    """Strategies activated at tier 1 ($100, $20 loss limit) on one wallet under one journal root."""
    books = {}
    for strategy in ids:
        (root / strategy).mkdir()
        journal, pool = Journal(root / strategy / JOURNAL), Pool(root, strategy)
        activate(journal, broker, report(), NOW, replace(RECORD, id=strategy), pool)
        books[strategy] = LiveOptions(journal, broker, Api(), pool=pool)
    return books


def test_strategies_share_one_wallet_and_each_trades_within_its_own_book(tmp_path):
    broker = Broker()
    broker.balance = units(1000)
    books = shared(tmp_path, broker, "opt1", "opt2")
    one, two = books["opt1"], books["opt2"]
    buy = OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW)
    assert not one.send(buy, TARGET)  # sent; it settles on a later poll
    second = OrderRequest("market2", "yes2", "BUY", 0.5, units(1.5), units(3), NOW)
    assert not two.send(second, MARKET2)
    assert broker.requests == [buy]  # one order settles on the wallet at a time
    broker.balance -= units(2)
    broker.tokens["yes"] = broker.confirmed_shares = units(5)
    assert one.reconcile()
    assert not two.send(buy, TARGET) and broker.requests == [buy]  # opt1 holds this market

    assert not two.send(second, MARKET2)
    broker.balance -= units(1.5)
    broker.tokens["yes2"] = broker.confirmed_shares = units(3)
    assert two.reconcile()
    assert (one.state["cash"], two.state["cash"]) == (units(98), units(98.5))
    assert two.positions["market2"]["shares"] == units(3) and "market" not in two.positions

    broker.balance -= units(700)  # the owner withdraws cash no book holds
    assert one.covered() and two.covered()
    broker.balance = units(150)  # and then some that the books hold
    assert not one.covered()
    assert one.state["halt"] == "the wallet holds $150.00, less than the $196.50 in its strategies' books"
    assert not two.journal.load()["halt"]


def test_a_tier_is_allocated_only_from_cash_no_other_book_holds(tmp_path):
    broker = Broker()
    broker.balance = units(150)
    shared(tmp_path, broker, "opt1")
    with pytest.raises(ValueError, match=r"has \$50.00 not allocated to a strategy, less than the \$100.00 that tier 1 allocates to opt2"):
        shared(tmp_path, broker, "opt2")
    broker.balance += units(50)
    assert shared(tmp_path, broker, "opt3")["opt3"].state["funding"] == units(100)


def test_a_market_the_wallet_holds_outside_the_books_is_left_alone(tmp_path):
    broker = Broker()
    broker.balance, broker.tokens = units(1000), {"no2": units(1)}
    live = shared(tmp_path, broker, "opt1")["opt1"]
    assert not live.send(OrderRequest("market2", "yes2", "BUY", 0.5, units(1), units(2), NOW), MARKET2)
    assert not broker.requests and not live.state["halt"]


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


def test_an_order_with_no_definitive_answer_is_settled_from_the_accounts_trades_once_a_fill_would_have_settled(account):
    journal, broker = account
    clock = [NOW]
    live = LiveOptions(journal, broker, Api(), clock=lambda: clock[0])
    request = OrderRequest("market", "yes", "BUY", 0.5, units(1), units(2), NOW)
    broker.result = "unknown"
    with pytest.raises(TimeoutError):
        live.send(request, TARGET)
    restarted = LiveOptions(journal, broker, Api(), clock=lambda: clock[0])
    clock[0] = NOW + 299
    assert not restarted.reconcile() and not restarted.send(request, TARGET)  # never retried, and not halted
    assert journal.load()["halt"] == "" and broker.requests == [request]
    clock[0] = NOW + 300
    broker.result, broker.recovered = "settled", {"order_id": "lost", "trade_ids": ["t1"]}  # it was filled after all
    broker.balance -= units(1)
    broker.tokens["yes"] = broker.confirmed_shares = units(2)
    assert restarted.reconcile()
    state = journal.load()
    assert state["pending"] is None and state["halt"] == "" and state["positions"]["market"]["shares"] == units(2)
    outcome = json.loads(journal.db.execute("SELECT body FROM events WHERE kind = 'order_outcome'").fetchall()[-1][0])
    assert outcome["recovered"] and outcome["receipt"]["order_id"] == "lost" and outcome["status"] == "settled"


def test_an_order_with_no_definitive_answer_and_no_trade_was_not_filled_unless_the_wallet_says_otherwise(account):
    journal, broker = account
    broker.result = "unknown"
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW + 300)
    request = OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW)
    with pytest.raises(TimeoutError):
        live.send(request, TARGET)
    restarted = LiveOptions(journal, broker, Api(), clock=lambda: NOW + 300)
    assert restarted.reconcile()
    assert journal.load()["pending"] is None and journal.load()["halt"] == "" and journal.load()["cash"] == units(100)
    with pytest.raises(TimeoutError):
        restarted.send(request, TARGET)  # it trades again
    broker.balance -= units(2)  # the wallet changed, yet the account shows no trade
    assert not restarted.reconcile() and journal.load()["halt"] == "wallet changed after a rejected order"


def test_a_halted_runner_exits_with_the_status_systemd_does_not_restart(tmp_path, monkeypatch, capsys):
    root, broker = tmp_path / "live", Broker()
    (root / "opt1").mkdir(parents=True)
    journal = Journal(root / "opt1" / JOURNAL)
    activate(journal, broker, report(), NOW, RECORD)
    journal.save({**journal.load(), "halt": "loss limit reached"}, "halt", {})
    journal.close()
    monkeypatch.setattr("pmarb.live_options.make_options_broker", lambda: broker)
    monkeypatch.setattr(sys, "argv", ["live_options", "--root", str(root), "--registry", str(FIXTURE.parent), "run", "opt1"])
    with pytest.raises(SystemExit) as exited:
        main()
    assert exited.value.code == HALTED and "halted: loss limit reached" in capsys.readouterr().err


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
    broker.balance = units(150)  # $100 in the book, $50 unallocated: tier 2 allocates $100 more
    with pytest.raises(ValueError, match=r"\$50.00 not allocated to a strategy, less than the \$100.00 that tier 2"):
        activate(journal, broker, authorized, NOW + 60, RECORD)
    broker.balance = units(500)
    state = activate(journal, broker, authorized, NOW + 60, RECORD)
    assert (state["plan"]["tier"], state["funding"], state["cash"]) == (2, units(200), units(200))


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



def test_a_market_the_wallet_holds_outside_the_books_does_not_keep_the_poll_from_the_next_one(account, capsys):
    journal, broker = account
    broker.tokens["yes"] = 5715  # a remainder too small to sell, from before the strategy
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW)
    live.market.surfaces["bitcoin"] = object()
    live.market.market_data = Mock(return_value=({"bitcoin": 110}, [TARGET, MARKET2]))
    live.market.api.books = Mock(return_value={token: {"bids": [(0.39, 10)], "asks": [(0.4, 10)], "ts": NOW * 1000}
                                               for token in ("yes", "yes2")})
    broker.result = "empty"
    with patch("pmarb.live_options.fair_value", return_value=0.8):
        live.poll(NOW)
        live.poll(NOW + 20)
    assert [(order.token, order.side) for order in broker.requests] == [("yes2", "BUY"), ("yes2", "BUY")]
    assert capsys.readouterr().out.count('"reason": "the wallet holds this market outside the books"') == 1
    assert not live.state["halt"]



def test_a_market_data_feed_that_times_out_skips_the_poll_instead_of_stopping_the_runner(account, capsys):
    import requests

    journal, broker = account
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW)
    live.market.surfaces["bitcoin"] = object()
    live.market.market_data = Mock(side_effect=requests.ReadTimeout("deribit: read timed out"))
    assert live.poll(NOW) is None and not broker.requests and not live.state["halt"]
    assert '"skipped_poll": "ReadTimeout: deribit: read timed out"' in capsys.readouterr().out
    live.market.market_data = Mock(return_value=({"bitcoin": 110}, [TARGET]))
    live.market.api.books = Mock(side_effect=RuntimeError("giving up on https://clob.polymarket.com/books"))
    assert live.poll(NOW + 20) is None
    live.market.api.books = Mock(return_value={"yes": {"bids": [(0.39, 10)], "asks": [(0.4, 10)], "ts": (NOW + 40) * 1000}})
    broker.result = "empty"
    with patch("pmarb.live_options.fair_value", return_value=0.8):
        assert live.poll(NOW + 40)["equity"] == 100  # the next poll trades as usual
    assert [order.token for order in broker.requests] == ["yes"]


def test_an_exchange_400_is_a_clean_rejection_and_other_posting_errors_stay_unknown(capsys):
    pytest.importorskip("polymarket")
    from polymarket.errors import RequestRejectedError
    from pmarb.orders import OptionsSdkBroker

    broker = OptionsSdkBroker.__new__(OptionsSdkBroker)
    broker.client = Mock()
    broker.client.create_market_order.return_value = Mock(
        order_type="FAK", side="BUY", token_id="yes", maker_amount=units(0.99), taker_amount=units(9.9))
    request = OrderRequest("market", "yes", "BUY", 0.1, units(1), units(2), NOW)
    broker.client.post_order.side_effect = RequestRejectedError(
        "invalid amount for a marketable BUY order ($0.99), min size: 1", status=400)
    assert broker.submit(request) is None  # what halted opt1: the exchange refused it, so nothing was placed
    assert "min size: 1" in capsys.readouterr().out
    broker.client.post_order.side_effect = RequestRejectedError("upstream timeout", status=502)
    with pytest.raises(RequestRejectedError):
        broker.submit(request)


def test_a_v2_markets_shares_are_their_own_asset_type_and_a_lost_order_is_found_in_the_accounts_trades():
    pytest.importorskip("polymarket")
    from pmarb.orders import OptionsSdkBroker

    broker = OptionsSdkBroker.__new__(OptionsSdkBroker)
    broker.client = Mock()
    broker.client.get_balance_allowance.return_value = Mock(balance=units(5.142858))
    v1, v2 = str((1 << 255) | (7 << 60)), str((1 << 248) | (9 << 8) | 1)  # a hashed CTF id; a V2 module's position id
    for token, kind in ((v1, "CONDITIONAL"), (v2, "CONDITIONAL-V2")):  # opt1 waited on a V2 buy it read as 0 shares
        assert broker.shares(token) == units(5.142858)
        assert broker.client.get_balance_allowance.call_args.kwargs == {"asset_type": kind, "asset_id": token}

    def trade(identity, order, at, trader="TAKER"):
        return Mock(id=identity, taker_order_id=order, side="BUY", trader_side=trader,
                    matched_at=datetime.fromtimestamp(at, timezone.utc))

    request = OrderRequest("market", v2, "BUY", 0.385, units(2), units(4), NOW)
    trades = broker.client.list_account_trades.return_value.iter_items
    trades.return_value = [trade("t0", "earlier", NOW - 30), trade("t1", "lost", NOW), trade("t2", "lost", NOW + 1),
                           trade("t3", "someone's", NOW + 2, trader="MAKER")]
    assert broker.recover(request) == {"order_id": "lost", "trade_ids": ["t1", "t2"]}
    assert broker.client.list_account_trades.call_args.kwargs == {"asset_id": v2}
    trades.return_value = [trade("t0", "earlier", NOW - 30)]
    assert broker.recover(request) == {}
    trades.return_value = [trade("t1", "lost", NOW), trade("t4", "another", NOW + 5)]
    with pytest.raises(ValueError, match="more than one order"):
        broker.recover(request)


def test_a_filled_order_the_exchange_has_forgotten_is_settled_from_its_trades():
    pytest.importorskip("polymarket")
    from decimal import Decimal
    from polymarket.errors import RequestRejectedError
    from pmarb.orders import OptionsSdkBroker

    broker = OptionsSdkBroker.__new__(OptionsSdkBroker)
    broker.client = Mock()
    request = OrderRequest("market", "yes", "BUY", 0.385, units(2), units(4), NOW)
    fill = Mock(id="t1", taker_order_id="0xb5", side="BUY", trader_side="TAKER", asset_id="yes", status="CONFIRMED",
                size=Decimal("5.142858"), matched_at=datetime.fromtimestamp(NOW + 1, timezone.utc))
    trades = []
    broker.client.list_account_trades.side_effect = lambda **query: Mock(iter_items=Mock(return_value=list(trades)))
    broker.client.get_order.side_effect = RequestRejectedError("Order 0xb5 not found", status=404)  # what stopped opt1
    receipt = {"order_id": "0xb5", "status": "matched", "trade_ids": []}
    assert broker.settled_shares(receipt, request) is None  # its trades are not visible yet
    trades.append(fill)
    assert broker.settled_shares(receipt, request) == 5_142_858
    with pytest.raises(ValueError, match="does not match the submitted order"):
        broker.settled_shares({**receipt, "order_id": "0xother"}, request)
    broker.client.get_order.side_effect = RequestRejectedError("upstream timeout", status=502)
    with pytest.raises(RequestRejectedError):
        broker.settled_shares(receipt, request)


def test_a_buy_must_clear_the_exchanges_minimum_after_the_fee_estimate(account):
    journal, broker = account
    live = LiveOptions(journal, broker, Api(), clock=lambda: NOW)
    target = replace(TARGET, fee_rate=0.01)
    for shares, expected in ((10, None), (10.2, None), (10.3, units(1.03))):  # ten shares on offer at 10c is $1.00
        books = {"yes": {"bids": [(0.09, 10)], "asks": [(0.1, shares)], "ts": NOW * 1000}}
        req = live.make_request(target, TakeOrder(shares, 0.1, "take"), books, NOW)
        assert (req.amount if req else None) == expected


def test_reactivation_carries_the_tier_onto_new_live_code_only(account):
    journal, broker = account
    state = journal.load()
    journal.save({**state, "code": "0" * 16}, "activation", {})  # activated under earlier live code
    with pytest.raises(ValueError, match="as another version"):
        LiveOptions(journal, broker, Api())
    with pytest.raises(ValueError, match=f"runs opt1 at live version {RECORD.live_version}, not {'f' * 16}"):
        reactivate(journal, RECORD, "f" * 16, NOW)
    changed = replace(RECORD, params={**RECORD.params, "edge_in": 0.06})
    with pytest.raises(ValueError, match="a change to the strategy needs a trial"):
        reactivate(journal, changed, changed.live_version, NOW)
    after = reactivate(journal, RECORD, RECORD.live_version, NOW + 5)
    assert after["code"] == RECORD.live_version and {k: after[k] for k in ("run", "plan", "funding", "cash", "tier_started")} == {
        k: state[k] for k in ("run", "plan", "funding", "cash", "tier_started")}
    events = journal.db.execute("SELECT body FROM events WHERE kind = 'reactivation'").fetchall()
    assert len(events) == 1 and '"from": "0000000000000000"' in events[0][0]
    assert LiveOptions(journal, broker, Api()).state["code"] == RECORD.live_version
    with pytest.raises(ValueError, match="already runs live version"):
        reactivate(journal, RECORD, RECORD.live_version, NOW + 10)
    journal.save({**journal.load(), "code": "0" * 16, "halt": "loss limit reached"}, "halt", {})
    with pytest.raises(ValueError, match="re-activating does not undo a halt"):
        reactivate(journal, RECORD, RECORD.live_version, NOW + 15)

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


def test_a_redemption_that_left_no_trace_is_tried_again(account):
    journal, broker = account
    clock = [NOW]
    live = LiveOptions(journal, broker, Api(), clock=lambda: clock[0])
    assert not live.send(OrderRequest("market", "yes", "BUY", 0.4, units(2), units(4), NOW), TARGET)
    broker.balance -= units(2)
    broker.tokens["yes"] = broker.confirmed_shares = units(5)
    assert live.reconcile()
    broker.redeem = Mock(side_effect=RuntimeError("the relayer dropped the transaction"))
    request = OrderRequest("market", "yes", "REDEEM", 1, units(5), 0, NOW + 20)
    with pytest.raises(RuntimeError):
        live.send(request, TARGET)
    clock[0] = NOW + 319
    assert not live.reconcile()  # a redemption may still be on its way
    clock[0] = NOW + 320
    assert live.reconcile() and live.positions["market"]["shares"] == units(5)  # still booked, so it is redeemed again

    def redeem(condition):
        broker.tokens["yes"] = 0
        broker.balance += units(5)

    broker.redeem = redeem
    assert live.send(request, TARGET) and not live.positions and journal.load()["cash"] == units(103)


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
