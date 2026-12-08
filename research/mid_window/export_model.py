"""Write trial 27's models as plain numbers for the paper runner (pmarb/midwindow.py), which has no LightGBM.

    python research/mid_window/export_model.py WORKDIR [OUT]      # OUT defaults to pmarb/midwindow_model.json

Fits the four checkpoint models as live_shadow.py does (every usable market in set_btc5.npz, trial 27's
settings), writes each tree as arrays, and checks the paper runner's own arithmetic against LightGBM and
against backtest.py's inputs on 2,000 markets. Needs seconds.npz and set_btc5.npz in WORKDIR.
"""
import json
import sys
import time
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))
from backtest import CHECKS, NAMES, Seconds  # noqa: E402
from live_shadow import fit  # noqa: E402
from pmarb.midwindow import HISTORY, Model, inputs  # noqa: E402


def flatten(tree):
    """A LightGBM tree as four arrays: feature (-1 at a leaf), threshold (the value at a leaf), left and right child."""
    feature, threshold, left, right = [], [], [], []

    def add(node):
        at = len(feature)
        feature.append(-1), threshold.append(0.0), left.append(0), right.append(0)
        if "leaf_value" in node:
            threshold[at] = node["leaf_value"]
        else:
            assert node["decision_type"] == "<=", node["decision_type"]
            feature[at], threshold[at] = node["split_feature"], node["threshold"]
            left[at], right[at] = add(node["left_child"]), add(node["right_child"])
        return at

    add(tree)
    return [feature, threshold, left, right]


def main():
    work = Path(sys.argv[1])
    out = Path(sys.argv[2]) if len(sys.argv) > 2 else HERE.parents[1] / "pmarb" / "midwindow_model.json"
    models, n = fit(work)
    known = np.load(work / "set_btc5.npz")
    seconds = Seconds(work / "seconds.npz")
    start = known["start"][seconds.usable(known["start"])]
    data = {"what": "trial 27's models, fitted by research/mid_window/export_model.py", "markets": n,
            "from": int(start[0]), "to": int(start[-1]), "written": time.strftime("%Y-%m-%d", time.gmtime()),
            "names": NAMES, "checks": {str(check): [flatten(t["tree_structure"]) for t in models[check].booster_.dump_model()["tree_info"]]
                                       for check in CHECKS}}
    out.write_text(json.dumps(data, separators=(",", ":")) + "\n")
    model = Model(out)

    raw = np.load(work / "seconds.npz")
    volume, buy = raw["volume"].astype(float), raw["buy"].astype(float)
    sample = start[np.linspace(0, len(start) - 1, 2000).astype(int)]
    worst_x = worst_p = 0.0
    for check in CHECKS:
        theirs_x = seconds.inputs(sample, check)
        theirs_p = models[check].predict_proba(theirs_x)[:, 1]
        for row, market in enumerate(sample):
            lo = int(market) + check - HISTORY + 1 - seconds.t0
            mine = inputs(seconds.close[lo:lo + HISTORY].tolist(), volume[lo:lo + HISTORY].tolist(), buy[lo:lo + HISTORY].tolist(), int(market), check)
            worst_x = max(worst_x, float(np.max(np.abs(np.array(mine) - theirs_x[row]) / (np.abs(theirs_x[row]) + 1e-6))))
            worst_p = max(worst_p, abs(model.chance(check, mine) - theirs_p[row]))
    print(f"{out}: {out.stat().st_size / 1e6:.2f} MB, {n} markets; on {len(sample)} markets a checkpoint the largest difference from "
          f"backtest.py's inputs is {worst_x:.1e} (relative) and from LightGBM's chance {worst_p:.1e}")
    assert worst_p < 1e-6, "the paper runner's chance differs from LightGBM's"


if __name__ == "__main__":
    main()
