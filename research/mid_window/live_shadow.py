"""Live shadow run for trial 27. See PLAN_LIVE.txt. Sends no orders.

    python research/mid_window/live_shadow.py WORKDIR HOURS

Needs seconds.npz and set_btc5.npz in WORKDIR to fit the models, and the websockets package. Appends one line a checkpoint to
WORKDIR/live_shadow.jsonl: the chance of Up, when it was ready, and the order book of both sides around it.
"""
import asyncio
import json
import ssl
import sys
import threading
import time
from pathlib import Path

import lightgbm as lgb
import numpy as np
import requests
import websockets

sys.path.insert(0, str(Path(__file__).parent))
from backtest import CHECKS, WINDOW, Seconds  # noqa: E402

BINANCE = "https://data-api.binance.vision/api/v3/klines"
STREAM = "wss://data-stream.binance.vision/ws/btcusdt@kline_1s"
GAMMA = "https://gamma-api.polymarket.com/events"
BOOKS = "https://clob.polymarket.com/books"
HISTORY = 4400  # seconds of Binance the inputs look back over, with room


def fit(work):
    seconds = Seconds(work / "seconds.npz")
    known = np.load(work / "set_btc5.npz")
    keep = seconds.usable(known["start"])
    models = {}
    for check in CHECKS:
        model = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=16, min_child_samples=200,
                                   subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
        models[check] = model.fit(seconds.inputs(known["start"][keep], check), known["up"][keep])
    return models, int(keep.sum())


class Tape:
    """Binance seconds, kept current from the public klines."""

    def __init__(self, base, length):
        self.base, self.session = base, requests.Session()
        self.close, self.volume, self.buy = np.zeros(length), np.zeros(length, np.float32), np.zeros(length, np.float32)
        self.last = base - 1  # last second known to be final

    def pull(self, limit, end=None):
        params = {"symbol": "BTCUSDT", "interval": "1s", "limit": limit}
        if end is not None:
            params["endTime"] = end * 1000 + 999
        bars = self.session.get(BINANCE, params=params, timeout=5).json()
        newest = int(bars[-1][0]) // 1000
        for bar in bars:
            second = int(bar[0]) // 1000
            if self.base <= second < self.base + len(self.close) and (second < newest or end is not None):
                self.close[second - self.base], self.volume[second - self.base], self.buy[second - self.base] = float(bar[4]), float(bar[5]), float(bar[9])
                self.last = max(self.last, second)
        return newest

    async def listen(self):
        """Closed seconds from Binance's stream, about a tenth of a second after each closes."""
        while True:
            try:
                async with websockets.connect(STREAM, ssl=ssl.create_default_context(), open_timeout=10) as stream:
                    while True:
                        bar = json.loads(await asyncio.wait_for(stream.recv(), 10))["k"]
                        second = int(bar["t"]) // 1000
                        if bar["x"] and self.base <= second < self.base + len(self.close):
                            self.close[second - self.base], self.volume[second - self.base], self.buy[second - self.base] = float(bar["c"]), float(bar["v"]), float(bar["V"])
                            self.last = max(self.last, second)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException, KeyError, ValueError):
                await asyncio.sleep(1)

    def fill(self, first, last):
        end = last
        while end >= first:
            self.pull(1000, end)
            end -= 1000

    def seconds(self, last):
        """A Seconds over the HISTORY seconds ending with `last`. A second without a bar carries the last close."""
        lo, hi = last - HISTORY + 1 - self.base, last + 1 - self.base
        close = self.close[lo:hi].copy()
        for i in np.flatnonzero(close == 0):
            close[i] = close[i - 1] if i else close[close > 0][0]
        return Seconds(data={"t0": last - HISTORY + 1, "close": close, "volume": self.volume[lo:hi], "buy": self.buy[lo:hi]})


def best(levels, lowest):
    if not levels:
        return None, 0.0
    level = (min if lowest else max)(levels, key=lambda x: float(x["price"]))
    return float(level["price"]), float(level["size"])


def watch_books(tokens, moment, until, out):
    session = requests.Session()
    while time.time() < until:
        sent = time.time()
        try:
            books = {b["asset_id"]: b for b in session.post(BOOKS, json=[{"token_id": t} for t in tokens], timeout=3).json()}
            got = time.time()
            up, down = books[tokens[0]], books[tokens[1]]
            row = [round(sent - moment, 3), round(got - moment, 3), round(int(up["timestamp"]) / 1000 - moment, 3)]
            for book in (up, down):
                row += [*best(book["asks"], True), best(book["bids"], False)[0]]
            out.append(row)
        except (requests.RequestException, KeyError, ValueError, TypeError):
            pass
        time.sleep(max(0.0, 0.1 - (time.time() - sent)))


def checkpoint(tape, models, market, check, log):
    moment = market["start"] + check
    books = []
    watcher = threading.Thread(target=watch_books, args=(market["tokens"], moment, moment + 4.3, books))
    time.sleep(max(0.0, moment + 0.6 - time.time()))
    watcher.start()
    time.sleep(max(0.0, moment + 1.0 - time.time()))
    tries = 0
    while tape.last < moment and time.time() < moment + 3:  # the second that begins at the checkpoint must be final
        if time.time() < moment + 1.5:
            time.sleep(0.005)  # the stream delivers it
        else:
            tape.pull(130)  # the stream is down: ask
            tries += 1
    if tape.last < moment:
        watcher.join()
        return
    served = time.time() - moment
    x = tape.seconds(moment).inputs(np.array([market["start"]]), check)
    chance = float(models[check].predict_proba(x)[0, 1])
    ready = time.time() - moment
    watcher.join()
    log.write(json.dumps({"start": market["start"], "check": check, "rate": market["rate"], "chance": round(chance, 5), "served": round(served, 3),
                          "ready": round(ready, 3), "tries": tries, "lead": round(float(x[0, 0]), 7), "books": books}) + "\n")
    log.flush()


def find(session, start):
    event = session.get(GAMMA, params={"slug": f"btc-updown-5m-{start}"}, timeout=10).json()[0]
    m = event["markets"][0]
    fee = m.get("feeSchedule") or {}
    return {"start": start, "tokens": json.loads(m["clobTokenIds"]), "rate": float(fee.get("rate") or 0.0) if m.get("feesEnabled") else 0.0}


def main():
    work, hours = Path(sys.argv[1]), float(sys.argv[2])
    models, n = fit(work)
    now = int(time.time())
    stop = now + hours * 3600
    tape = Tape(now - HISTORY - 600, int(hours * 3600) + HISTORY + 2400)
    tape.fill(now - HISTORY - 500, now - 1)
    threading.Thread(target=lambda: asyncio.run(tape.listen()), daemon=True).start()
    print(f"models fitted on {n} markets; Binance seconds held from {tape.base}", flush=True)
    session = requests.Session()
    with open(work / "live_shadow.jsonl", "a") as log:
        while time.time() < stop:
            start = (int(time.time()) // WINDOW + 1) * WINDOW
            time.sleep(max(0.0, start - 20 - time.time()))
            try:
                market = find(session, start)
                tape.fill(tape.last - 5, int(time.time()) - 1)
            except (requests.RequestException, KeyError, ValueError, IndexError) as error:
                print(f"{start}: skipped, {type(error).__name__}", flush=True)
                time.sleep(max(0.0, start + 1 - time.time()))
                continue
            for check in CHECKS:
                try:
                    checkpoint(tape, models, market, check, log)
                except (requests.RequestException, KeyError, ValueError, IndexError) as error:
                    print(f"{start}+{check}: skipped, {type(error).__name__}", flush=True)
            time.sleep(max(0.0, start + WINDOW - 30 - time.time()))


if __name__ == "__main__":
    main()
