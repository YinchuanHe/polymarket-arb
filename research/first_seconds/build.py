"""Per-market inputs for trial 26: what is known one second after the start, and what each side cost.

    python research/first_seconds/build.py WORKDIR OPENS SECONDS OUT     # e.g. opens_btc5.json 300 set_btc5.npz
"""
import json
import sys
from pathlib import Path

import numpy as np

NAMES = ["lead60", "z", "r5", "r15", "r60", "r300", "r900", "s60", "s900", "s3600", "f15", "f60", "f300", "vol_ratio",
         "hour_sin", "hour_cos", "pm_before"]
FIRST, LAST = 2, 10  # seconds after the start in which the bet is bought


def sides(market):
    """Last Up price before the start, the first taker buy price of Up and of Down in the entry seconds, dollars there."""
    before = up = down = np.nan
    usd = 0.0
    for dt, long_up, up_price, dollars in market["trades"]:
        if dt < 0:
            before = up_price
        elif FIRST <= dt < LAST:
            usd += dollars
            if 0.01 < up_price < 0.99:
                if long_up and np.isnan(up):
                    up = up_price
                if not long_up and np.isnan(down):
                    down = 1 - up_price
    return before, up, down, usd


def main():
    work, window = Path(sys.argv[1]), int(sys.argv[3])
    data = np.load(work / "seconds.npz")
    t0, close = int(data["t0"]), data["close"]
    volume, buy = data["volume"].astype(float), data["buy"].astype(float)
    step = np.diff(np.log(close), prepend=np.log(close[0]))
    total = lambda a: np.concatenate([[0.0], np.cumsum(a)])  # noqa: E731
    c_close, c_sq, c_vol, c_buy = total(close), total(step ** 2), total(volume), total(buy)
    mean = lambda c, lo, hi: (c[hi] - c[lo]) / (hi - lo)  # noqa: E731  mean of seconds lo .. hi-1

    markets = sorted(json.loads((work / sys.argv[2]).read_text()), key=lambda m: m["start"])
    rows, meta, agree = [], [], np.zeros(3)
    for m in markets:
        i = m["start"] - t0  # the second that begins at the start; its close is known one second later
        if i < 3700 or i + window + 60 > len(close):
            continue
        px, e = close[i], i + window
        s900 = np.sqrt(mean(c_sq, i - 899, i + 1))
        lead = np.log(px / mean(c_close, i - 60, i))
        flow = lambda k: (2 * (c_buy[i + 1] - c_buy[i + 1 - k]) - (c_vol[i + 1] - c_vol[i + 1 - k])) / max(c_vol[i + 1] - c_vol[i + 1 - k], 1e-9)  # noqa: E731
        hour = 2 * np.pi * (m["start"] % 86400) / 86400
        before, up, down, usd = sides(m)
        rows.append([lead, lead / max(s900 * np.sqrt(window), 1e-9)]
                    + [np.log(px / close[i - k]) for k in (5, 15, 60, 300, 900)]
                    + [np.sqrt(mean(c_sq, i + 1 - k, i + 1)) for k in (60, 900, 3600)]
                    + [flow(k) for k in (15, 60, 300)]
                    + [mean(c_vol, i - 59, i + 1) / max(mean(c_vol, i - 3599, i + 1), 1e-9), np.sin(hour), np.cos(hour), before])
        meta.append([m["start"], m["up"], m["fee"][0] or 0.0, up, down, usd])
        agree += [(mean(c_close, e - 60, e) >= mean(c_close, i - 60, i)) == m["up"],  # averages of the minute before each end
                  (mean(c_close, e, e + 60) >= mean(c_close, i, i + 60)) == m["up"],   # averages of the minute after each end
                  (close[e - 1] >= close[i - 1]) == m["up"]]                           # the last price at each end
    meta = np.array(meta, float)
    np.savez(work / sys.argv[4], x=np.array(rows, float), start=meta[:, 0].astype(np.int64), up=meta[:, 1], rate=meta[:, 2],
             price_up=meta[:, 3], price_down=meta[:, 4], usd=meta[:, 5])
    n = len(rows)
    print(f"{n} of {len(markets)} markets; Binance seconds match Polymarket's outcome: averages of the minute before each end {agree[0] / n:.2%}, "
          f"of the minute after {agree[1] / n:.2%}, last price {agree[2] / n:.2%}")


if __name__ == "__main__":
    main()
