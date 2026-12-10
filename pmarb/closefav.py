"""Paper strategy six: in the last ten minutes of the New York session, follow a taker into the favourite.

Trial 40 (research/index_close). Daily "up or down" and "close above" markets on shares and indexes end on the
16:00 New York close. In the ten minutes before it, the first taker buy at a price above 0.50 and at most 0.90
won 80% of the time at an average price of 0.745 on 230 trading days: +4.88c a share after the fee (t 3.4).
The next buyer of the same side, up to a minute later, did as well. That is what takers paid. What the book
would have held for one more order is not in the tape, and this run measures it:

- from `lead_s` seconds before a market's end, the public trade feed of the day's markets is read on every poll;
- the first taker buy in the window at a price in the band names the market's side (the trigger);
- that side is then bought on paper at its best ask, on the first poll in the window that shows the ask in the
  same band, for `stake_usd` or the shares showing there if fewer, and held to resolution;
- every bet logs the trigger's price and time, how late it was seen and what the ask was, so the cost of
  arriving after the trigger can be measured from the machine this runs on. A trigger whose ask never came
  back into the band is logged too.

It places no orders. The service's poll, every 20 seconds, drives it; a market is read only in its window and
until it settles. State and logs use the layout of the other paper runs (state.json, equity.jsonl,
fills.jsonl), so the status endpoint and trial scoring read them: a bet on the second outcome is booked as a
short position in the first, as pmarb/taker.py books NO.
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from .api import CLOB, DATA, GAMMA, Api
from .fills import book_paper_fill

NEW_YORK = ZoneInfo("America/New_York")
FLAT = 1e-9
TRADE_BATCH = 20  # markets in one request to the trade feed
SERIES = (
    "aapl-daily-up-down", "aapl-multi-strikes-weekly", "amzn-daily-up-down", "amzn-multi-strikes-weekly",
    "coin-daily-up-or-down", "dow-jones-daily-up-or-down", "ewy-daily-up-or-down", "googl-daily-up-down",
    "googl-multi-strikes-weekly", "hood-daily-up-or-down", "meta-daily-up-down", "meta-multi-strikes-weekly",
    "msft-daily-up-down", "msft-multi-strikes-weekly", "mu-daily-up-or-down", "ndx-daily-up-or-down",
    "ndx-multi-strikes-weekly", "nflx-daily-up-or-down", "nvda-daily-up-down", "nvda-multi-strikes-weekly",
    "open-daily-up-or-down", "pltr-daily-up-or-down", "rklb-daily-up-or-down", "russell-2000-daily-up-or-down",
    "spcx-daily-up-or-down", "spx-daily-up-or-down", "spx-multi-strikes-weekly", "spy-daily-close-uo",
    "spy-daily-up-or-down", "tsla-daily-up-down", "tsla-multi-strikes-weekly",
)  # the 31 series of trials 39 and 40


@dataclass
class CloseConfig:
    strategy: str = "closefav"
    run: str = "close1"
    start_cash: float = 1000.0
    stake_usd: float = 25.0  # cash put into one market
    min_shares: float = 5.0  # the exchange's smallest order; an ask that cannot fill this many is not a bet
    max_open_usd: float = 500.0  # cost of bets not yet settled
    stop_loss: float = 200.0  # equity this far below the start halts new bets
    lead_s: int = 600  # the window: this many seconds before a market's end
    band: tuple[float, float] = (0.50, 0.90)  # a price counts above the first and at or under the second
    series: tuple[str, ...] = SERIES
    close_time: str = "16:00"  # New York time; a market that ends at any other time is left alone
    skip_days: tuple[str, ...] = ("2026-12-24",)  # half-days: the session has closed before the window opens
    list_every_s: int = 300  # how often the day's markets are looked up in the half hour before the window
    poll_s: float = 20.0


@dataclass
class Book:
    """One market and the paper position in it. Field names match pmarb.taker.Target where they overlap."""

    slug: str
    question: str
    condition_id: str
    yes_token: str
    no_token: str
    end: int
    fee_rate: float = 0.0
    category: str = "finance"
    pos: float = 0.0  # shares of the first outcome; negative means shares of the second
    cash: float = 0.0
    cost: float = 0.0  # what the open bet cost, fee included
    orders: dict = field(default_factory=dict)  # always empty: this strategy never rests orders
    last_mid: float | None = None
    cooldown_until: int = 0
    active: bool = True
    trigger: dict | None = None  # the taker buy that named the side: ts, side (0 or 1), price, shares, seen
    tries: int = 0  # polls on which the side's ask was read after the trigger
    last_ask: float | None = None  # that ask at the latest of them
    done: bool = False  # bet made, or the window ended without one
    settle_after: float = 0.0


def in_band(price: float | None, band: tuple[float, float]) -> bool:
    return price is not None and band[0] < price <= band[1]


def closes_at(end: int, cfg: CloseConfig) -> bool:
    """True for a market that ends at the session's close on a day that is not a listed half-day."""
    local = datetime.fromtimestamp(end, NEW_YORK)
    return local.strftime("%H:%M") == cfg.close_time and local.strftime("%Y-%m-%d") not in cfg.skip_days


def first_trigger(trades: list[dict], book: Book, cfg: CloseConfig) -> dict | None:
    """The earliest taker buy of `book` stamped in its window at a price in the band, or None."""
    hits = [t for t in trades
            if t.get("condition_id") == book.condition_id and t.get("side") == "BUY" and t.get("outcome_index") in (0, 1)
            and book.end - cfg.lead_s <= t["timestamp"] < book.end and in_band(t.get("price"), cfg.band)]
    if not hits:
        return None
    t = min(hits, key=lambda t: t["timestamp"])
    return {"ts": int(t["timestamp"]), "side": int(t["outcome_index"]), "price": float(t["price"]), "shares": float(t["size"])}


def find_markets(api: Api, cfg: CloseConfig, end: int) -> list[dict]:
    """Open markets of the configured series whose events end at `end`."""
    stamp = lambda ts: datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    out, offset = [], 0
    while True:
        page = api._request("GET", f"{GAMMA}/events", params={"closed": "false", "end_date_min": stamp(end - 60),
                                                               "end_date_max": stamp(end + 60), "limit": 100, "offset": offset})
        for event in page:
            if any((s.get("slug") or "") in cfg.series for s in event.get("series") or []):
                out += event.get("markets") or []
        offset += len(page)
        if len(page) < 100:
            return out


def recent_trades(api: Api, conditions: list[str]) -> list[dict]:
    """The newest taker trades of these markets, 500 a batch of markets. The feed is cached per URL, so each
    request carries a throwaway parameter."""
    out = []
    for i in range(0, len(conditions), TRADE_BATCH):
        params = {"condition": ",".join(conditions[i:i + TRADE_BATCH]), "limit": 500, "takerOnly": "true", "_": int(time.time())}
        out += api._request("GET", f"{DATA}/trades", params=params).get("data") or []
    return out


def resolution(api: Api, slug: str) -> float | None:
    """1.0 or 0.0 for the first outcome once the market has resolved, else None."""
    rows = api._request("GET", f"{GAMMA}/markets", params={"slug": slug, "closed": "true", "_": int(time.time())})
    try:
        prices = [float(x) for x in json.loads(rows[0].get("outcomePrices") or "[]")] if rows else []
    except (TypeError, ValueError):
        return None
    return prices[0] if sorted(prices) == [0.0, 1.0] else None


class CloseFav:
    def __init__(self, api: Api, cfg: CloseConfig, out: Path, version: str = "", clock=time.time,
                 markets=find_markets, trades=recent_trades, resolve=resolution):
        self.api, self.cfg, self.out, self.version, self.clock = api, cfg, out, version, clock
        self.find_markets, self.recent_trades, self.resolution = markets, trades, resolve
        self.started, self.halted, self.banked, self.listed = int(clock()), False, 0.0, 0
        self.counts = {"signals": 0, "bets": 0, "gone": 0}
        self.books: dict[str, Book] = {}
        out.mkdir(parents=True, exist_ok=True)
        path = out / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            self.started, self.halted, self.banked = state["started"], state["halted"], state.get("banked", 0.0)
            self.listed = state.get("listed", 0)
            self.counts.update(state.get("counts") or {})
            self.books = {b["slug"]: Book(**b) for b in state["books"]}

    # --- state and logs
    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "banked": self.banked, "listed": self.listed,
                 "counts": self.counts, "books": [asdict(b) for b in self.books.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _fill(self, b: Book, ts: int, shares: float, price: float, via: str, extra: dict | None = None) -> None:
        """Book `shares` of the first outcome bought (positive) or sold (negative) at `price`, with the taker fee unless settling."""
        fee = 0.0 if via == "settle" else b.fee_rate * price * (1 - price) * abs(shares)
        book_paper_fill(b, shares, price, fee)
        self._log("fills.jsonl", {"ts": ts, "slug": b.slug, "category": b.category, "side": "bid" if shares > 0 else "ask", "price": round(price, 4),
                                  "shares": round(abs(shares), 2), "mid": b.last_mid, "pos": round(b.pos, 2), "via": via, "fair": None,
                                  "fee": round(fee, 4), **(extra or {})})

    def equity(self) -> float:
        return self.cfg.start_cash + self.banked + sum(b.cash + b.pos * (b.last_mid if b.last_mid is not None else 0.5) for b in self.books.values())

    def open_cost(self) -> float:
        return sum(b.cost for b in self.books.values())

    # --- the day's markets
    def next_close(self, now: float) -> int:
        """The next time the clock in New York shows the session's close, today's included until it has passed."""
        hour, minute = (int(x) for x in self.cfg.close_time.split(":"))
        local = datetime.fromtimestamp(now, NEW_YORK)
        close = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if close.timestamp() <= now:
            close = datetime.fromtimestamp(now + 86400, NEW_YORK).replace(hour=hour, minute=minute, second=0, microsecond=0)
        return int(close.timestamp())

    def list_markets(self, now: float) -> None:
        """Look up the markets of the coming close, every few minutes in the half hour before their window."""
        close = self.next_close(now)
        if not (close - self.cfg.lead_s - 1800 <= now < close) or now - self.listed < self.cfg.list_every_s or not closes_at(close, self.cfg):
            return
        self.listed = int(now)
        for m in self.find_markets(self.api, self.cfg, close):
            try:
                yes, no = json.loads(m["clobTokenIds"])
                fee = m.get("feeSchedule") or {}
                book = Book(m["slug"], m.get("question") or m["slug"], m["conditionId"], yes, no, close,
                            float(fee.get("rate") or 0.0) if m.get("feesEnabled") else 0.0)
            except (TypeError, KeyError, ValueError):
                continue
            if book.slug not in self.books and not m.get("closed"):
                self.books[book.slug] = book

    # --- the window
    def read(self, books: list[Book]) -> dict[str, dict]:
        """Best ask with its size, and best bid, of each outcome: {slug: {0: (ask, size, bid), 1: (...)}}."""
        raw = self.api.books([t for b in books for t in (b.yes_token, b.no_token)]) if books else {}
        out = {}
        for b in books:
            sides = {}
            for side, token in ((0, b.yes_token), (1, b.no_token)):
                ladder = raw.get(token) or {"asks": [], "bids": []}
                ask, size = ladder["asks"][0] if ladder["asks"] else (None, 0.0)
                sides[side] = (ask, size, ladder["bids"][0][0] if ladder["bids"] else None)
            out[b.slug] = sides
            if sides[0][0] is not None and sides[0][2] is not None:
                b.last_mid = round((sides[0][0] + sides[0][2]) / 2, 4)
        return out

    def window(self, now: float) -> None:
        """Find triggers in the markets whose window is open, and bet where a trigger's side still shows an ask in the band."""
        cfg = self.cfg
        live = [b for b in self.books.values() if b.active and not b.done and b.end - cfg.lead_s <= now < b.end]
        waiting = [b for b in live if b.trigger is None]
        if waiting:
            trades = self.recent_trades(self.api, [b.condition_id for b in waiting])
            for b in waiting:
                b.trigger = first_trigger(trades, b, cfg)
                if b.trigger is not None:
                    b.trigger["seen"] = int(now)
                    self.counts["signals"] += 1
        chosen = [b for b in live if b.trigger is not None]
        asks = self.read(chosen)
        for b in chosen:
            side = b.trigger["side"]
            ask, size, _ = asks[b.slug][side]
            b.tries, b.last_ask = b.tries + 1, ask
            if not in_band(ask, cfg.band):
                continue
            shares = round(min(cfg.stake_usd / ask, size), 2)
            cost = shares * ask * (1 + b.fee_rate * (1 - ask))
            if shares < cfg.min_shares or self.halted or self.open_cost() + cost > cfg.max_open_usd:
                continue
            extra = {"bet": side, "trigger_ts": b.trigger["ts"], "trigger_price": b.trigger["price"], "trigger_shares": b.trigger["shares"],
                     "seen_s": b.trigger["seen"] - b.trigger["ts"], "wait_s": int(now) - b.trigger["ts"], "tries": b.tries,
                     "ask": ask, "ask_shares": round(size, 1), "left_s": b.end - int(now)}
            self._fill(b, int(now), shares if side == 0 else -shares, ask if side == 0 else 1 - ask, "take", extra)
            b.cost, b.done = cost, True
            self.counts["bets"] += 1

    def close_out(self, now: float) -> None:
        """After the end: log the triggers that got no bet, settle bets at the real outcome, forget a settled market after a day."""
        for b in list(self.books.values()):
            if not b.active:
                if now >= b.end + 86400:
                    self.banked += b.cash
                    del self.books[b.slug]
                continue
            if now < b.end:
                continue
            if not b.done:
                b.done = True
                if b.trigger is not None:
                    self.counts["gone"] += 1
                    self._log("misses.jsonl", {"ts": int(now), "slug": b.slug, **b.trigger, "tries": b.tries, "last_ask": b.last_ask})
            if abs(b.pos) < FLAT:
                if abs(b.cash) < FLAT:  # never traded: nothing to keep
                    del self.books[b.slug]
                else:
                    b.active = False
            elif now >= b.settle_after:
                b.settle_after = now + 300
                outcome = self.resolution(self.api, b.slug)
                if outcome is not None:
                    b.last_mid = outcome
                    self._fill(b, int(now), -b.pos, outcome, "settle")
                    b.pos, b.cost, b.active = 0.0, 0.0, False
                else:  # until it resolves the position is marked at the book, which after the close shows the result
                    self.read([b])

    # --- the service's poll
    def cycle(self) -> dict:
        now = self.clock()
        for task in (self.list_markets, self.window, self.close_out):
            try:
                task(now)
            except Exception as e:  # a failed read must not leave a hole in the equity log
                print(f"closefav {task.__name__} failed: {type(e).__name__}: {e}", flush=True)
        equity = self.equity()
        if equity <= self.cfg.start_cash - self.cfg.stop_loss:
            self.halted = True
        snap = {"ts": int(now), "equity": round(equity, 2), "pnl": round(equity - self.cfg.start_cash, 2), "deployed": round(self.open_cost(), 2),
                "markets": sum(b.active for b in self.books.values()), "resting": 0, "rewards": 0.0, "halted": self.halted,
                "priced": self.counts["signals"], **{k: self.counts[k] for k in ("bets", "gone")}}
        if self.version:
            snap["version"] = self.version
        self._log("equity.jsonl", snap)
        self._save()
        return snap

    def step(self) -> None:
        try:
            s = self.cycle()
            print(f"[{datetime.fromtimestamp(s['ts'], timezone.utc):%H:%M:%S}] closefav equity ${s['equity']:.2f} pnl {s['pnl']:+.2f} "
                  f"open ${s['deployed']:.0f} markets {s['markets']} signals {s['priced']} bets {s['bets']}{' HALTED' if s['halted'] else ''}", flush=True)
        except Exception as e:  # a failed write must not stop the other strategies
            print(f"closefav cycle failed: {type(e).__name__}: {e}", flush=True)
