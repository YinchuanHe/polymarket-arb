"""Paper strategy seven: buy the side a clarification note favours, 30 to 300 seconds after it posts.

Trial 43 (research/clarifications). Polymarket posts notes on markets whose rules are in dispute, in a public
feed. A reader that saw only the note, the market's question, its rules and the last price before the post
labelled each note YES, NO or NONE. Takers who bought the labelled side 30 to 300 seconds after the post made
+5.07c a share after fees over 114 texts (t 3.2). That is what takers paid, on notes most of which are older
than the reader's knowledge. This run asks the two things the history cannot: whether the reader picks the
side of a note it cannot have seen resolved, and whether an ask is there for an order that arrives then.

- every poll reads the newest posts of the feed; a text posted to several markets of one event is one note,
  and its market is the one with the most volume among those posted in the first `gather_s` seconds;
- off the polling thread, that market's last taker fill before the post is read, and if it is priced inside
  `pre_band` the reader is asked for a label, with the prompt of the trial, unchanged;
- with a YES or NO label the side is bought on paper, once, on the first poll 30 to 300 seconds after the post
  that shows an ask at `max_price` or less: the asks up to `sweep` above the best one, for `stake_usd` at most;
- the bet is held to resolution, or sold at the bid seven days after the post;
- every note is logged with what was done and why (notes.jsonl), and a label that found no ask is logged too
  (misses.jsonl).

It places no orders. The reader needs credentials for the model in the service's own environment (the
`anthropic` package reads ANTHROPIC_API_KEY); without them every note is logged as UNREAD and nothing is bet.
`python -m pmarb.notes` asks the reader about one made-up note and prints the label, to check the key.
State and logs use the layout of the other paper runs (state.json, equity.jsonl, fills.jsonl): a bet on NO
is booked as a short position in YES, as pmarb/taker.py books it.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .api import DATA, GAMMA, Api
from .fills import book_paper_fill

FLAT = 1e-9
ID_BATCH = 20  # markets in one request to Gamma
# The reader's instructions, byte for byte those of trial 43 (research/clarifications/trial43_reader_prompt.txt).
PROMPT = (
    "You read clarification notes that a prediction market posts on its own markets. For each item you get the note, the market's question, "
    "its rules and the last traded price of YES (0 to 1) before the note was posted. Decide which side the note favours: would a careful "
    "trader who had just read the note expect YES or NO to be worth more than that price?\n"
    "Answer YES if the note makes YES clearly more likely than the price says, NO if it makes NO clearly more likely, and NONE if the note "
    "does not decide the question, only restates the rules, only announces that a clarification may come, or you cannot tell.\n"
    "Use only the text you are given. Do not use anything you may know about how the event turned out.\n"
    "Reply with one line per item and nothing else, in the form `<item number> <YES|NO|NONE>`.")
LABELS = ("YES", "NO", "NONE")


@dataclass
class NoteConfig:
    strategy: str = "notes"
    run: str = "note1"
    start_cash: float = 1000.0
    stake_usd: float = 100.0  # cash put into one market
    min_shares: float = 5.0  # the exchange's smallest order; asks that cannot fill this many are not a bet
    max_open_usd: float = 600.0  # cost of bets not yet closed
    stop_loss: float = 200.0  # equity this far below the start halts new bets
    window: tuple[int, int] = (30, 300)  # seconds after the post in which the bet may be made
    pre_band: tuple[float, float] = (0.05, 0.95)  # the last price of YES before the post has to be inside
    max_price: float = 0.98  # the most paid for a share of the labelled side
    sweep: float = 0.02  # asks up to this far above the best one are taken on the same read
    hold_s: int = 604800  # a bet not resolved this long after the post is sold at the bid
    gather_s: int = 20  # after a text's first post, wait this long for its other markets before choosing one
    reader_model: str = "claude-sonnet-5-5"  # trial 43's reader
    reader_effort: str = "low"
    feed_rows: int = 100  # newest posts read on each poll
    mark_every_s: int = 60  # how often an open bet's book is read for its mark
    settle_every_s: int = 600  # how often an open bet is checked for its resolution
    poll_s: float = 20.0


@dataclass
class Book:
    """One market and the paper position in it. Field names match pmarb.taker.Target where they overlap."""

    slug: str
    question: str
    condition_id: str
    yes_token: str
    no_token: str
    end: int  # when an unresolved bet is sold: the post plus hold_s
    fee_rate: float = 0.0
    category: str = "notes"
    pos: float = 0.0  # shares of YES; negative means shares of NO
    cash: float = 0.0
    cost: float = 0.0  # what the open bet cost, fees included
    orders: dict = field(default_factory=dict)  # always empty: this strategy never rests orders
    last_mid: float | None = None
    cooldown_until: int = 0
    active: bool = True
    key: str = ""  # the note: event and text
    t0: int = 0  # when the note was posted to this market
    pre: float | None = None  # the last price of YES before the post
    label: str = ""  # YES or NO
    tries: int = 0  # polls in the window on which the side's asks were read
    last_ask: float | None = None  # the best of them at the latest read
    done: bool = False  # bet made, or the window ended without one
    marked: float = 0.0
    settle_after: float = 0.0


def stamp(text: str) -> int:
    """Seconds since 1970 of one of the feed's timestamps, which carry up to nine decimals."""
    m = re.match(r"(.*?)(\.\d+)?(Z|[+-]\d\d(?::?\d\d)?)$", text.strip().replace(" ", "T"))
    whole, zone = m.group(1), m.group(3).replace("Z", "+00:00")
    return int(datetime.fromisoformat(whole + (zone + ":00" if len(zone) == 3 else zone)).timestamp())


def note_key(row: dict) -> str:
    return f"{row['eventId']}:{hashlib.sha1((row.get('content') or '').encode()).hexdigest()[:12]}"


def item_text(note: str, question: str, rules: str, pre: float) -> str:
    """One note as the reader of trial 43 saw it."""
    return f"ITEM 1\nNOTE: {note[:3000]}\nQUESTION: {question}\nRULES: {(rules or '')[:2500]}\nLAST PRICE OF YES: {pre:.2f}"


def parse_label(text: str) -> str:
    m = re.search(r"^\s*(?:ITEM\s*)?1[\s:.\-]+(YES|NO|NONE)\b", text or "", re.M)
    return m.group(1) if m else "UNREAD"


def read_feed(api: Api, cfg: NoteConfig) -> list[dict]:
    """The newest posts of the feed, latest post first. The feed is cached per URL, so the request carries a throwaway parameter."""
    return api._request("GET", f"{GAMMA}/market-clarifications",
                        params={"limit": cfg.feed_rows, "order": "txTimestamp", "ascending": "false", "_": int(time.time())})


def find_markets(api: Api, ids: list[int]) -> list[dict]:
    """The open markets among these ids."""
    out = []
    for i in range(0, len(ids), ID_BATCH):
        out += api._request("GET", f"{GAMMA}/markets", params=[("id", k) for k in ids[i:i + ID_BATCH]] + [("limit", 100), ("closed", "false")])
    return out


def last_price(api: Api, condition: str, t0: int, pages: int = 3) -> float | None:
    """The price of YES at the last taker fill stamped before `t0`, or None. The trade feed is newest first."""
    cursor = None
    for _ in range(pages):
        params = {"condition": condition, "limit": 500, "takerOnly": "true", "_": int(time.time())}
        if cursor:
            params["cursor"] = cursor
        page = api._request("GET", f"{DATA}/trades", params=params)
        rows = page.get("data") or []
        before = [t for t in rows if t["timestamp"] < t0 and t.get("outcome_index") in (0, 1)]
        if before:
            t = max(before, key=lambda t: t["timestamp"])
            return float(t["price"]) if t["outcome_index"] == 0 else 1 - float(t["price"])
        cursor = (page.get("pagination") or {}).get("next_cursor")
        if not rows or not cursor:
            return None
    return None


def resolution(api: Api, slug: str) -> float | None:
    """1.0 or 0.0 for YES once the market has resolved, else None."""
    rows = api._request("GET", f"{GAMMA}/markets", params={"slug": slug, "closed": "true", "_": int(time.time())})
    try:
        prices = [float(x) for x in json.loads(rows[0].get("outcomePrices") or "[]")] if rows else []
    except (TypeError, ValueError):
        return None
    return prices[0] if sorted(prices) == [0.0, 1.0] else None


def read_note(cfg: NoteConfig, item: str) -> str:
    """The model's label for one note: YES, NO or NONE. UNREAD when it cannot be had: no package, no
    credentials, an error from the API, a refusal, or an answer in no known form. Never raises."""
    try:
        import anthropic
    except ImportError:
        print("notes reader: the anthropic package is not installed", flush=True)
        return "UNREAD"
    try:
        client = anthropic.Anthropic(timeout=60.0, max_retries=1)
        response = client.messages.create(model=cfg.reader_model, max_tokens=2000, system=PROMPT,
                                          output_config={"effort": cfg.reader_effort},
                                          messages=[{"role": "user", "content": item}])
    except anthropic.AuthenticationError:
        print("notes reader: the key was refused", flush=True)
        return "UNREAD"
    except anthropic.RateLimitError:
        print("notes reader: rate limited", flush=True)
        return "UNREAD"
    except anthropic.APIStatusError as e:
        print(f"notes reader: API error {e.status_code}", flush=True)
        return "UNREAD"
    except anthropic.APIConnectionError:
        print("notes reader: no connection", flush=True)
        return "UNREAD"
    except Exception as e:  # no credentials in the environment raises a plain TypeError
        print(f"notes reader: {type(e).__name__}: {str(e)[:120]}", flush=True)
        return "UNREAD"
    if response.stop_reason != "end_turn":  # a refusal or a cut-off answer is no label
        print(f"notes reader: stopped with {response.stop_reason}", flush=True)
        return "UNREAD"
    return parse_label("".join(block.text for block in response.content if block.type == "text"))


def prepare(api: Api, cfg: NoteConfig, group: dict, markets=find_markets, price=last_price, reader=read_note, clock=time.time) -> dict:
    """Choose a note's market, read its price before the post and ask the reader. Runs off the polling thread.
    Returns {"skip": reason} or the market with its post time, price and label."""
    posted = {int(k): v for k, v in group["markets"].items()}
    best = None
    for m in markets(api, sorted(posted)):
        try:
            yes, no = json.loads(m["clobTokenIds"])
            row = (float(m.get("volume") or 0.0), m["slug"], m["conditionId"], yes, no, int(m["id"]), m)
        except (TypeError, KeyError, ValueError):
            continue
        if not m.get("closed") and row[0] > 0 and (best is None or row[:2] > best[:2]):
            best = row
    if best is None:
        return {"skip": "no open market with volume"}
    _, slug, condition, yes, no, market_id, m = best
    t0 = posted[market_id]
    out = {"slug": slug, "question": m.get("question") or slug, "condition_id": condition, "yes_token": yes, "no_token": no, "t0": t0,
           "fee_rate": float((m.get("feeSchedule") or {}).get("rate") or 0.0) if m.get("feesEnabled") else 0.0}
    out["pre"] = pre = price(api, condition, t0)
    if pre is None:
        return {**out, "skip": "no fill before the post"}
    if not cfg.pre_band[0] <= pre <= cfg.pre_band[1]:
        return {**out, "skip": "price outside the band"}
    if clock() >= t0 + cfg.window[1]:
        return {**out, "skip": "seen too late"}
    started = clock()
    out["label"] = reader(cfg, item_text(group["text"], out["question"], m.get("description") or "", pre))
    out["read_s"] = round(clock() - started, 1)
    return out


class Notes:
    def __init__(self, api: Api, cfg: NoteConfig, out: Path, version: str = "", clock=time.time, feed=read_feed,
                 markets=find_markets, price=last_price, reader=read_note, resolve=resolution, submit=None):
        self.api, self.cfg, self.out, self.version, self.clock = api, cfg, out, version, clock
        self.read_feed, self.resolution = feed, resolve
        self.deps = {"markets": markets, "price": price, "reader": reader, "clock": clock}
        self.side_api = api if submit is not None else Api()  # the worker thread reads with a session of its own
        self.submit = submit or ThreadPoolExecutor(1, thread_name_prefix="notes").submit
        self.started, self.halted, self.banked = int(clock()), False, 0.0
        self.counts = {"notes": 0, "signals": 0, "bets": 0, "gone": 0, "unread": 0}
        self.seen: dict[str, int] = {}  # notes already handled: key -> first post
        self.pending: dict[str, dict] = {}  # notes waiting for their markets or their label
        self.jobs: dict[str, Future] = {}
        self.books: dict[str, Book] = {}
        out.mkdir(parents=True, exist_ok=True)
        path = out / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            self.started, self.halted, self.banked = state["started"], state["halted"], state.get("banked", 0.0)
            self.counts.update(state.get("counts") or {})
            self.seen, self.pending = state.get("seen") or {}, state.get("pending") or {}
            self.books = {b["slug"]: Book(**b) for b in state["books"]}

    # --- state and logs
    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "banked": self.banked, "counts": self.counts,
                 "seen": self.seen, "pending": self.pending, "books": [asdict(b) for b in self.books.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def _fill(self, b: Book, ts: int, shares: float, price: float, via: str, extra: dict | None = None) -> None:
        """Book `shares` of YES bought (positive) or sold (negative) at `price`, with the taker fee unless settling."""
        fee = 0.0 if via == "settle" else b.fee_rate * price * (1 - price) * abs(shares)
        book_paper_fill(b, shares, price, fee)
        self._log("fills.jsonl", {"ts": ts, "slug": b.slug, "category": b.category, "side": "bid" if shares > 0 else "ask", "price": round(price, 4),
                                  "shares": round(abs(shares), 2), "mid": b.last_mid, "pos": round(b.pos, 2), "via": via, "fair": None,
                                  "fee": round(fee, 4), **(extra or {})})

    def equity(self) -> float:
        return self.cfg.start_cash + self.banked + sum(b.cash + b.pos * (b.last_mid if b.last_mid is not None else 0.5) for b in self.books.values())

    def open_cost(self) -> float:
        return sum(b.cost for b in self.books.values())

    # --- the feed
    def scan(self, now: float) -> None:
        """Collect the posts of notes not seen before, and hand a note on once its first post is `gather_s` old."""
        cfg = self.cfg
        for row in self.read_feed(self.api, cfg):
            if not row.get("txTimestamp") or row.get("marketId") is None or not row.get("content"):
                continue
            key, t0 = note_key(row), stamp(row["txTimestamp"])
            if key in self.seen:
                continue
            if key not in self.pending:
                if t0 + cfg.window[1] <= now:  # too old to bet on: the feed's history on a first poll
                    self.seen[key] = t0
                    continue
                self.pending[key] = {"key": key, "event": row["eventId"], "text": row["content"], "first": t0, "markets": {},
                                     "clear": bool(row.get("clearBook")), "sent": False}
            group = self.pending[key]
            if not group["sent"]:
                market = str(row["marketId"])
                group["markets"][market] = min(t0, group["markets"].get(market, t0))
                group["first"] = min(group["first"], t0)
        for key, group in self.pending.items():
            if key not in self.jobs and now >= group["first"] + cfg.gather_s:
                group["sent"] = True  # after a restart the job is gone and is sent again
                self.jobs[key] = self.submit(prepare, self.side_api, cfg, dict(group), **self.deps)
        self.seen = {k: t for k, t in self.seen.items() if t > now - 2 * cfg.hold_s}

    def collect(self, now: float) -> None:
        """Take the finished notes: log each one, and open a book for a YES or NO label."""
        for key in [k for k, job in self.jobs.items() if job.done()]:
            job, group = self.jobs.pop(key), self.pending.pop(key)
            self.seen[key] = group["first"]
            self.counts["notes"] += 1
            try:
                res = job.result()
            except Exception as e:  # a failed read of the market or its tape
                res = {"skip": f"{type(e).__name__}: {str(e)[:80]}"}
            label = res.get("label")
            if "skip" not in res and label not in ("YES", "NO"):
                res["skip"] = "the reader could not be asked" if label == "UNREAD" else "the note decides nothing"
                self.counts["unread"] += label == "UNREAD"
            if "skip" not in res and res["slug"] in self.books:
                res["skip"] = "market already held"
            self._log("notes.jsonl", {"ts": int(now), "key": key, "event": group["event"], "markets": len(group["markets"]), "clear": group["clear"],
                                      "text": group["text"][:300], **{k: res.get(k) for k in ("slug", "t0", "pre", "label", "read_s", "skip")}})
            if "skip" in res:
                continue
            self.counts["signals"] += 1
            self.books[res["slug"]] = Book(res["slug"], res["question"], res["condition_id"], res["yes_token"], res["no_token"],
                                           res["t0"] + self.cfg.hold_s, res["fee_rate"], key=key, t0=res["t0"], pre=res["pre"], label=label)

    # --- the bet
    def read(self, books: list[Book]) -> dict[str, dict]:
        """Asks and bids of each side: {slug: {0: {"asks": [(price, size)], "bids": [...]}, 1: {...}}}. Also marks YES at its midpoint."""
        raw = self.api.books([t for b in books for t in (b.yes_token, b.no_token)]) if books else {}
        out = {}
        for b in books:
            out[b.slug] = {side: raw.get(token) or {"asks": [], "bids": []} for side, token in ((0, b.yes_token), (1, b.no_token))}
            yes = out[b.slug][0]
            if yes["asks"] and yes["bids"]:
                b.last_mid = round((yes["asks"][0][0] + yes["bids"][0][0]) / 2, 4)
        return out

    def window(self, now: float) -> None:
        """Bet on the labelled side of each note whose window is open, at the first asks at or under the ceiling."""
        cfg = self.cfg
        live = [b for b in self.books.values() if b.active and not b.done and b.t0 + cfg.window[0] <= now < b.t0 + cfg.window[1]]
        ladders = self.read(live)
        for b in live:
            side = 0 if b.label == "YES" else 1
            asks = ladders[b.slug][side]["asks"]
            b.tries, b.last_ask = b.tries + 1, asks[0][0] if asks else None
            if not asks or asks[0][0] > cfg.max_price:
                continue
            top, left, taken = min(cfg.max_price, asks[0][0] + cfg.sweep), cfg.stake_usd, []
            for price, size in asks:
                shares = round(min(size, left / price), 2)
                if price > top + 1e-9 or shares <= 0:
                    break
                taken.append((price, shares))
                left -= shares * price
            cost = sum(s * p * (1 + b.fee_rate * (1 - p)) for p, s in taken)
            if sum(s for _, s in taken) < cfg.min_shares or self.halted or self.open_cost() + cost > cfg.max_open_usd:
                continue
            extra = {"bet": side, "label": b.label, "pre": b.pre, "wait_s": int(now) - b.t0, "tries": b.tries, "ask": asks[0][0],
                     "ask_shares": round(asks[0][1], 1)}
            for price, shares in taken:
                self._fill(b, int(now), shares if side == 0 else -shares, price if side == 0 else 1 - price, "take", extra)
            b.cost, b.done = cost, True
            self.counts["bets"] += 1

    def close_out(self, now: float) -> None:
        """Log labels that found no ask, mark open bets, settle them at the real outcome or sell them after `hold_s`,
        and forget a closed market after a day."""
        cfg = self.cfg
        for b in list(self.books.values()):
            if not b.active:
                if now >= b.marked + 86400:
                    self.banked += b.cash
                    del self.books[b.slug]
                continue
            if not b.done:
                if now < b.t0 + cfg.window[1]:
                    continue
                b.done = True
                self.counts["gone"] += 1
                self._log("misses.jsonl", {"ts": int(now), "slug": b.slug, "key": b.key, "t0": b.t0, "label": b.label, "pre": b.pre,
                                           "tries": b.tries, "last_ask": b.last_ask})
            if abs(b.pos) < FLAT:
                if abs(b.cash) < FLAT:  # never traded: nothing to keep
                    del self.books[b.slug]
                else:
                    b.active, b.cost, b.marked = False, 0.0, now
                continue
            if now >= b.settle_after:
                b.settle_after = now + cfg.settle_every_s
                outcome = self.resolution(self.api, b.slug)
                if outcome is not None:
                    b.last_mid = outcome
                    self._fill(b, int(now), -b.pos, outcome, "settle")
                    b.pos, b.cost, b.active, b.marked = 0.0, 0.0, False, now
                    continue
            if now >= b.end:  # held long enough: sell what the best bid of the held side takes, on each poll until flat
                side = 0 if b.pos > 0 else 1
                bids = self.read([b])[b.slug][side]["bids"]
                if bids:
                    price, size = bids[0]
                    shares = min(abs(b.pos), size)
                    self._fill(b, int(now), -shares if side == 0 else shares, price if side == 0 else 1 - price, "exit")
                    if abs(b.pos) < 0.005:
                        b.pos, b.cost, b.active, b.marked = 0.0, 0.0, False, now
            elif now >= b.marked + cfg.mark_every_s:
                b.marked = now
                self.read([b])

    # --- the service's poll
    def cycle(self) -> dict:
        now = self.clock()
        for task in (self.scan, self.collect, self.window, self.close_out):
            try:
                task(now)
            except Exception as e:  # a failed read must not leave a hole in the equity log
                print(f"notes {task.__name__} failed: {type(e).__name__}: {e}", flush=True)
        equity = self.equity()
        if equity <= self.cfg.start_cash - self.cfg.stop_loss:
            self.halted = True
        snap = {"ts": int(now), "equity": round(equity, 2), "pnl": round(equity - self.cfg.start_cash, 2), "deployed": round(self.open_cost(), 2),
                "markets": sum(b.active for b in self.books.values()), "resting": 0, "rewards": 0.0, "halted": self.halted,
                "priced": self.counts["signals"], **{k: self.counts[k] for k in ("notes", "bets", "gone", "unread")}}
        if self.version:
            snap["version"] = self.version
        self._log("equity.jsonl", snap)
        self._save()
        return snap

    def step(self) -> None:
        try:
            s = self.cycle()
            print(f"[{datetime.fromtimestamp(s['ts'], timezone.utc):%H:%M:%S}] notes equity ${s['equity']:.2f} pnl {s['pnl']:+.2f} "
                  f"open ${s['deployed']:.0f} markets {s['markets']} notes {s['notes']} labels {s['priced']} bets {s['bets']} "
                  f"unread {s['unread']}{' HALTED' if s['halted'] else ''}", flush=True)
        except Exception as e:  # a failed write must not stop the other strategies
            print(f"notes cycle failed: {type(e).__name__}: {e}", flush=True)


if __name__ == "__main__":  # a check of the reader's credentials; it reads no market and writes nothing
    sample = item_text("For the purposes of this market, the announcement made on Tuesday will count as a qualifying announcement.",
                       "Will the company announce the product by Friday?",
                       "This market will resolve to Yes if the company announces the product by Friday, 11:59 PM ET.", 0.40)
    print("reader says:", read_note(NoteConfig(), sample), "(YES is expected; UNREAD means the reader could not be reached)")
