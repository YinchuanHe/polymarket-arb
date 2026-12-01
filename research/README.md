# Research

One-off studies behind the strategy decisions. Each script reads public data only: no credentials, no orders. Outputs from the runs on 2026-12-01 are in `reports/2026-12-01/`.

```bash
pip install -r requirements.txt -r requirements-research.txt
```

Scripts take a working directory or file paths as arguments and write there; nothing is written into the repository. Downloads are large for the replay (about 0.4 GB per archive hour, deleted after each hour is filtered).

## What was tested and what came out

| Study | Scripts | Result |
|---|---|---|
| Fills on real historical books, single markets | `replay/extract.py`, `meta.py`, `sim.py`, `analyze.py` | The spread strategy's fills lose about 0.9% of dollars filled within an hour (standard error 0.3); three variants also lose. Farm quotes 2.7c from the midpoint cost about $1.6 per market-day in fills. |
| Complete-set market making in multi-outcome events | `replay/extract_events.py`, `sim_events.py`, `analyze_events.py` | Negative in all four variants; about break-even at best where every outcome could be sold. |
| Buying near-certain outcomes | `calibration/collect.py`, `collect_trades.py`, `first_trade.py` | No measurable edge at 0.95 and above: prices match outcomes within the error. |
| Copying profitable wallets | `copytrading/step1_pool.py` … `step6_extra.py` | Past winners do not stay winners; a follower loses after fees and spread. |
| Weather markets against a public forecast | `weather/prep.py`, `forecasts.py`, `prices.py`, `backtest.py` | The market is far sharper than a plain day-ahead forecast; trading on the forecast loses. |
| Liquidity reward survey | `rewards/survey.py`, `analyze.py` | Median estimated reward 0.45% of tied-up capital a day, higher in thin markets. An estimate only; it ignores what fills cost. |
| Threshold ladders, split + convert, niche map | `structure/ladder_scan.py`, `split_convert.py`, `niche_map.py` | One real ladder violation, not worth the capital lock-up. Split + convert does not make the kept outcomes free: they cost about their own ask. |

## The replay, in order

```bash
python research/replay/extract.py 2026-07-08 14 7 WORK/blocks
```

```bash
cd WORK && python REPO/research/replay/meta.py
```

```bash
python REPO/research/replay/sim.py blocks/2026-07-08T14 sim/2026-07-08T14.jsonl
```

```bash
python REPO/research/replay/analyze.py
```

`extract.py DATE HOUR HOURS OUT` pulls contiguous hours of the PMXT order book archive (`r2v2.pmxt.dev`, hourly files from mid-May to early August 2026 were present when this was run; later dates were not) and keeps 600 sampled markets. Markets are chosen from the first hour only, and that hour is not traded. `meta.py` and `analyze.py` expect `blocks/` and `sim/` in the current directory. `sim.py` imports the paper trader's own `desired_quotes`, `apply_trades` and `crossed_fill`, so a change to those rules changes the replay. The event scripts follow the same pattern with `neg/` and `simneg/`.

## Reading the results

- The replay is position-blind for single markets: every fill is scored by where the midpoint went 1, 10 and 60 minutes later. Dollars per market-day are therefore on the high side; the percentage of dollars filled is not affected.
- Quotes placed inside the spread assume nobody outbids them. That flatters the strategy.
- Six blocks of seven hours from May to July 2026 is a sample, not a history. The archive had no files for the most recent three months.
- The copy-trading scripts were written by a helper session and spot-checked, not rerun. Their working directory is `COPY_STUDY_DIR` (default `data/copytrading`).
- Two earlier ways of measuring favourites gave conflicting answers and were dropped: selecting markets on final volume over-samples upsets, and averaging trades inside an event with share weights is biased. `first_trade.py` avoids both.
