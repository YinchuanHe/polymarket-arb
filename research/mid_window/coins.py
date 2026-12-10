"""Trial 37: the mid-window rule on Ether, Solana and XRP, each coin and the three together. Plan in PLAN_COINS.txt.

    python research/mid_window/coins.py WORKDIR      # seconds_<coin>usdt.npz and opens_<coin>5_mid.json for eth, sol, xrp
"""
import sys
from pathlib import Path

import numpy as np

from backtest import clustered, run

work, kept = Path(sys.argv[1]), []
for coin in ("eth", "sol", "xrp"):
    print(f"=== {coin}")
    kept.append(run(work, f"seconds_{coin}usdt.npz", f"opens_{coin}5_mid.json", None)[1])
day, profit, day5, profit5 = (np.concatenate([k[j] for k in kept]) for j in range(4))
mean, t, first, second = clustered(profit, day)
print(f"\n=== the three coins together: {len(profit)} bets, profit a share {mean:+.4f} (t {t:+.1f} by day), halves {first:+.4f} {second:+.4f}; "
      f"every bet at the 0.05 rate {profit5.mean():+.4f} (t {clustered(profit5, day5)[1]:+.1f})")
