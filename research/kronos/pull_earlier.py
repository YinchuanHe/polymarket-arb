"""Trial 31: the 15-minute Bitcoin markets of the 240 days before trial 30's first market. See PLAN_CONFIRM.txt.

    python research/kronos/pull_earlier.py WORKDIR

Writes WORKDIR/opens_btc15e.json in the form of gp15/pull_opens.py, with trades from a minute before the start
to 12 seconds after it. Saves every 2,000 markets and picks up where it stopped.
"""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "gp15"))
from pull_opens import market  # noqa: E402

DAYS, WINDOW = 240, 900


def main():
    work = Path(sys.argv[1])
    first = int(np.load(work / "set_btc15.npz")["start"][0])
    out = work / "opens_btc15e.json"
    found = json.loads(out.read_text()) if out.exists() else []
    asked = work / "opens_btc15e.asked"
    done = int(asked.read_text()) if asked.exists() else first - DAYS * 86400
    starts = list(range(done, first, WINDOW))
    with ThreadPoolExecutor(12) as pool:
        for lo in range(0, len(starts), 2000):
            part = starts[lo:lo + 2000]
            found += [m for m in pool.map(lambda start: market(start, ((-60, 12),), "btc-updown-15m"), part) if m]
            out.write_text(json.dumps(found))
            asked.write_text(str(part[-1] + WINDOW))
            print(f"{lo + len(part)} of {len(starts)} windows asked, {len(found)} read in all", flush=True)


if __name__ == "__main__":
    main()
