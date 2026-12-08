"""Trial 31: what each side cost in the entry seconds, from pulled trades. See PLAN_CONFIRM.txt.

    python research/kronos/build_set.py WORKDIR OPENS OUT     # e.g. opens_btc15e.json set_btc15e.npz

The same prices as first_seconds/build.py (first taker buy of each side 2 to 10 seconds after the start), without
the per-second inputs, and with the fee's exponent kept.
"""
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "first_seconds"))
from build import sides  # noqa: E402


def main():
    work = Path(sys.argv[1])
    markets = sorted(json.loads((work / sys.argv[2]).read_text()), key=lambda m: m["start"])
    rows = np.array([[m["start"], m["up"], m["fee"][0] or 0.0, m["fee"][1] or 1.0, *sides(m)[1:]] for m in markets], float)
    np.savez(work / sys.argv[3], start=rows[:, 0].astype(np.int64), up=rows[:, 1], rate=rows[:, 2], exponent=rows[:, 3],
             price_up=rows[:, 4], price_down=rows[:, 5], usd=rows[:, 6])
    fees, counts = np.unique(rows[:, 2:4], axis=0, return_counts=True)
    print(f"{len(rows)} markets; a taker buy in the entry seconds: Up {np.isfinite(rows[:, 4]).mean():.1%}, Down {np.isfinite(rows[:, 5]).mean():.1%}; "
          f"fee (rate, exponent) and markets: {[(float(a), float(b), int(c)) for (a, b), c in zip(fees, counts)]}")


if __name__ == "__main__":
    main()
