"""Trial 27 check: is the result an artefact of trade timestamps that run behind the real match?

    python research/mid_window/delay_check.py WORKDIR

The model is given Binance data that ends DELAY seconds before the checkpoint, while the bet is still bought at the
first taker buy 2 to 10 seconds after the checkpoint. If Polymarket's trade times are late by a few seconds, the
profit should vanish once the model's data is older than that.
"""
import json
import sys
from pathlib import Path

import lightgbm as lgb
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
import backtest as b  # noqa: E402


def main():
    work = Path(sys.argv[1])
    seconds = b.Seconds(work / "seconds.npz")
    known = np.load(work / "set_btc5.npz")
    cut = int(known["start"][0]) + b.FIT_DAYS * b.DAY
    fit = (known["start"] < cut) & seconds.usable(known["start"])
    markets = sorted(json.loads((work / "opens_btc5_mid.json").read_text()), key=lambda m: m["start"])
    markets = [m for m in markets if m["start"] >= cut and seconds.usable(np.array(m["start"]))]
    start = np.array([m["start"] for m in markets])
    won_up = np.array([m["up"] for m in markets], float)
    rate = np.array([m["fee"][0] or 0.0 for m in markets])
    day = start // b.DAY
    quotes = {check: [np.array(v) for v in zip(*(b.prices(m, check) for m in markets))] for check in b.CHECKS}
    print("Profit a share at a margin of 0.03 when the model's data ends DELAY seconds before the checkpoint (t by day in brackets):")
    print(f"{'delay':>6} " + " ".join(f"{f'{c}s in':>22}" for c in b.CHECKS) + f" {'all':>22}")
    for delay in (0, 1, 2, 3, 4, 6, 10, 15, 30):
        cells, pooled = [], []
        for check in b.CHECKS:
            model = lgb.LGBMClassifier(n_estimators=300, learning_rate=0.03, num_leaves=16, min_child_samples=200,
                                       subsample=0.7, subsample_freq=1, colsample_bytree=0.7, verbose=-1, random_state=1)
            model.fit(seconds.inputs(known["start"][fit], check - delay), known["up"][fit])
            chance = model.predict_proba(seconds.inputs(start, check - delay))[:, 1]
            before, price_up, price_down = quotes[check]
            k, profit, won, cost = b.bets(chance, won_up, price_up, price_down, rate, b.MARGIN)
            mean, t, _, _ = b.clustered(profit[k], day[k])
            cells.append(f"{mean:+.4f} ({t:+.1f}) n={k.sum():<5}")
            pooled.append((day[k], profit[k]))
        d, p = np.concatenate([x[0] for x in pooled]), np.concatenate([x[1] for x in pooled])
        mean, t, _, _ = b.clustered(p, d)
        print(f"{delay:>5}s " + " ".join(f"{c:>22}" for c in cells) + f" {f'{mean:+.4f} ({t:+.1f}) n={len(p)}':>22}")


if __name__ == "__main__":
    main()
