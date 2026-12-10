"""One-second bars of a coin from Binance's public archive, as one dense series.

    python research/first_seconds/pull_seconds.py WORKDIR FIRST_DAY LAST_DAY [SYMBOL]     # days as 2026-08-08

Writes WORKDIR/seconds.npz (BTCUSDT, the default) or WORKDIR/seconds_<symbol>.npz: t0 (first second), close, volume, taker buy volume, one value a second.
Seconds without a trade carry the last close and no volume.
"""
import io
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

URL = "https://data.binance.vision/data/spot/daily/klines/{s}/1s/{s}-1s-{d}.zip"


def day(d, symbol="BTCUSDT"):
    for attempt in range(5):
        try:
            r = requests.get(URL.format(s=symbol, d=d), timeout=120)
            if r.status_code == 200:
                break
            if r.status_code == 404:
                return None
        except requests.RequestException:
            pass
    else:
        raise RuntimeError(f"{d}: could not be read")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        frame = pd.read_csv(z.open(z.namelist()[0]), header=None, usecols=[0, 4, 5, 9])
    t = frame[0].to_numpy()
    t = np.where(t > 1e14, t // 1_000_000, t // 1000).astype(np.int64)
    return t, frame[4].to_numpy(float), frame[5].to_numpy(np.float32), frame[9].to_numpy(np.float32)


def main():
    work = Path(sys.argv[1])
    first, last = date.fromisoformat(sys.argv[2]), date.fromisoformat(sys.argv[3])
    symbol = sys.argv[4] if len(sys.argv) > 4 else "BTCUSDT"
    days = [str(first + timedelta(n)) for n in range((last - first).days + 1)]
    with ThreadPoolExecutor(6) as pool:
        parts = [p for p in pool.map(lambda d: day(d, symbol), days) if p is not None]
    t = np.concatenate([p[0] for p in parts])
    t0, n = int(t[0]), int(t[-1] - t[0]) + 1
    close = np.full(n, np.nan)
    volume, buy = np.zeros(n, np.float32), np.zeros(n, np.float32)
    close[t - t0] = np.concatenate([p[1] for p in parts])
    volume[t - t0] = np.concatenate([p[2] for p in parts])
    buy[t - t0] = np.concatenate([p[3] for p in parts])
    missing = int(np.isnan(close).sum())
    close = pd.Series(close).ffill().to_numpy()
    out = "seconds.npz" if symbol == "BTCUSDT" else f"seconds_{symbol.lower()}.npz"
    np.savez(work / out, t0=t0, close=close, volume=volume, buy=buy)
    print(f"{len(parts)} of {len(days)} days, {n:,} seconds from {np.datetime64(t0, 's')}, {missing:,} without a trade")


if __name__ == "__main__":
    main()
