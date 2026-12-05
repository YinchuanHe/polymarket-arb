"""Paper strategy three: trade crypto target-price markets against option-implied value.

For every Bitcoin and Ethereum market of the form "above K on a date" or "reaches K during a
period", the fair probability comes from the spot price and Deribit's option marks (pmarb/fair.py).
The paper account takes liquidity, at the prices really showing in the book:

- buys YES at the ask when fair value exceeds ask plus taker fee by `edge_in`;
- buys NO (recorded as a short YES position) when the bid exceeds fair value plus fee by `edge_in`;
- closes a position when the book lets it out at fair value or better;
- otherwise holds to resolution and settles at the market's real outcome.

At most $300 is deployed, and no more than half of that in bets that all win on a fall or all on
a rise: the model tends to disagree with the market in one direction at a time.

It places no orders. It is a lead from the research, not a proven edge: on executed prices the
rule earned +9% per dollar with a standard error of 13 over 27 weeks. This run is to see what
spreads are really on offer and whether strike-by-strike option prices sharpen the signal.
State and logs use the same layout as the other paper runs, so the status endpoint serves it.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import requests

from .api import GAMMA, Api, _when, token_ids
from .fair import YEAR, VolSurface, above_prob, touch_prob
from .fills import book_paper_fill, exposure

ASSETS = {"bitcoin": ("BTC", "BTC-USD"), "ethereum": ("ETH", "ETH-USD")}  # Gamma tag -> Deribit currency, Coinbase product


@dataclass
class TakerConfig:
    strategy: str = "options"
    run: str = "opt1"
    start_cash: float = 1000.0
    stake_usd: float = 20.0  # cash put into one entry
    max_pos_usd: float = 40.0  # per market
    max_deployed_usd: float = 300.0  # across all markets: the swings are large, so most of the account stays out
    max_one_way: float = 0.5  # share of that which may sit in bets that all win on a fall, or all on a rise
    edge_in: float = 0.05  # fair value minus price minus fee needed to enter
    stop_loss: float = 200.0
    price_band: tuple[float, float] = (0.03, 0.97)
    min_hours_left: float = 1.0
    reentry_s: int = 1800  # wait this long before adding to the same market
    chain_every_s: int = 300
    discover_every_s: int = 1800
    poll_s: float = 20.0


@dataclass
class Target:
    """One market, its terms and the paper position in it. Field names match pmarb.paper.Book where they overlap."""

    slug: str
    question: str
    condition_id: str
    yes_token: str
    asset: str
    kind: str  # "above", "up" or "down"
    strike: float
    start: int
    end: int
    fee_rate: float = 0.0
    category: str = "crypto"
    pos: float = 0.0  # YES shares; negative means NO shares held
    cash: float = 0.0
    orders: dict = field(default_factory=dict)  # always empty: this strategy never rests orders
    last_mid: float | None = None
    last_fair: float | None = None
    last_entry: int = 0
    cooldown_until: int = 0
    active: bool = True
    no_token: str = ""


class Feeds:
    """The outside data this strategy needs. Public endpoints only."""

    def __init__(self, api: Api):
        self.api = api
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "pmarb-scanner/0.1"

    def spot(self, asset: str) -> float:
        return float(self.s.get(f"https://api.exchange.coinbase.com/products/{ASSETS[asset][1]}/ticker", timeout=20).json()["price"])

    def chain(self, asset: str) -> list[dict]:
        r = self.s.get("https://www.deribit.com/api/v2/public/get_book_summary_by_currency",
                       params={"currency": ASSETS[asset][0], "kind": "option"}, timeout=30)
        return r.json().get("result") or []

    def events(self, asset: str) -> list[dict]:
        out: list[dict] = []
        for offset in range(0, 600, 100):
            page = self.api._request("GET", f"{GAMMA}/events", params={"closed": "false", "limit": 100, "offset": offset, "tag_slug": asset,
                                                                         "order": "volume24hr", "ascending": "false"})
            out.extend(page)
            if len(page) < 100:
                break
        return out

    def market(self, condition_id: str) -> dict | None:
        for closed in ("true", "false"):
            rows = self.api._request("GET", f"{GAMMA}/markets", params={"condition_ids": condition_id, "closed": closed})
            if rows:
                return rows[0]
        return None


def parse_targets(asset: str, events: list[dict]) -> list[Target]:
    """The open target-price markets of one asset, from Gamma's event list."""
    out = []
    for ev in events:
        slug = ev.get("slug") or ""
        if slug.startswith(f"{asset}-above-on-"):
            family = "above"
        elif slug.startswith(f"what-price-will-{asset}-hit-"):
            family = "touch"
        else:
            continue
        for m in ev.get("markets") or []:
            title, ids = m.get("groupItemTitle") or "", token_ids(m)
            number = re.search(r"\d[\d,]*(\.\d+)?", title)
            if not number or not ids or not m.get("acceptingOrders") or m.get("closed") or not m.get("startDate"):
                continue
            kind = "above" if family == "above" else "up" if "↑" in title else "down" if "↓" in title else None
            if kind is None:
                continue
            try:
                start, end = _when(m["startDate"][:19] + "Z"), _when(m["endDate"])
            except (KeyError, ValueError, IndexError):
                continue
            fees = m.get("feeSchedule") or {}
            out.append(Target(slug=m.get("slug", ""), question=m.get("question", ""), condition_id=m["conditionId"], yes_token=ids[0], no_token=ids[1], asset=asset,
                              kind=kind, strike=float(number.group().replace(",", "")), start=int(start.timestamp()), end=int(end.timestamp()),
                              fee_rate=float(fees.get("rate") or 0) if m.get("feesEnabled") else 0.0))
    return out


def fair_value(t: Target, spot: float, surface: VolSurface, now: float) -> float | None:
    """Fair probability of YES, or None when it cannot be priced (no volatility, period not started or over)."""
    if not t.start <= now < t.end:
        return None
    vol = surface.iv(t.strike, t.end)
    if vol is None:
        return None
    years = (t.end - now) / YEAR
    return above_prob(spot, t.strike, vol, years) if t.kind == "above" else touch_prob(spot, t.strike, vol, years)


def bearish(t: Target, shares: float) -> bool:
    """Does holding `shares` of YES in this market (negative: NO) win when the coin falls?"""
    return (t.kind == "down") == (shares > 0)


@dataclass(frozen=True)
class TakeOrder:
    shares: float  # positive buys YES, negative sells YES
    price: float   # in YES terms
    reason: str


def take_order(target: Target, cfg: TakerConfig, fair: float, now: int,
               bid: float, bid_size: float, ask: float, ask_size: float,
               halted: bool, deployed: float, one_way: dict[bool, float]) -> TakeOrder | None:
    """Decide whether to cross the book based on fair value, fees and inventory."""
    fee_bid = target.fee_rate * bid * (1 - bid)
    fee_ask = target.fee_rate * ask * (1 - ask)
    if target.pos > 1e-9 and bid - fee_bid >= fair:
        return TakeOrder(-min(target.pos, bid_size), bid, "exit")
    if target.pos < -1e-9 and ask + fee_ask <= fair:
        return TakeOrder(min(-target.pos, ask_size), ask, "exit")
    mid = (bid + ask) / 2
    if (not target.active or halted or now - target.last_entry < cfg.reentry_s
            or (target.end - now) / 3600 < cfg.min_hours_left
            or not cfg.price_band[0] <= mid <= cfg.price_band[1]
            or deployed + cfg.stake_usd > cfg.max_deployed_usd
            or exposure(target.pos, mid) >= cfg.max_pos_usd):
        return None
    room = cfg.max_one_way * cfg.max_deployed_usd - cfg.stake_usd
    if fair - ask - fee_ask > cfg.edge_in and target.pos >= 0 and one_way[bearish(target, 1)] <= room:
        return TakeOrder(min(cfg.stake_usd / ask, ask_size), ask, "take")
    if bid - fair - fee_bid > cfg.edge_in and target.pos <= 0 and one_way[bearish(target, -1)] <= room:
        return TakeOrder(-min(cfg.stake_usd / (1 - bid), bid_size), bid, "take")
    return None


class OptionMarkets:
    """Refresh the shared option strategy market universe and valuation inputs."""

    def __init__(self, api: Api, cfg: TakerConfig, feeds=None):
        self.api, self.cfg = api, cfg
        self.feeds = feeds or Feeds(api)
        self.books: dict[str, Target] = {}
        self.surfaces: dict[str, VolSurface] = {}
        self.last_chain = self.last_discover = 0.0

    def discover(self) -> None:
        seen = set()
        for asset in ASSETS:
            for t in parse_targets(asset, self.feeds.events(asset)):
                seen.add(t.condition_id)
                if t.condition_id in self.books:
                    self.books[t.condition_id].active = True
                else:
                    self.books[t.condition_id] = t
        for cid, t in self.books.items():
            if cid not in seen:
                t.active = False
        self.last_discover = time.time()

    def market_data(self, now: int) -> tuple[dict, list[Target]]:
        if time.time() - self.last_discover > self.cfg.discover_every_s:
            self.discover()
        if time.time() - self.last_chain > self.cfg.chain_every_s:
            for asset in ASSETS:
                self.surfaces[asset] = VolSurface(self.feeds.chain(asset), now)
            self.last_chain = time.time()
        spots = {asset: self.feeds.spot(asset) for asset in ASSETS}
        live = [t for t in self.books.values() if t.active or abs(t.pos) > 1e-9]
        return spots, live


class Taker(OptionMarkets):
    def __init__(self, api: Api, cfg: TakerConfig, out: Path, feeds=None, version: str = ""):
        super().__init__(api, cfg, feeds)
        self.out = out
        self.version = version  # the strategy record's version, written into each equity snapshot
        self.started = int(time.time())
        self.halted = False
        out.mkdir(parents=True, exist_ok=True)
        path = out / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            self.started, self.halted = state["started"], state["halted"]
            self.books = {b["condition_id"]: Target(**b) for b in state["books"]}

    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "books": [asdict(b) for b in self.books.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _fill(self, t: Target, now: int, shares: float, price: float, via: str, mid: float | None, fair: float | None) -> None:
        """Book `shares` of YES bought (positive) or sold (negative) at `price`, with the taker fee unless settling."""
        fee = 0.0 if via == "settle" else t.fee_rate * price * (1 - price) * abs(shares)
        book_paper_fill(t, shares, price, fee)
        self._log("fills.jsonl", {"ts": now, "slug": t.slug, "category": t.category, "side": "bid" if shares > 0 else "ask", "price": price,
                                  "shares": round(abs(shares), 2), "mid": mid, "pos": round(t.pos, 2), "via": via, "fair": None if fair is None else round(fair, 4),
                                  "fee": round(fee, 4)})

    # --- data refresh
    def settle(self, t: Target, now: int) -> None:
        """A market with a position and no book has probably resolved: pay it out at the real result."""
        m = self.feeds.market(t.condition_id)
        try:
            prices = [float(x) for x in json.loads((m or {}).get("outcomePrices") or "[]")]
        except ValueError:
            return
        if not m or not m.get("closed") or sorted(prices) != [0.0, 1.0]:
            return
        self._fill(t, now, -t.pos, prices[0], "settle", prices[0], t.last_fair)
        t.active, t.last_mid = False, prices[0]

    # --- one polling cycle
    def cycle(self) -> dict:
        now = int(time.time())
        spots, live = self.market_data(now)
        books = self.api.books([t.yes_token for t in live]) if live else {}
        deployed = sum(exposure(t.pos, t.last_mid if t.last_mid is not None else 0.5) for t in live)
        one_way = {True: 0.0, False: 0.0}  # cash in bets that win on a fall, and on a rise
        for t in live:
            if abs(t.pos) > 1e-9:
                one_way[bearish(t, t.pos)] += exposure(t.pos, t.last_mid if t.last_mid is not None else 0.5)
        # Markets that have ended with the position closed still hold what they made or lost.
        equity = self.cfg.start_cash + sum(t.cash for t in self.books.values() if not (t.active or abs(t.pos) > 1e-9))
        for t in live:
            ob = books.get(t.yes_token)
            if not ob or not ob["bids"] or not ob["asks"]:
                if abs(t.pos) > 1e-9:
                    self.settle(t, now)
                equity += t.cash + t.pos * (t.last_mid if t.last_mid is not None else 0.5)
                continue
            (bid, bid_size), (ask, ask_size) = ob["bids"][0], ob["asks"][0]
            mid = (bid + ask) / 2
            fair = fair_value(t, spots[t.asset], self.surfaces[t.asset], now) if t.asset in self.surfaces else None
            t.last_mid, t.last_fair = mid, fair
            if fair is not None:
                action = take_order(t, self.cfg, fair, now, bid, bid_size, ask, ask_size,
                                    self.halted, deployed, one_way)
                if action is not None:
                    self._fill(t, now, action.shares, action.price, action.reason, mid, fair)
                    if action.reason == "take":
                        risk = abs(action.shares) * (action.price if action.shares > 0 else 1 - action.price)
                        t.last_entry = now
                        deployed += risk
                        one_way[bearish(t, action.shares)] += risk
            equity += t.cash + t.pos * mid
        if equity <= self.cfg.start_cash - self.cfg.stop_loss:
            self.halted = True
        snap = {"ts": now, "equity": round(equity, 2), "pnl": round(equity - self.cfg.start_cash, 2),
                "deployed": round(sum(exposure(t.pos, t.last_mid if t.last_mid is not None else 0.5) for t in self.books.values()), 2),
                "markets": sum(t.active for t in self.books.values()), "resting": 0, "rewards": 0.0, "halted": self.halted,
                "priced": sum(t.active and t.last_fair is not None for t in self.books.values())}
        if self.version:
            snap["version"] = self.version
        self._log("equity.jsonl", snap)
        self._save()
        return snap

    def step(self) -> None:
        try:
            s = self.cycle()
            print(f"[{datetime.fromtimestamp(s['ts'], timezone.utc):%H:%M:%S}] options equity ${s['equity']:.2f} pnl {s['pnl']:+.2f} "
                  f"deployed ${s['deployed']:.0f} markets {s['markets']} priced {s['priced']}{' HALTED' if s['halted'] else ''}", flush=True)
        except Exception as e:  # an API hiccup must not stop the other strategies
            print(f"options cycle failed: {type(e).__name__}: {e}", flush=True)
