"""15-minute spot bars for BTC, ETH, SOL and BNB against USDT from Binance's public archive.

    python research/gp15/pull_bars.py WORKDIR [FIRST_MONTH LAST_MONTH]     # months as 2022-01
    python research/gp15/pull_bars.py WORKDIR FIRST_MONTH now INTERVAL SYMBOL...   # e.g. 2024-06 now 5m BTCUSDT

Writes WORKDIR/bars_<SYMBOL>.npy: rows of open time (s), open, high, low, close, volume, taker buy volume.
Months the archive does not hold yet are filled from the public market-data API, up to the last closed bar.
"""
import io
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import requests

SYMBOLS = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")
URL = "https://data.binance.vision/data/spot/monthly/klines/{s}/{i}/{s}-{i}-{m}.zip"
RECENT = "https://data-api.binance.vision/api/v3/klines"


def months(first, last):
    y, m = map(int, first.split("-"))
    while f"{y}-{m:02d}" <= min(last, time.strftime("%Y-%m")):
        yield f"{y}-{m:02d}"
        y, m = (y, m + 1) if m < 12 else (y + 1, 1)


def month(symbol, m, interval="15m"):
    for attempt in range(4):
        r = requests.get(URL.format(s=symbol, m=m, i=interval), timeout=60)
        if r.status_code == 200:
            break
        if r.status_code == 404:
            return np.empty((0, 7))
    else:
        raise RuntimeError(f"{symbol} {m}: HTTP {r.status_code}")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        text = z.read(z.namelist()[0]).decode()
    rows = [line.split(",") for line in text.splitlines() if line and line[0].isdigit()]
    a = np.array([[r[0], r[1], r[2], r[3], r[4], r[5], r[9]] for r in rows], dtype=float)
    a[:, 0] = np.where(a[:, 0] > 1e14, a[:, 0] / 1e6, a[:, 0] / 1e3)  # microseconds from 2025, milliseconds before
    return a


def recent(symbol, after, interval="15m"):
    """Closed bars that open after the given time, from the market-data API."""
    seconds = int(interval[:-1]) * 60
    rows, start = [], int(after + seconds) * 1000
    while True:
        page = requests.get(RECENT, params={"symbol": symbol, "interval": interval, "startTime": start, "limit": 1000}, timeout=30).json()
        rows += [[k[0] / 1000, k[1], k[2], k[3], k[4], k[5], k[9]] for k in page if k[6] / 1000 < time.time()]
        if len(page) < 1000:
            return np.array(rows, dtype=float).reshape(-1, 7)
        start = page[-1][0] + seconds * 1000


def main():
    work = Path(sys.argv[1])
    work.mkdir(parents=True, exist_ok=True)
    first, last = (sys.argv[2], sys.argv[3]) if len(sys.argv) > 3 else ("2022-01", "now")
    interval, symbols = (sys.argv[4], sys.argv[5:]) if len(sys.argv) > 5 else ("15m", SYMBOLS)
    seconds = int(interval[:-1]) * 60
    for symbol in symbols:
        with ThreadPoolExecutor(8) as pool:
            parts = list(pool.map(lambda m: month(symbol, m, interval), months(first, "9999" if last == "now" else last)))
        bars = np.concatenate(parts)
        bars = bars[np.argsort(bars[:, 0])]
        if last == "now":
            bars = np.concatenate([bars, recent(symbol, bars[-1, 0], interval)])
        gaps = int((np.diff(bars[:, 0]) != seconds).sum())
        np.save(work / (f"bars_{symbol}.npy" if interval == "15m" else f"bars_{symbol}_{interval}.npy"), bars)
        print(symbol, interval, len(bars), "bars", "gaps", gaps, flush=True)


if __name__ == "__main__":
    main()
