"""Trial 30: Kronos's view of the next bar for each market. See PLAN.txt.

    python research/kronos/predict.py WORKDIR KRONOS_REPO btc5|btc15|btc15e|eth15

KRONOS_REPO is a clone of github.com/shiyu-coder/Kronos; needs torch, einops, huggingface_hub and safetensors.
Reads set_<series>.npz (first_seconds/build.py, or build_set.py here) and the Binance bars (gp15/pull_bars.py). Writes
kronos_<series>.npz: start, s_open, s_last, move, bar_up. Saves as it goes and picks up where it stopped.
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import torch

LOOKBACK, PATHS, BATCH = 400, 16, 32
SERIES = {"btc5": ("bars_BTCUSDT_5m.npy", 300), "btc15": ("bars_BTCUSDT.npy", 900),
          "btc15e": ("bars_BTCUSDT.npy", 900), "eth15": ("bars_ETHUSDT.npy", 900)}  # the last two are trial 31's


def main():
    work, repo, series = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
    sys.path.insert(0, repo)
    from model import Kronos, KronosTokenizer
    from model.kronos import sample_from_logits

    torch.manual_seed(1)
    torch.set_num_threads(3)
    tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base").eval()
    model = Kronos.from_pretrained("NeoQuasar/Kronos-small").eval()
    name, step = SERIES[series]
    bars = np.load(work / name)
    start = np.load(work / f"set_{series}.npz")["start"]
    at = np.searchsorted(bars[:, 0], start)
    whole = (at < len(bars)) & (at >= LOOKBACK)
    whole[whole] &= (bars[at[whole], 0] == start[whole]) & (bars[at[whole] - LOOKBACK, 0] == start[whole] - LOOKBACK * step)
    out = work / f"kronos_{series}.npz"
    s_open, s_last, move = (np.full(len(start), np.nan) for _ in range(3))
    if out.exists():  # matched by start time, so a set that has grown since keeps what was done
        saved = np.load(out)
        to = np.minimum(np.searchsorted(start, saved["start"]), len(start) - 1)
        same = start[to] == saved["start"]
        s_open[to[same]], s_last[to[same]], move[to[same]] = saved["s_open"][same], saved["s_last"][same], saved["move"][same]
    todo = np.flatnonzero(whole & np.isnan(s_open))
    print(f"{series}: {len(start)} markets, {whole.sum()} with {LOOKBACK} unbroken bars, {len(todo)} to do", flush=True)
    began = time.time()
    for n, lo in enumerate(range(0, len(todo), BATCH)):
        rows = todo[lo:lo + BATCH]
        x = np.stack([np.column_stack([bars[e - LOOKBACK:e, 1:6], bars[e - LOOKBACK:e, 5] * bars[e - LOOKBACK:e, 1:5].mean(1)]) for e in at[rows]]).astype(np.float32)
        mean, std = x.mean(1, keepdims=True), x.std(1, keepdims=True)
        stamps = pd.to_datetime(np.stack([bars[e - LOOKBACK:e, 0] for e in at[rows]]).ravel(), unit="s")
        stamp = np.column_stack([stamps.minute, stamps.hour, stamps.weekday, stamps.day, stamps.month]).reshape(len(rows), LOOKBACK, 5).astype(np.float32)
        with torch.no_grad():
            s1, s2 = tokenizer.encode(torch.from_numpy(np.clip((x - mean) / (std + 1e-5), -5, 5)), half=True)
            logits, context = model.decode_s1(s1, s2, torch.from_numpy(stamp))
            paths = []
            for _ in range(PATHS):
                first = sample_from_logits(logits[:, -1, :], temperature=1.0, top_k=0, top_p=0.9, sample_logits=True)
                second = sample_from_logits(model.decode_s2(context, first)[:, -1, :], temperature=1.0, top_k=0, top_p=0.9, sample_logits=True)
                paths.append(tokenizer.decode([torch.cat([s1, first], 1), torch.cat([s2, second], 1)], half=True)[:, -1, :].numpy())
        bar = np.stack(paths, 1) * (std + 1e-5) + mean  # markets, paths, (open, high, low, close, volume, amount)
        s_open[rows] = (bar[:, :, 3] > bar[:, :, 0]).mean(1)
        s_last[rows] = (bar[:, :, 3] > x[:, -1, 3][:, None]).mean(1)
        move[rows] = (bar[:, :, 3] / bar[:, :, 0] - 1).mean(1)
        if n % 25 == 24 or lo + BATCH >= len(todo):
            np.savez(out, start=start, s_open=s_open, s_last=s_last, move=move, bar_up=np.where(whole, bars[np.minimum(at, len(bars) - 1), 4] > bars[np.minimum(at, len(bars) - 1), 1], False))
            print(f"  {lo + len(rows)} of {len(todo)} after {time.time() - began:.0f}s", flush=True)


if __name__ == "__main__":
    main()
