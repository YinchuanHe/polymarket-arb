"""The 31 inputs of the video's feature table, rebuilt from 15-minute bars (or bars of another length, step seconds).

The video names the groups and their index ranges, not the formulas, so each group is filled with the
standard indicators of its kind. Every feature at row i uses bars up to and including i (the bar that
has just closed); the label of row i is the direction of bar i + 1.
"""
import numpy as np
import pandas as pd

NAMES = (["pos4", "pos8", "pos16", "pos32", "pos96"] + ["z16", "z32", "z96", "z192"]
         + ["ema8", "ema21", "ema55", "ema8_21"] + ["atr4", "atr14", "atr56", "atr4_14", "atr14_56", "tr_atr", "trmax16"]
         + ["rsi14", "stoch_k", "stoch_d"] + ["macd"] + ["hour_sin", "hour_cos", "min_sin", "min_cos"]
         + ["mom1", "mom4", "mom1_vol"])


def build(bars: np.ndarray, step: int = 900) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(time of the bar being predicted, features, 1 if that bar closed at or above its open) for rows with full history."""
    t, o, h, l, c, v = (pd.Series(bars[:, i]) for i in range(6))
    out = {}
    for n in (4, 8, 16, 32, 96):
        lo, hi = l.rolling(n).min(), h.rolling(n).max()
        out[f"pos{n}"] = (c - lo) / (hi - lo).replace(0, np.nan) - 0.5
    for n in (16, 32, 96, 192):
        med = c.rolling(n).median()
        mad = (c - med).abs().rolling(n).median()
        out[f"z{n}"] = ((c - med) / (1.4826 * mad).replace(0, np.nan)).clip(-10, 10)
    ema = {n: c.ewm(span=n, adjust=False).mean() for n in (8, 12, 21, 26, 55)}
    prev = c.shift(1)
    tr = pd.concat([h - l, (h - prev).abs(), (l - prev).abs()], axis=1).max(axis=1)
    atr = {n: tr.ewm(alpha=1 / n, adjust=False).mean() for n in (4, 14, 56)}
    for n in (8, 21, 55):
        out[f"ema{n}"] = (c - ema[n]) / atr[14]
    out["ema8_21"] = (ema[8] - ema[21]) / atr[14]
    for n in (4, 14, 56):
        out[f"atr{n}"] = atr[n] / c * 100
    out["atr4_14"] = atr[4] / atr[14] - 1
    out["atr14_56"] = atr[14] / atr[56] - 1
    out["tr_atr"] = tr / atr[14] - 1
    out["trmax16"] = tr.rolling(16).max() / atr[56] - 1
    change = c.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    out["rsi14"] = gain / (gain + loss).replace(0, np.nan) - 0.5
    k = (c - l.rolling(14).min()) / (h.rolling(14).max() - l.rolling(14).min()).replace(0, np.nan)
    out["stoch_k"] = k.rolling(3).mean() - 0.5
    out["stoch_d"] = k.rolling(3).mean().rolling(3).mean() - 0.5
    macd = ema[12] - ema[26]
    out["macd"] = (macd - macd.ewm(span=9, adjust=False).mean()) / atr[14]
    nxt = t + step  # the clock features describe the bar being predicted
    out["hour_sin"], out["hour_cos"] = np.sin(2 * np.pi * (nxt % 86400) / 86400), np.cos(2 * np.pi * (nxt % 86400) / 86400)
    out["min_sin"], out["min_cos"] = np.sin(2 * np.pi * (nxt % 3600) / 3600), np.cos(2 * np.pi * (nxt % 3600) / 3600)
    out["mom1"] = (c - o) / atr[14]
    out["mom4"] = (c - c.shift(4)) / atr[14]
    out["mom1_vol"] = np.sign(c - o) * (v / v.rolling(96).mean().replace(0, np.nan)).clip(0, 10)
    x = pd.DataFrame(out)[list(NAMES)].to_numpy(float)
    up = (c.shift(-1) >= o.shift(-1)).to_numpy(float)
    ok = np.isfinite(x).all(axis=1) & np.isfinite(c.shift(-1).to_numpy()) & (t.shift(-1) - t == step).to_numpy()
    ok[:400] = False
    return (t.to_numpy() + step)[ok].astype(np.int64), x[ok], up[ok]
