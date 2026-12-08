"""Paper strategy five: buy a side of a 5-minute Bitcoin market, mid-window, when Binance is ahead of the book.

Trial 27 (research/mid_window). At 60, 120, 180 and 240 seconds into each market a model on Binance prices to
the second gives the chance of Up. When that chance beats the cost of a side (its ask plus the taker fee) by
`margin`, the side is bought and held to resolution. The model is no better than the market at calling the
outcome; the gain in the backtest is being about a second ahead of the book, so everything here is about time:

- the Binance second that begins at the checkpoint closes one second later and arrives on a stream; the chance
  is computed as soon as it does. A checkpoint whose second is later than `max_ready_s` is skipped;
- the book is read at once, on a connection opened half a second before, and that read decides whether there
  is a bet;
- the bet is filled at the ask shown by the first read sent `fill_delay_s` or more after the chance was ready,
  whatever that ask then is, for the shares showing there. This is the rule of the live shadow run
  (research/mid_window/PLAN_LIVE.txt), where the price half a second later was 0.46c a share worse than the
  backtest assumed and one second later 0.87c worse;
- the book is read on for `watch_s`, and every bet logs the asks it saw, so the cost of each tenth of a second
  can be measured from the machine this runs on.

It places no orders, so it cannot show whether a real order would be matched at the ask it reads. The loop that
polls the other paper runs every 20 seconds is too slow for this, so the runner keeps a thread of its own; step()
only records equity. The thread stops when step() is no longer called. State and logs use the layout of the
other paper runs (state.json, equity.jsonl, fills.jsonl), so the status endpoint and trial scoring read them:
a Down share is booked as a short Up share, as pmarb/taker.py books NO.

The models are trial 27's, written out as numbers in midwindow_model.json by research/mid_window/export_model.py.
"""

from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import requests

from .api import CLOB, GAMMA
from .fills import book_paper_fill

MODEL = Path(__file__).with_name("midwindow_model.json")
KLINES = "https://data-api.binance.vision/api/v3/klines"
STREAM = "wss://data-stream.binance.vision/ws/{symbol}@kline_1s"
HISTORY = 4000  # seconds of Binance one checkpoint looks back over: an hour, the window, and room
FLAT = 1e-9


@dataclass
class MidConfig:
    strategy: str = "midwin"
    run: str = "mid1"
    start_cash: float = 1000.0
    stake_usd: float = 5.0  # cash put into one bet
    min_shares: float = 5.0  # the exchange's smallest order; a bet the ask cannot fill to this size is not made
    max_open_usd: float = 100.0  # cost of bets not yet settled
    stop_loss: float = 500.0  # equity this far below the start halts new bets
    margin: float = 0.03  # chance minus ask minus fee needed to bet
    checks: tuple[int, ...] = (60, 120, 180, 240)  # seconds into the window
    max_ready_s: float = 0.5  # skip a checkpoint whose Binance second arrives later than this after it closes
    fill_delay_s: float = 0.5  # the bet is filled at the ask this long after the chance was ready
    watch_s: float = 2.5  # keep reading the book this long after the chance was ready, for the record
    price_band: tuple[float, float] = (0.01, 0.99)
    slug: str = "btc-updown-5m"
    symbol: str = "btcusdt"
    window_s: int = 300
    poll_s: float = 20.0


@dataclass
class Book:
    """One market and the paper position in it. Field names match pmarb.taker.Target where they overlap."""

    slug: str
    question: str
    condition_id: str
    yes_token: str
    no_token: str
    start: int
    end: int
    fee_rate: float = 0.0
    category: str = "crypto"
    pos: float = 0.0  # Up shares; negative means Down shares held
    cash: float = 0.0
    cost: float = 0.0  # what the open bets cost, fee included
    orders: dict = field(default_factory=dict)  # always empty: this strategy never rests orders
    last_mid: float | None = None
    cooldown_until: int = 0
    active: bool = True
    checked: list = field(default_factory=list)  # checkpoints already handled
    settle_after: float = 0.0


class Model:
    """Boosted trees written as arrays: feature (-1 at a leaf), threshold (the value at a leaf), left, right."""

    def __init__(self, path: Path = MODEL):
        data = json.loads(Path(path).read_text())
        self.names, self.trees = data["names"], {int(check): trees for check, trees in data["checks"].items()}

    def chance(self, check: int, x: list[float]) -> float:
        total = 0.0
        for feature, threshold, left, right in self.trees[check]:
            n = 0
            while feature[n] >= 0:
                n = left[n] if x[feature[n]] <= threshold[n] else right[n]
            total += threshold[n]
        return 1 / (1 + math.exp(-total))


def inputs(close: list[float], volume: list[float], buy: list[float], start: int, check: int, window: int = 300) -> list[float]:
    """Trial 27's sixteen inputs. The lists hold the HISTORY seconds that end with the second beginning at the
    checkpoint; the arithmetic is research/mid_window/backtest.py's Seconds.inputs."""
    i = len(close) - 1  # the second that begins at the checkpoint
    s = i - check  # the second that begins at the market's start
    px = close[i]
    lead = math.log(px / (sum(close[s - 60:s]) / 60))
    square = lambda k: sum(math.log(close[j] / close[j - 1]) ** 2 for j in range(i - k + 1, i + 1))  # noqa: E731
    vol = {k: math.sqrt(square(k) / k) for k in (60, 900, 3600)}
    left = max(window - check - 30, 15)  # to the middle of the closing minute
    flow = lambda k: (2 * sum(buy[i - k + 1:]) - sum(volume[i - k + 1:])) / max(sum(volume[i - k + 1:]), 1e-9)  # noqa: E731
    hour = 2 * math.pi * (start % 86400) / 86400
    return ([lead, lead / max(vol[900] * math.sqrt(left), 1e-9)]
            + [math.log(px / close[i - k]) for k in (5, 15, 60, 300, 900)] + [vol[60], vol[900], vol[3600]]
            + [flow(k) for k in (15, 60, 300)]
            + [sum(volume[i - 59:]) / 60 / max(sum(volume[i - 3599:]) / 3600, 1e-9), math.sin(hour), math.cos(hour)])


def decide(chance: float, up_ask: float | None, down_ask: float | None, rate: float, cfg: MidConfig) -> str | None:
    """"up", "down" or None: the side whose cost the chance beats by the margin, the better of the two if both."""
    lo, hi = cfg.price_band

    def edge(p: float, ask: float | None) -> float:
        return p - ask - rate * ask * (1 - ask) if ask is not None and lo < ask < hi else -9.0

    up, down = edge(chance, up_ask), edge(1 - chance, down_ask)
    if up >= cfg.margin and up >= down:
        return "up"
    return "down" if down >= cfg.margin else None


class Tape:
    """Binance seconds: history from the public klines, then each closed second from the stream."""

    def __init__(self, symbol: str, clock=time.time, sleep=time.sleep):
        self.symbol, self.clock, self.sleep = symbol, clock, sleep
        self.bars: dict[int, tuple[float, float, float]] = {}  # second -> close, volume, taker buy volume
        self.last = 0  # the newest second known to be final
        self.session = requests.Session()

    def put(self, second: int, close: float, volume: float, buy: float) -> None:
        self.bars[second] = (close, volume, buy)
        self.last = max(self.last, second)

    def pull(self, end: int, limit: int = 1000) -> None:
        """The `limit` seconds up to and including `end`, which must already be closed."""
        params = {"symbol": self.symbol.upper(), "interval": "1s", "limit": limit, "endTime": end * 1000 + 999}
        for bar in self.session.get(KLINES, params=params, timeout=5).json():
            self.put(int(bar[0]) // 1000, float(bar[4]), float(bar[5]), float(bar[9]))

    def repair(self, upto: int) -> None:
        """Fetch what is missing of the HISTORY seconds ending at `upto`, and forget what is older."""
        end = upto
        while end > upto - HISTORY:
            if any(second not in self.bars for second in range(max(end - 999, upto - HISTORY + 1), end + 1)):
                self.pull(end)
            end -= 1000
        for second in [second for second in list(self.bars) if second <= upto - HISTORY - 600]:
            del self.bars[second]

    def listen(self, alive) -> None:
        """Closed seconds from the stream until alive() is false. Reconnects by itself."""
        import websocket  # websocket-client; imported here so that tests and the other kinds do not need it

        while alive():
            try:
                stream = websocket.create_connection(STREAM.format(symbol=self.symbol), timeout=10)
                try:
                    while alive():
                        bar = json.loads(stream.recv())["k"]
                        if bar["x"]:
                            self.put(int(bar["t"]) // 1000, float(bar["c"]), float(bar["v"]), float(bar["V"]))
                finally:
                    stream.close()
            except Exception as error:  # a dropped stream must not end the thread
                print(f"midwin stream: {type(error).__name__}: {error}", flush=True)
                self.sleep(1)

    def window(self, last: int) -> tuple[list[float], list[float], list[float]] | None:
        """Close, volume and buy volume of the HISTORY seconds ending with `last`. A second with no bar carries
        the close before it. None if the newest 20 seconds are not all there or more than 5 are missing in all."""
        seconds = range(last - HISTORY + 1, last + 1)
        missing = [second for second in seconds if second not in self.bars]
        if len(missing) > 5 or (missing and (missing[-1] > last - 20 or missing[0] == seconds[0])):
            return None
        close, volume, buy = [], [], []
        for second in seconds:
            c, v, b = self.bars.get(second) or (close[-1], 0.0, 0.0)
            close.append(c), volume.append(v), buy.append(b)
        return close, volume, buy


def read_books(session: requests.Session, book: Book) -> dict | None:
    """Best ask with its size, and best bid, of each side now. None if the read failed."""
    try:
        rows = {b["asset_id"]: b for b in session.post(f"{CLOB}/books", json=[{"token_id": book.yes_token}, {"token_id": book.no_token}], timeout=3).json()}
        out = {}
        for side, token in (("up", book.yes_token), ("down", book.no_token)):
            asks = [(float(x["price"]), float(x["size"])) for x in rows[token].get("asks") or [] if float(x["size"]) > 0]
            bids = [float(x["price"]) for x in rows[token].get("bids") or [] if float(x["size"]) > 0]
            out[side] = (*(min(asks) if asks else (None, 0.0)), max(bids) if bids else None)
        return out
    except (requests.RequestException, KeyError, ValueError, TypeError):
        return None


def find_market(session: requests.Session, slug: str, fresh: bool = False) -> dict | None:
    """The market of an event. Gamma's answers are cached for five minutes; `fresh` adds a throwaway parameter
    so that a market that has just resolved is seen as resolved."""
    try:
        params = {"slug": slug, "_": int(time.time())} if fresh else {"slug": slug}
        events = session.get(f"{GAMMA}/events", params=params, timeout=5).json()
        return events[0]["markets"][0] if events else None
    except (requests.RequestException, KeyError, ValueError, IndexError, TypeError):
        return None


class MidWindow:
    def __init__(self, api, cfg: MidConfig, out: Path, version: str = "", clock=time.time, sleep=time.sleep,
                 tape: Tape | None = None, books=read_books, market=find_market, model: Model | None = None, thread: bool = True):
        self.cfg, self.out, self.version = cfg, out, version
        self.clock, self.sleep = clock, sleep
        self.read_books, self.find_market = books, market
        self.model = model or Model()
        self.tape = tape or Tape(cfg.symbol, clock, sleep)
        self.session = requests.Session()  # the thread's own: the service's Api waits between calls
        self.lock = threading.Lock()
        self.started, self.halted, self.banked = int(clock()), False, 0.0
        self.counts = {"checks": 0, "late": 0, "blind": 0, "signals": 0, "bets": 0}
        self.books: dict[str, Book] = {}
        out.mkdir(parents=True, exist_ok=True)
        path = out / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            self.started, self.halted, self.banked = state["started"], state["halted"], state.get("banked", 0.0)
            self.counts.update(state.get("counts") or {})
            self.books = {b["slug"]: Book(**b) for b in state["books"]}
        self.beat = clock()
        if thread:
            threading.Thread(target=self.tape.listen, args=(self.alive,), daemon=True).start()
            threading.Thread(target=self.run, daemon=True).start()

    def alive(self) -> bool:
        """False once step() has not been called for a while: the service dropped this runner."""
        return self.clock() - self.beat < max(180.0, 6 * self.cfg.poll_s)

    # --- state and logs
    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "banked": self.banked, "counts": self.counts,
                 "books": [asdict(b) for b in self.books.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _fill(self, b: Book, ts: int, shares: float, price: float, via: str, chance: float | None, extra: dict | None = None) -> None:
        """Book `shares` of Up bought (positive) or sold (negative) at `price`, with the taker fee unless settling."""
        fee = 0.0 if via == "settle" else b.fee_rate * price * (1 - price) * abs(shares)
        book_paper_fill(b, shares, price, fee)
        self._log("fills.jsonl", {"ts": ts, "slug": b.slug, "category": b.category, "side": "bid" if shares > 0 else "ask", "price": round(price, 4),
                                  "shares": round(abs(shares), 2), "mid": b.last_mid, "pos": round(b.pos, 2), "via": via,
                                  "fair": None if chance is None else round(chance, 4), "fee": round(fee, 4), **(extra or {})})

    def equity(self) -> float:
        return self.cfg.start_cash + self.banked + sum(b.cash + b.pos * (b.last_mid if b.last_mid is not None else 0.5) for b in self.books.values())

    def open_cost(self) -> float:
        return sum(b.cost for b in self.books.values())

    # --- the service's poll: equity only
    def cycle(self) -> dict:
        self.beat = self.clock()
        with self.lock:
            now = int(self.beat)
            equity = self.equity()
            if equity <= self.cfg.start_cash - self.cfg.stop_loss:
                self.halted = True
            snap = {"ts": now, "equity": round(equity, 2), "pnl": round(equity - self.cfg.start_cash, 2), "deployed": round(self.open_cost(), 2),
                    "markets": sum(b.active for b in self.books.values()), "resting": 0, "rewards": 0.0, "halted": self.halted,
                    "priced": self.counts["checks"], **{k: self.counts[k] for k in ("late", "blind", "signals", "bets")}}
            if self.version:
                snap["version"] = self.version
            self._log("equity.jsonl", snap)
            self._save()
        return snap

    def step(self) -> None:
        try:
            s = self.cycle()
            print(f"[{datetime.fromtimestamp(s['ts'], timezone.utc):%H:%M:%S}] midwin equity ${s['equity']:.2f} pnl {s['pnl']:+.2f} "
                  f"open ${s['deployed']:.0f} checkpoints {s['priced']} bets {s['bets']} late {s['late']}{' HALTED' if s['halted'] else ''}", flush=True)
        except Exception as e:  # a failed write must not stop the other strategies
            print(f"midwin cycle failed: {type(e).__name__}: {e}", flush=True)

    # --- the thread
    def market(self, start: int) -> Book | None:
        slug = f"{self.cfg.slug}-{start}"
        if slug in self.books:
            return self.books[slug]
        m = self.find_market(self.session, slug)
        try:
            yes, no = json.loads(m["clobTokenIds"])
            fee = m.get("feeSchedule") or {}
            b = Book(slug, m.get("question") or slug, m["conditionId"], yes, no, start, start + self.cfg.window_s,
                     float(fee.get("rate") or 0.0) if m.get("feesEnabled") else 0.0)
        except (TypeError, KeyError, ValueError):
            return None
        with self.lock:
            self.books[slug] = b
        return b

    def settle(self) -> None:
        """Pay out ended markets at their real outcome; fold settled ones into the banked total after an hour."""
        now = self.clock()
        for b in list(self.books.values()):
            if b.active and now >= b.end + 20 and now >= b.settle_after:
                if abs(b.pos) < FLAT:
                    with self.lock:
                        b.active = False
                    continue
                b.settle_after = now + 30
                m = self.find_market(self.session, b.slug, fresh=True)
                try:
                    prices = [float(x) for x in json.loads((m or {}).get("outcomePrices") or "[]")]
                except (TypeError, ValueError):
                    continue
                if m and m.get("closed") and sorted(prices) == [0.0, 1.0]:
                    with self.lock:
                        b.last_mid = prices[0]
                        self._fill(b, int(now), -b.pos, prices[0], "settle", None)
                        b.pos, b.cost, b.active = 0.0, 0.0, False
            elif not b.active and now >= b.end + 3600:
                with self.lock:
                    self.banked += b.cash
                    del self.books[b.slug]

    def checkpoint(self, b: Book, check: int) -> dict:
        """Wait for the checkpoint's Binance second, value the market, read the book and book a paper bet if the rule says so."""
        cfg, moment = self.cfg, b.start + check
        b.checked.append(check)
        self.counts["checks"] += 1
        closes = moment + 1  # when the second that begins at the checkpoint is over
        self.sleep(max(0.0, moment + 0.4 - self.clock()))
        if self.clock() < moment + 0.8:  # a read ahead of time, so that the read that decides does not wait for a new connection
            self.read_books(self.session, b)
        while self.tape.last < moment and self.clock() <= closes + cfg.max_ready_s:
            self.sleep(0.005)
        late = self.tape.last < moment or self.clock() > closes + cfg.max_ready_s
        seen = None if late else self.tape.window(moment)
        if seen is None:
            self.counts["late" if late else "blind"] += 1
            return {"check": check, "skip": "late" if late else "blind"}
        chance = self.model.chance(check, inputs(*seen, b.start, check, cfg.window_s))
        ready = self.clock()
        side = fill = None
        decided, reads = False, []
        while self.clock() < ready + cfg.watch_s:
            sent = self.clock()
            book = self.read_books(self.session, b)
            if book is not None:
                if book["up"][0] is not None and book["up"][2] is not None:
                    b.last_mid = round((book["up"][0] + book["up"][2]) / 2, 4)
                if not decided:
                    decided = True
                    if sent - ready < cfg.fill_delay_s and not self.halted and self.open_cost() + cfg.stake_usd <= cfg.max_open_usd:
                        side = decide(chance, book["up"][0], book["down"][0], b.fee_rate, cfg)
                        self.counts["signals"] += side is not None
                if side is not None:
                    ask, size = book[side][0], book[side][1]
                    reads.append([round(sent - ready, 3), round(self.clock() - ready, 3), ask, round(size, 1)])
                    if fill is None and sent - ready >= cfg.fill_delay_s:
                        shares = round(min(cfg.stake_usd / ask, size), 2) if ask is not None and 0 < ask < 1 else 0.0
                        fill = (int(self.clock()), ask, shares)
                elif decided:
                    break
            self.sleep(max(0.0, 0.1 - (self.clock() - sent)))
        result = {"check": check, "chance": chance, "side": side, "ready": round(ready - closes, 3)}
        if side is not None and fill is not None and fill[2] >= cfg.min_shares:
            ts, ask, shares = fill
            extra = {"check": check, "bet": side, "ready": round(ready - closes, 3), "asks": reads}
            with self.lock:
                self._fill(b, ts, shares if side == "up" else -shares, ask if side == "up" else 1 - ask, "take", chance, extra)
                b.cost += shares * ask * (1 + b.fee_rate * (1 - ask))
                self.counts["bets"] += 1
            result.update(price=ask, shares=shares)
        return result

    def run(self) -> None:
        """Every checkpoint of every window, until the service stops calling step()."""
        cfg = self.cfg
        while self.alive():
            try:
                now = self.clock()
                start = int(now // cfg.window_s) * cfg.window_s
                due = [(s + c, s, c) for s in (start, start + cfg.window_s) for c in cfg.checks if s + c - 5 > now]
                moment, start, check = due[0]
                b = self.market(start)
                self.tape.repair(int(self.clock()) - 2)
                self.settle()
                while self.alive() and self.clock() < moment - 0.5:
                    self.sleep(min(1.0, moment - 0.5 - self.clock()))
                if b is not None and check not in b.checked and self.alive():
                    self.checkpoint(b, check)
            except Exception as error:  # one bad checkpoint must not end the thread
                print(f"midwin thread: {type(error).__name__}: {error}", flush=True)
                self.sleep(5)
