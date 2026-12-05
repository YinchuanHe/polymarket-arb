"""A small real-money test of the reward farm. It sends real orders only when asked twice.

    python -m pmarb.live preflight        # read-only: location check, account, balance
    python -m pmarb.live run              # dry run: logs the orders it would place, sends nothing
    python -m pmarb.live run --live       # real orders; also needs PMARB_LIVE=yes in the environment
    python -m pmarb.live cancel           # cancel the orders this program placed
    python -m pmarb.live report           # placed, filled, estimated rewards and rewards actually paid

Why it exists: the paper farm's reward income is an estimate from Polymarket's published formula.
Polymarket only pays rewards on real orders, so the estimate can only be checked with real ones.
This quotes the farm's minimum-size orders in a few rewarded markets with a small budget and logs,
side by side, the estimate, whether each order is scoring, and what was actually paid per day.

What keeps it small and stoppable:

- nothing is sent unless both `--live` and PMARB_LIVE=yes are given, and Polymarket's own location
  check says the machine may trade;
- every order is a post-only buy, so it can never take liquidity ("selling" YES is buying NO);
- budget, order size, markets and position are capped in LiveConfig, with hard ceilings in code;
- orders expire on their own after ten minutes, so a crashed process leaves nothing resting for long
  (this also bounds the one case the program cannot see: a request that failed after the exchange
  accepted it);
- a loss beyond the stop, a file named STOP in the output directory, Ctrl-C or SIGTERM all cancel
  the orders this program placed. It never cancels orders it did not place.

With STATUS_TOKEN set it also serves an HTTP view on $PORT for watching the run from elsewhere:
GET /status, /fills, /orders, /equity and /scoring are read-only, and POST /stop does the one
thing a remote party may do, which is to stop it (the same as the STOP file). Nothing else can be
changed over HTTP; limits and strategy change through git.

Credentials are read from the environment and never logged: POLYMARKET_PRIVATE_KEY, and
POLYMARKET_RELAYER_API_KEY with POLYMARKET_RELAYER_API_KEY_ADDRESS (POLYMARKET_API_KEY and
POLYMARKET_API_ADDRESS are accepted too). POLYMARKET_WALLET_ADDRESS is optional.
It needs `pip install -r requirements-live.txt`. Nothing here has been run against the live exchange.
"""

from __future__ import annotations

import argparse
import hmac
import json
import os
import signal
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from .api import Api, token_ids
from .paper import Config, Order, category, exposure, farm_quotes, reward_share, reward_terms, select_farm

HARD_BUDGET_USD = 300.0  # ceilings no configuration can exceed without editing this file
HARD_ORDER_USD = 50.0
DONE = {"matched", "canceled", "cancelled", "expired", "unmatched", "invalid"}  # order states that will never fill again
GEOBLOCK = "https://polymarket.com/api/geoblock"


@dataclass
class LiveConfig:
    budget_usd: float = 150.0  # most cash ever tied up in resting orders plus positions
    order_usd: float = 25.0  # skip a market whose minimum rewarded order costs more
    max_pos_usd: float = 30.0  # stop adding to one market's position beyond this
    max_markets: int = 4
    stop_loss_usd: float = 30.0  # cancel everything and halt once down this much
    max_share: float = 0.5  # skip markets where we would be most of the book: nobody else quotes them for a reason
    lifetime_s: int = 600  # orders expire by themselves this long after they are placed
    refresh_s: int = 150  # replace an order once it has less than this left
    poll_s: float = 20.0
    reselect_hours: float = 6.0
    fast_move: float = 0.02  # pull a market's quotes for cooldown_s after its midpoint moves this much between polls
    cooldown_s: int = 600
    scoring_every_s: int = 600  # how often to ask the exchange whether our orders are earning rewards
    exclude: tuple[str, ...] = ("weather",)  # the paper run that passed its gate left weather out
    min_hours_to_end: float = 72.0  # and stayed three days away from resolution

    def __post_init__(self) -> None:
        if self.budget_usd > HARD_BUDGET_USD or self.order_usd > HARD_ORDER_USD:
            raise ValueError(f"budget is capped at ${HARD_BUDGET_USD:.0f} and an order at ${HARD_ORDER_USD:.0f}")
        if self.max_pos_usd > self.budget_usd or self.stop_loss_usd > self.budget_usd:
            raise ValueError("position limit and stop-loss cannot exceed the budget")

    def farm(self) -> Config:
        """The paper farm's settings at this size, so both pick and quote by the same rules."""
        return Config(strategy="farm", start_cash=self.budget_usd, max_markets=self.max_markets, max_pos_usd=self.max_pos_usd,
                      farm_order_usd=self.order_usd, mid_band=(0.10, 0.90), exclude=self.exclude, stop_loss=self.stop_loss_usd,
                      min_hours_to_end=self.min_hours_to_end)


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


@dataclass
class LiveBook:
    cid: str
    slug: str
    yes: str
    no: str
    tick: float
    min_size: float
    reward_rate: float
    reward_spread: float
    reward_min_size: float
    yes_shares: float = 0.0
    no_shares: float = 0.0
    cost: float = 0.0  # cash paid for the shares held
    reward_est: float = 0.0
    last_mid: float | None = None
    cooldown_until: int = 0
    active: bool = True

    def value(self, mid: float) -> float:
        return self.yes_shares * mid + self.no_shares * (1 - mid)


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


class Live:
    def __init__(self, api: Api, broker, cfg: LiveConfig, out: Path):
        self.api, self.broker, self.cfg, self.out = api, broker, cfg, out
        self.farm = cfg.farm()
        self.books: dict[str, LiveBook] = {}
        self.orders: dict[str, LiveOrder] = {}
        self.started = int(time.time())
        self.halted = ""
        self.last_select = self.last_cycle = self.last_scoring = 0.0
        out.mkdir(parents=True, exist_ok=True)
        path = out / "state.json"
        if path.exists():
            state = json.loads(path.read_text())
            self.started, self.halted = state["started"], state["halted"]
            self.books = {b["cid"]: LiveBook(**b) for b in state["books"]}
            self.orders = {o["id"]: LiveOrder(**o) for o in state["orders"]}

    # --- bookkeeping
    def _save(self) -> None:
        state = {"started": self.started, "halted": self.halted, "live": self.broker.live,
                 "books": [asdict(b) for b in self.books.values()], "orders": [asdict(o) for o in self.orders.values()]}
        tmp = self.out / "state.json.tmp"
        tmp.write_text(json.dumps(state))
        tmp.replace(self.out / "state.json")

    def _log(self, name: str, row: dict) -> None:
        with (self.out / name).open("a") as f:
            f.write(json.dumps({"ts": int(time.time()), "live": self.broker.live, **row}, ensure_ascii=False) + "\n")

    def committed(self) -> float:
        """Cash tied up: what resting orders could still spend plus what the held shares cost."""
        return sum((o.size - o.matched) * o.price for o in self.orders.values()) + sum(b.cost for b in self.books.values())

    # --- orders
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

    def stop(self, why: str) -> None:
        """Cancel everything this program placed and place nothing more until the state file is removed."""
        self.halted = why
        self.cancel(list(self.orders), why)
        self._log("orders.jsonl", {"event": "halt", "why": why, "left_resting": len(self.orders)})
        self._save()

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

    def reselect(self) -> None:
        now = datetime.now(timezone.utc)
        markets = [m for m in self.api.top_markets(2100) if reward_terms(m)["reward_rate"] > 0 and token_ids(m)]
        books = self.api.books([token_ids(m)[0] for m in markets])
        calm = []
        for m in markets:  # leave out markets where our quote would be most of the scoring book
            ob, terms = books.get(token_ids(m)[0]), reward_terms(m)
            if not ob:
                continue
            want = farm_quotes(ob["bids"], ob["asks"], 0.0, self.farm, float(m.get("orderPriceMinTickSize") or 0.01),
                               terms["reward_spread"], terms["reward_min_size"], float(m.get("orderMinSize") or 5))
            mine = {s: Order(s, p, n, q, 0) for s, (p, n, q) in want.items()}
            if len(mine) == 2 and reward_share(mine, ob["bids"], ob["asks"], terms["reward_spread"], terms["reward_min_size"]) <= self.cfg.max_share:
                calm.append(m)
        picked = select_farm(calm, books, self.farm, now)
        chosen = {m["conditionId"] for m in picked}
        for cid, b in self.books.items():
            if cid not in chosen and b.active:
                b.active = False
                self.cancel([i for i, o in self.orders.items() if o.cid == cid], "dropped from selection")
        for m in picked:
            cid, (yes, no) = m["conditionId"], token_ids(m)
            terms = {"tick": float(m.get("orderPriceMinTickSize") or 0.01), "min_size": float(m.get("orderMinSize") or 5), **reward_terms(m)}
            if cid in self.books:
                self.books[cid].active = True
                for k, v in terms.items():
                    setattr(self.books[cid], k, v)
            else:
                self.books[cid] = LiveBook(cid=cid, slug=m.get("slug", ""), yes=yes, no=no, **terms)
        self.last_select = time.time()
        self._log("orders.jsonl", {"event": "select", "markets": [m.get("slug") for m in picked], "categories": [category(m) for m in picked]})

    def quote(self, b: LiveBook, ob: dict, now: int) -> None:
        """Bring one market's resting orders in line with the farm quote, within the budget."""
        want = farm_quotes(ob["bids"], ob["asks"], b.yes_shares - b.no_shares, self.farm, b.tick, b.reward_spread, b.reward_min_size, b.min_size)
        # Our own "ask" is a bid for NO at one minus the price: no inventory needed and it scores the same.
        targets = {}
        if "bid" in want:
            targets["yes"] = (b.yes, want["bid"][0], want["bid"][1])
        if "ask" in want:
            targets["no"] = (b.no, round(1 - want["ask"][0], 6), want["ask"][1])
        mine = {o.outcome: o for o in self.orders.values() if o.cid == b.cid}
        for outcome in ("yes", "no"):
            have, target = mine.get(outcome), targets.get(outcome)
            if have and target and abs(have.price - target[1]) <= 0.25 * b.reward_spread + 1e-9 and have.expires - now > self.cfg.refresh_s:
                continue  # still where we want it and not about to expire
            if have:
                self.cancel([have.id], "requote" if target else "no quote wanted")
                if have.id in self.orders:
                    continue  # could not cancel: do not stack a second order on the same side
            if not target:
                continue
            token, price, size = target
            if size * price > self.cfg.order_usd or self.committed() + size * price > self.cfg.budget_usd:
                continue
            expires = now + 60 + self.cfg.lifetime_s  # the exchange treats an order as expired a minute early
            order_id, note = self.broker.place(token, tick_str(price, b.tick), f"{size:g}", expires)
            self._log("orders.jsonl", {"event": "place" if order_id else "rejected", "slug": b.slug, "outcome": outcome, "price": price,
                                       "size": size, "id": order_id, "note": note})
            if order_id:
                self.orders[order_id] = LiveOrder(order_id, b.cid, outcome, token, price, size, 0.0, now, expires - 60)

    # --- one polling cycle
    def cycle(self) -> dict:
        now = int(time.time())
        if (self.out / "STOP").exists() and not self.halted:
            self.stop("STOP file")
        if not self.halted and time.time() - self.last_select > self.cfg.reselect_hours * 3600:
            self.reselect()
        self.sync()
        elapsed = min(time.time() - self.last_cycle, 2 * self.cfg.poll_s) if self.last_cycle else 0.0
        self.last_cycle = time.time()
        held = [b for b in self.books.values() if b.active or b.yes_shares or b.no_shares]
        books = self.api.books([b.yes for b in held]) if held else {}
        value = 0.0
        for b in held:
            ob = books.get(b.yes)
            if not ob or not ob["bids"] or not ob["asks"]:
                self.cancel([i for i, o in self.orders.items() if o.cid == b.cid], "no book")
                value += b.value(b.last_mid if b.last_mid is not None else 0.5)
                continue
            mid = (ob["bids"][0][0] + ob["asks"][0][0]) / 2
            if b.last_mid is not None and abs(mid - b.last_mid) >= self.cfg.fast_move:
                b.cooldown_until = now + self.cfg.cooldown_s
            b.last_mid = mid
            value += b.value(mid)
            if self.halted or not b.active or now < b.cooldown_until:
                self.cancel([i for i, o in self.orders.items() if o.cid == b.cid], "cooldown" if not self.halted and b.active else "inactive")
                continue
            self.quote(b, ob, now)
            resting = {}  # our orders in YES terms, to score them the way the paper farm does
            for o in self.orders.values():
                if o.cid == b.cid:
                    side, price = ("bid", o.price) if o.outcome == "yes" else ("ask", 1 - o.price)
                    resting[side] = Order(side, price, o.size - o.matched, 0.0, o.placed)
            b.reward_est += b.reward_rate * reward_share(resting, ob["bids"], ob["asks"], b.reward_spread, b.reward_min_size) * elapsed / 86400
        pnl = value - sum(b.cost for b in self.books.values())
        if pnl <= -self.cfg.stop_loss_usd and not self.halted:
            self.stop(f"stop-loss at {pnl:+.2f}")
        if self.orders and time.time() - self.last_scoring > self.cfg.scoring_every_s:
            self.last_scoring = time.time()
            try:
                flags = self.broker.scoring(list(self.orders))
                self._log("scoring.jsonl", {"orders": len(self.orders), "scoring": sum(bool(v) for v in flags.values()),
                                            "by_market": {self.books[o.cid].slug + ":" + o.outcome: bool(flags.get(i)) for i, o in self.orders.items()}})
            except Exception as e:
                self._log("scoring.jsonl", {"error": f"{type(e).__name__}: {e}"})
        snap = {"pnl": round(pnl, 2), "committed": round(self.committed(), 2), "markets": sum(b.active for b in self.books.values()),
                "resting": len(self.orders), "reward_est": round(sum(b.reward_est for b in self.books.values()), 4), "halted": self.halted}
        self._log("equity.jsonl", snap)
        self._save()
        return snap

    def run(self, cycles: int | None) -> None:
        def on_term(*_):
            raise SystemExit("terminated")

        signal.signal(signal.SIGTERM, on_term)
        n = 0
        try:
            while cycles is None or n < cycles:
                t0 = time.time()
                try:
                    s = self.cycle()
                    print(f"[{datetime.now(timezone.utc):%H:%M:%S}] {'LIVE' if self.broker.live else 'dry '} pnl {s['pnl']:+.2f} committed ${s['committed']:.0f} "
                          f"markets {s['markets']} resting {s['resting']} rewards est ${s['reward_est']:.2f}{' HALTED: ' + s['halted'] if s['halted'] else ''}", flush=True)
                except Exception as e:  # an API hiccup must not leave the loop; orders expire on their own meanwhile
                    print(f"cycle failed: {type(e).__name__}: {e}", flush=True)
                n += 1
                if cycles is None or n < cycles:
                    time.sleep(max(0.0, self.cfg.poll_s - (time.time() - t0)))
        finally:  # leaving for any reason: take our orders off the book
            self.cancel(list(self.orders), "shutdown")
            self._save()
            if self.orders:
                print(f"WARNING: {len(self.orders)} orders could not be cancelled; they expire within {self.cfg.lifetime_s // 60} minutes", flush=True)


def report(out: Path, broker) -> str:
    def rows(name):
        path = out / name
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    equity, fills, orders, scoring = rows("equity.jsonl"), rows("fills.jsonl"), rows("orders.jsonl"), rows("scoring.jsonl")
    if not equity:
        return "no live-test data yet"
    last, hours = equity[-1], (equity[-1]["ts"] - equity[0]["ts"]) / 3600
    asked = [s for s in scoring if "orders" in s]
    lines = [
        f"{'LIVE' if last['live'] else 'Dry'} run: {hours:.1f} h, {last['markets']} markets, {sum(o['event'] == 'place' for o in orders)} orders placed, "
        f"{sum(o['event'] == 'rejected' for o in orders)} rejected",
        f"Fills: {len(fills)}  spent ${sum(f['shares'] * f['price'] for f in fills):,.2f}  P&L {last['pnl']:+.2f}{'  HALTED: ' + last['halted'] if last['halted'] else ''}",
        f"Estimated rewards: ${last['reward_est']:.2f}",
        f"Orders scoring when asked: {sum(s['scoring'] for s in asked)} of {sum(s['orders'] for s in asked)}" if asked else "Orders scoring: not asked yet",
    ]
    days = sorted({datetime.fromtimestamp(e["ts"], timezone.utc).strftime("%Y-%m-%d") for e in equity})
    for day in days:
        try:
            paid = broker.earnings(day)
        except Exception as e:
            paid = f"unavailable ({type(e).__name__})"
        est = [e["reward_est"] for e in equity if datetime.fromtimestamp(e["ts"], timezone.utc).strftime("%Y-%m-%d") == day]
        lines.append(f"  {day}: estimated ${est[-1] - est[0]:.2f}, paid {'n/a (dry run or no account)' if paid is None else paid if isinstance(paid, str) else f'${paid:.2f}'}")
    return "\n".join(lines)


def serve(out: Path, token: str, port: int, host: str = "0.0.0.0") -> ThreadingHTTPServer:
    """Serve the run's records read-only, plus POST /stop, which can only cancel and halt."""
    if not token:
        raise ValueError("refusing to serve status without a token")

    def rows(name: str, since: int) -> list[dict]:
        path = out / name
        found = [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []
        return [r for r in found if r.get("ts", 0) > since][-500:]

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body) -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "text/plain" if isinstance(body, str) else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            return hmac.compare_digest(self.headers.get("Authorization", "").encode(), f"Bearer {token}".encode())

        def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
            url = urlparse(self.path)
            if url.path == "/health":
                return self._send(200, "ok")
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            try:
                since = int(parse_qs(url.query).get("since", ["0"])[0])
            except ValueError:
                return self._send(400, {"error": "since must be an integer"})
            if url.path == "/status":
                state = out / "state.json"
                latest = rows("equity.jsonl", 0)
                return self._send(200, {"version": os.environ.get("RAILWAY_GIT_COMMIT_SHA", "unknown")[:12],
                                        "state": json.loads(state.read_text()) if state.exists() else None,
                                        "latest": latest[-1] if latest else None, "stop_requested": (out / "STOP").exists()})
            if url.path in ("/fills", "/orders", "/equity", "/scoring"):
                return self._send(200, rows(f"{url.path[1:]}.jsonl", since))
            self._send(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            if not self._authorized():
                return self._send(401, {"error": "unauthorized"})
            if urlparse(self.path).path != "/stop":
                return self._send(404, {"error": "not found"})
            out.mkdir(parents=True, exist_ok=True)
            (out / "STOP").write_text(f"requested over HTTP at {int(time.time())}\n")
            self._send(200, {"stopping": True})

        def log_message(self, *args) -> None:
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    p = argparse.ArgumentParser(description="Small real-money test of the reward farm (dry run unless told twice)")
    p.add_argument("command", choices=["preflight", "run", "cancel", "report"])
    p.add_argument("--live", action="store_true", help="send real orders; also needs PMARB_LIVE=yes")
    p.add_argument("--out", default="data/live")
    p.add_argument("--cycles", type=int, help="stop after this many polls")
    p.add_argument("--budget", type=float, default=LiveConfig.budget_usd, help=f"most cash to tie up, at most {HARD_BUDGET_USD:.0f}")
    p.add_argument("--markets", type=int, default=LiveConfig.max_markets)
    p.add_argument("--exclude", default=",".join(LiveConfig.exclude), help="comma-separated categories to leave out, e.g. weather,tech")
    args = p.parse_args()
    cfg = LiveConfig(budget_usd=args.budget, max_markets=args.markets, exclude=tuple(x for x in args.exclude.split(",") if x))
    out = Path(args.out)
    if args.command == "preflight":
        ok, why = location_allowed()
        print(f"location: {why}")
        names = ("POLYMARKET_PRIVATE_KEY", "POLYMARKET_RELAYER_API_KEY", "POLYMARKET_API_KEY", "POLYMARKET_RELAYER_API_KEY_ADDRESS",
                 "POLYMARKET_API_ADDRESS", "POLYMARKET_WALLET_ADDRESS", "PMARB_LIVE")
        print("environment: " + ", ".join(f"{n} {'set' if os.environ.get(n) else 'missing'}" for n in names))
        if ok and os.environ.get("POLYMARKET_PRIVATE_KEY"):
            broker = SdkBroker()
            print(f"account: {broker.describe()}; collateral balance ${broker.balance():,.2f}")
            broker.close()
        return
    live = args.live or args.command != "run" and os.environ.get("PMARB_LIVE") == "yes" and os.environ.get("POLYMARKET_PRIVATE_KEY")
    broker = make_broker(bool(live))
    out = out / ("live" if broker.live else "dry")  # a dry run's records never mix with real ones
    try:
        if args.command == "report":
            print(report(out, broker))
        elif args.command == "cancel":
            trader = Live(Api(), broker, cfg, out)
            trader.cancel(list(trader.orders), "manual cancel")
            trader._save()
            print(f"{len(trader.orders)} orders still tracked")
        else:
            print(f"{'LIVE: real orders will be sent' if broker.live else 'dry run: nothing will be sent'}; {broker.describe()}; output in {out}", flush=True)
            if os.environ.get("STATUS_TOKEN"):
                serve(out, os.environ["STATUS_TOKEN"], int(os.environ.get("PORT", "8080")))
            Live(Api(), broker, cfg, out).run(args.cycles)
    finally:
        broker.close()


if __name__ == "__main__":
    main()
