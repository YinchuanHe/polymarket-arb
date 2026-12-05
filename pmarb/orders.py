"""Order handling for paper simulations and exchange adapters."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import requests

DONE = {"matched", "canceled", "cancelled", "expired", "unmatched", "invalid"}
GEOBLOCK = "https://polymarket.com/api/geoblock"


@dataclass
class Order:
    side: str  # "bid" or "ask", in YES terms
    price: float
    size: float  # shares still resting
    queue: float  # shares ahead of us at this price
    ts: int  # when it was placed
    end: int = 0  # when it was pulled; 0 while it is resting


@dataclass
class LiveOrder:
    id: str
    cid: str
    outcome: str  # "yes" or "no": the token being bought
    token: str
    price: float  # price of that token
    size: float
    matched: float
    placed: int
    expires: int


def apply_trades(order: Order, trades) -> float:
    """Shares of `order` filled by taker trades (ts, YES price, direction, shares, cash). Mutates the order."""
    filled = 0.0
    for ts, price, direction, shares, _ in trades:
        if order.size <= 1e-9:
            break
        if ts <= order.ts or (order.end and ts >= order.end):
            continue
        hits_us = direction == (-1 if order.side == "bid" else 1)  # a taker sell hits bids
        if not hits_us:
            continue
        through = price < order.price - 1e-9 if order.side == "bid" else price > order.price + 1e-9
        if through:
            take = min(order.size, shares)
        elif abs(price - order.price) <= 1e-9:
            ahead = min(order.queue, shares)
            order.queue -= ahead
            take = min(order.size, shares - ahead)
        else:
            continue
        order.size -= take
        filled += take
    return filled


def crossed_fill(order: Order, bid: float, bid_size: float, ask: float, ask_size: float) -> float:
    """Shares of `order` filled because the other side of the book now rests beyond its price.

    A real order there would have been matched on the way, so this is a fill the tape has
    not reported. It is capped at the size showing on the other side. Mutates the order.

    The other side resting at exactly our price is not a fill. In a two-tick spread makers
    on both sides step to the middle tick, and one who found a real order there would have
    stayed back instead of trading with it.
    """
    if order.side == "bid":
        passed, showing = ask < order.price - 1e-9, ask_size
    else:
        passed, showing = bid > order.price + 1e-9, bid_size
    take = min(order.size, showing) if passed else 0.0
    order.size -= take
    return take


class DryBroker:
    """Stands in for the exchange when not live: accepts everything, fills nothing, sends nothing."""

    live = False

    def __init__(self) -> None:
        self.n = 0

    def place(self, token: str, price: str, size: str, expiration: int) -> tuple[str | None, str]:
        self.n += 1
        return f"dry-{self.n}", "dry run"

    def cancel(self, order_ids: list[str]) -> set[str]:
        return set(order_ids)

    def order(self, order_id: str) -> dict:
        return {"status": "live", "matched": 0.0}

    def scoring(self, order_ids: list[str]) -> dict[str, bool]:
        return {}

    def earnings(self, date: str) -> float | None:
        return None

    def balance(self) -> float | None:
        return None

    def describe(self) -> str:
        return "dry run (no account)"

    def close(self) -> None:
        pass


class SdkBroker:
    """The real exchange, through Polymarket's official `polymarket-client` package."""

    live = True

    def __init__(self, env: dict | None = None) -> None:
        from polymarket import RelayerApiKey, SecureClient  # imported here so the paper trader does not need the package

        env = os.environ if env is None else env
        key = env.get("POLYMARKET_RELAYER_API_KEY") or env.get("POLYMARKET_API_KEY")
        address = env.get("POLYMARKET_RELAYER_API_KEY_ADDRESS") or env.get("POLYMARKET_API_ADDRESS")
        if not env.get("POLYMARKET_PRIVATE_KEY") or not key or not address:
            raise SystemExit("missing credentials: set POLYMARKET_PRIVATE_KEY, POLYMARKET_RELAYER_API_KEY and POLYMARKET_RELAYER_API_KEY_ADDRESS")
        self.client = SecureClient.create(private_key=env["POLYMARKET_PRIVATE_KEY"], wallet=env.get("POLYMARKET_WALLET_ADDRESS") or None,
                                          api_key=RelayerApiKey(key=key, address=address))

    def place(self, token: str, price: str, size: str, expiration: int) -> tuple[str | None, str]:
        try:
            r = self.client.place_limit_order(token_id=token, price=price, size=size, side="BUY", post_only=True, expiration=expiration)
        except Exception as e:  # rejected, rate limited or the network failed: treat as not placed
            return None, f"{type(e).__name__}: {e}"
        if not r.ok:
            return None, f"{r.code}: {r.message}"
        return r.order_id, r.status

    def cancel(self, order_ids: list[str]) -> set[str]:
        return set(self.client.cancel_orders(order_ids=order_ids).canceled) if order_ids else set()

    def order(self, order_id: str) -> dict:
        o = self.client.get_order(order_id=order_id)
        return {"status": str(o.status).lower(), "matched": float(o.size_matched)}

    def scoring(self, order_ids: list[str]) -> dict[str, bool]:
        return dict(self.client.get_orders_scoring(order_ids=order_ids)) if order_ids else {}

    def earnings(self, date: str) -> float | None:
        return float(sum(row.earnings for row in self.client.get_total_earnings_for_user_for_day(date=date, sponsored=True)))

    def balance(self) -> float | None:
        return self.client.get_balance_allowance(asset_type="COLLATERAL").balance / 1e6

    def describe(self) -> str:
        return f"wallet {self.client.wallet} ({self.client.wallet_type})"

    def close(self) -> None:
        self.client.close()


def location_allowed(get=requests.get) -> tuple[bool, str]:
    """Polymarket's own answer to whether this machine's location may trade. Unknown counts as no."""
    try:
        data = get(GEOBLOCK, timeout=20).json()
    except Exception as e:
        return False, f"location check failed: {e}"
    where = f"{data.get('country')}/{data.get('region')}"
    return (not data.get("blocked", True)), ("allowed in " if not data.get("blocked", True) else "Polymarket restricts trading from ") + where


def make_broker(live: bool, env: dict | None = None, get=requests.get):
    """A real broker only when asked twice and the location check passes; otherwise the dry one."""
    env = os.environ if env is None else env
    if not live:
        return DryBroker()
    if env.get("PMARB_LIVE") != "yes":
        raise SystemExit("--live also needs PMARB_LIVE=yes in the environment; nothing was sent")
    ok, why = location_allowed(get)
    if not ok:
        raise SystemExit(f"not trading: {why}")
    return SdkBroker(env)


def tick_str(value: float, tick: float) -> str:
    return f"{value:.{3 if tick < 0.01 else 2}f}"


def book_paper_fill(book, shares: float, price: float, fee: float = 0.0) -> None:
    """Book a simulated fill in YES terms, with signed shares."""
    book.pos += shares
    book.cash -= shares * price + fee


def match_paper_orders(book, trades, now: int, bid: float, bid_size: float,
                       ask: float, ask_size: float, tape_lag_s: int):
    """Apply tape and book fills, including late trades on cancelled quotes."""
    for side, order in list(book.orders.items()):
        for via, filled in (("tape", apply_trades(order, trades)),
                            ("book", crossed_fill(order, bid, bid_size, ask, ask_size))):
            if filled > 0:
                yield order, filled, via
        if order.size <= 1e-9:
            del book.orders[side]
    for order in book.retired:
        filled = apply_trades(order, trades)
        if filled > 0:
            yield order, filled, "late"
    book.retired = [order for order in book.retired if order.size > 1e-9 and now - order.end <= tape_lag_s]


def update_paper_orders(book, quotes: dict, now: int, best: dict, *, farm: bool) -> None:
    """Apply strategy quotes and retain cancelled orders for late tape reports."""
    for side in ("bid", "ask"):
        have = book.orders.get(side)
        if side in quotes and have is not None:
            price = quotes[side][0]
            if farm:
                keep = abs(have.price - price) <= 0.25 * book.reward_spread + 1e-9
            else:
                first = have.queue <= 1e-9 and abs(have.price - best[side]) <= 1e-9
                keep = abs(have.price - price) <= 1e-9 or first
            if keep:
                continue
        if have is not None:
            del book.orders[side]
            have.end = now
            book.retired.append(have)
        if side in quotes:
            price, size, queue = quotes[side]
            book.orders[side] = Order(side, price, size, queue, now)


class LiveOrders:
    """Apply live or dry execution actions to the trader's tracked orders."""

    def __init__(self, broker, orders: dict[str, LiveOrder], books: dict, log):
        self.broker, self.orders, self.books, self._log = broker, orders, books, log

    def cancel(self, ids: list[str], why: str) -> None:
        if not ids:
            return
        done = self.broker.cancel(ids)
        for i in ids:
            o = self.orders.get(i)
            if o is None:
                continue
            if i in done:
                self._log("orders.jsonl", {"event": "cancel", "why": why, "id": i, "slug": self.books[o.cid].slug, "outcome": o.outcome})
                del self.orders[i]
            else:  # already filled, expired or refused: the next sync reads its true state
                self._log("orders.jsonl", {"event": "cancel_failed", "why": why, "id": i})

    def sync(self) -> None:
        """Read each tracked order from the exchange and book any new fills."""
        for i, o in list(self.orders.items()):
            try:
                info = self.broker.order(i)
            except Exception as e:
                self._log("orders.jsonl", {"event": "sync_failed", "id": i, "error": f"{type(e).__name__}: {e}"})
                continue
            got = info["matched"] - o.matched
            b = self.books[o.cid]
            if got > 1e-9:
                o.matched = info["matched"]
                if o.outcome == "yes":
                    b.yes_shares += got
                else:
                    b.no_shares += got
                b.cost += got * o.price
                self._log("fills.jsonl", {"slug": b.slug, "outcome": o.outcome, "price": o.price, "shares": round(got, 4), "id": i,
                                          "yes_shares": round(b.yes_shares, 4), "no_shares": round(b.no_shares, 4)})
            # Forget an order once it is finished, or once it is well past its own expiry whatever the exchange calls it.
            if info["status"] in DONE or o.size - o.matched <= 1e-9 or time.time() > o.expires + 120:
                del self.orders[i]

    def place(self, b, outcome: str, token: str, price: float, size: float, now: int, lifetime_s: int) -> None:
        expires = now + 60 + lifetime_s  # the exchange treats an order as expired a minute early
        order_id, note = self.broker.place(token, tick_str(price, b.tick), f"{size:g}", expires)
        self._log("orders.jsonl", {"event": "place" if order_id else "rejected", "slug": b.slug, "outcome": outcome, "price": price,
                                   "size": size, "id": order_id, "note": note})
        if order_id:
            self.orders[order_id] = LiveOrder(order_id, b.cid, outcome, token, price, size, 0.0, now, expires - 60)


class OptionsSdkBroker(SdkBroker):
    """Price-protected, immediate-or-cancel options orders on a dedicated wallet."""

    @property
    def wallet(self) -> str:
        return str(self.client.wallet).lower()

    def validate_account(self) -> None:
        if self.client.wallet_type != "DEPOSIT_WALLET":
            raise ValueError("options execution requires a dedicated Deposit Wallet")
        if self.client.get_closed_only_mode():
            raise ValueError("the wallet is restricted to closing positions")
        if next(self.client.list_wallet_open_orders().iter_items(), None) is not None:
            raise ValueError("the wallet has an open order")

    def has_positions(self) -> bool:
        return any(p.current_size > 0 for p in self.client.list_positions(full_history=True).iter_items())

    def cash(self) -> int:
        return self.client.get_balance_allowance(asset_type="COLLATERAL").balance

    def shares(self, token: str) -> int:
        return self.client.get_balance_allowance(asset_type="CONDITIONAL", asset_id=token).balance

    def submit(self, order) -> dict | None:
        """A clean rejection returns None. A posting error leaves the journal pending."""
        from decimal import Decimal

        from polymarket.errors import InsufficientLiquidityError, RequestRejectedError, UserInputError

        limit = Decimal(str(order.price))
        common = {"asset_id": order.token, "side": order.side, "order_type": "FAK"}
        amount = Decimal(order.amount) / 1_000_000
        if order.side == "BUY":
            parameters = {"amount": amount, "max_spend": amount, "max_price": limit}
        else:
            parameters = {"shares": amount, "min_price": limit}
        try:
            signed = self.client.create_market_order(**common, **parameters)
        except (InsufficientLiquidityError, UserInputError):
            return None
        if (signed.order_type != "FAK" or signed.side != order.side or str(signed.token_id) != order.token
                or not 0 < signed.maker_amount <= order.amount or signed.taker_amount <= 0):
            raise ValueError("the signed order does not match the approved request")
        if order.side == "SELL" and Decimal(signed.taker_amount) < limit * signed.maker_amount:
            raise ValueError("the signed sell would permit a lower price")
        try:
            result = self.client.post_order(signed)
        except RequestRejectedError as error:
            no_match = ((error.code or "").lower() in {"fak_not_filled", "unmatched"}
                        or str(error).lower().startswith("no orders found to match with fak order"))
            if error.status == 400 and no_match:
                return None
            raise
        if result.ok:
            return result.model_dump(mode="json")
        if result.code in {"fak_not_filled", "unmatched", "market_not_ready", "post_only_mode", "not_enough_balance"}:
            return None
        raise RuntimeError("the exchange did not give a definitive order outcome")

    def settled_shares(self, receipt: dict, request) -> int | None:
        """Return the total confirmed trade size, or None while it is unresolved."""
        trade_ids = receipt.get("trade_ids")
        if not trade_ids:
            order = self.client.get_order(order_id=receipt["order_id"])
            status = order.status.lower().removeprefix("order_status_")
            if status not in {"matched", "canceled", "cancelled", "unmatched", "expired"}:
                return None
            if str(order.asset_id) != request.token or order.side != request.side:
                raise ValueError("the exchange order does not match the submitted order")
            if order.size_matched == 0 and status != "matched":
                return 0
            trade_ids = order.associate_trades
            if not trade_ids:
                return None
        confirmed = 0
        for identity in dict.fromkeys(trade_ids):
            trades = self.client.list_account_trades(id=identity).iter_items()
            trade = next((row for row in trades if row.id == identity), None)
            if trade is None or trade.status not in {"CONFIRMED", "FAILED"}:
                return None
            if (trade.taker_order_id != receipt["order_id"] or str(trade.asset_id) != request.token
                    or trade.side != request.side or trade.trader_side != "TAKER"):
                raise ValueError("trade settlement does not match the submitted order")
            if trade.status == "CONFIRMED":
                shares = trade.size * 1_000_000
                if shares <= 0 or shares != int(shares):
                    raise ValueError("unexpected share precision in trade settlement")
                confirmed += int(shares)
        return confirmed

    def redeem(self, condition_id: str) -> None:
        self.client.redeem_positions(condition_id=condition_id).wait()


def direct_options_eligibility(expected_country: str | None = None) -> dict:
    """Read the venue's direct-connection eligibility without accessing a wallet."""
    if any(value and name.lower() in {"all_proxy", "http_proxy", "https_proxy"}
           for name, value in os.environ.items()):
        raise ValueError("live options execution requires a direct connection")
    with requests.Session() as session:
        session.trust_env = False
        response = session.get(GEOBLOCK, timeout=15, allow_redirects=False)
        response.raise_for_status()
        result = response.json()
        country = result.get("country")
        country = country if isinstance(country, str) and len(country) == 2 and country.isascii() and country.isupper() else None
        if response.status_code != 200 or result.get("blocked") is not False:
            return {"status": "blocked", "country": country}
        if expected_country and expected_country != country:
            return {"status": "mismatch", "country": country}
        return {"status": "eligible", "country": country}


def make_options_broker() -> OptionsSdkBroker:
    """Confirm direct access before initializing the live SDK."""
    if os.environ.get("PMARB_LIVE") != "yes":
        raise ValueError("set PMARB_LIVE=yes for the live options runner")
    result = direct_options_eligibility(os.environ.get("PMARB_EXECUTION_COUNTRY"))
    if result["status"] != "eligible":
        raise ValueError("Polymarket did not confirm trading eligibility for this connection")
    return OptionsSdkBroker()
