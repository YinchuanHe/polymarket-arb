# Research

One-off studies behind the strategy decisions. Ideas not yet tested wait in the [discovery backlog](IDEAS.md). A study that should run on paper follows [From a discovery to a paper trial](../docs/NEW_STRATEGY.md): plan first, then the report, record files and paper criteria in the same PR. Each script reads public data only: no credentials, no orders. Outputs from the runs on 2026-12-01 are in `reports/2026-12-01/`.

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
| Crypto target prices against option-implied value | `crypto_targets/collect.py`, `collect_trades.py`, `backtest_trades.py` (and `backtest.py`, kept as a warning) | On logged prices the rule shows +38% per dollar, which is an artefact. On executed prices: +9% per dollar, standard error 13. A lead, not evidence. |
| What the top crypto account does | `crypto_targets/account_pull.py`, `account_xray.py` | It buys below option-model value with 81% of its dollars and sells at about model value. One account, chosen because it ranks first. |
| Threshold ladders, deadline ladders, split + convert, niche map | `structure/ladder_scan.py`, `deadline_scan.py`, `split_convert.py`, `niche_map.py` | One real ladder violation, not worth the capital lock-up. Split + convert does not make the kept outcomes free: they cost about their own ask. |
| Obscure event markets: open a week or more with under $500 traded | `obscure/collect.py`, `collect_trades.py`, `analyze.py` | No mispricing outside elections: every cell is within two standard errors of zero. Sorting by final volume instead shows a false +12c to +16c. Trades there are about $10 each, so even a real edge would not carry $1,000. |
| Temperature bins one day ahead, and an account promoted for weather markets | `weather_bins/PLAN.txt`, `pull_fills.py`, `outcomes.py`, `analyze_account.py`, `collect_bins.py`, `analyze_bins.py` | The account is real: +5.1% on $1.11M, mostly by resting orders bought the day before. The bins are priced right at the midpoint, so buying NO across the board makes nothing. Its edge is its choice of bins. |
| Bundle contracts bought below the product of their legs | `bundles/PLAN.txt`, `pull.py`, `report.py` | Bundles are sold by market makers quoting in 400 ms. Buyers pay 1.5c over the product and lost 8.4%; the few buys under the product lost too. Nothing here for a buyer, and quoting is not a $1,000 job. |
| Funding carry on share perpetuals | `perp_carry/PLAN.txt`, `pull.py`, `backtest.py` | Funding is real, +20.7% a year before costs on the markets held, but premium changes and switching leave +10.8% (t 1.4). Failed its mark. |
| The options rule on Solana and XRP | `crypto_targets/ALTS_PLAN.txt`, `alts_collect.py`, `alts_backtest.py` | +1.8% per dollar (t 0.23) with a proxy volatility. Not shown. |
| Technical-feature bets on 15-minute Bitcoin markets, by boosted trees and by a genetic search for formulas | `gp15/PLAN.txt`, `PLAN_GP.txt`, `pull_bars.py`, `pull_opens.py`, `features.py`, `screen.py`, `opens_report.py`, `backtest.py`, `gp.py` | The features predict the next Binance bar (55 to 58% of bets), which is what a backtest on bars shows. Polymarket settles on a 60-second Chainlink average (53 to 54% of the same bets) and sells the predicted side at 0.52: +1.5c a share by the trees and +1.0c by 940,000 mined formulas (t 0.7 each), near zero at the fee charged since 2026-11-20. 5-minute Bitcoin markets are priced exactly (−0.05c); 15-minute Ether shows +1.6c (t 0.8) on $67 of flow. Failed four times; `PLAN_WIDER.txt` is the last. |
| A model on per-second prices aimed at how 5- and 15-minute Bitcoin markets settle | `first_seconds/PLAN.txt`, `pull_seconds.py`, `build.py`, `backtest.py` (markets from `gp15/pull_opens.py`) | The markets settle on the mean of the 60 seconds before each end. The price before the start already calls the outcome as well as the model does. Bets where the two disagree: +0.4c a share (t 0.6) on 5-minute markets, −0.5c at today's fee. Failed. |
| Buying during the window of 5-minute Bitcoin markets, from per-second Binance prices | `mid_window/PLAN.txt`, `backtest.py`, `delay_check.py`, `stamp_lag.py` (seconds from `first_seconds/pull_seconds.py`, trades from `gp15/pull_opens.py` with ranges) | +1.27c a share on 23,540 bets (t 3.8, both halves): the first pass of the written bar. The model is no more accurate than the price; it is one second ahead of it. With data one second older the gain is +0.25c (t 0.8), with six seconds older −0.83c. Trade times in the history are block times, about a second late. Live shadow run (`PLAN_LIVE.txt`, `live_shadow.py`, `live_score.py`; no orders): on 152 signalled bets the ask half a second after our signal cost 0.46c a share more than the test assumed, 0.87c after one second. Passed its lines narrowly; packaged for a paper trial as kind `midwin` (`pmarb/midwindow.py`, `export_model.py`, `mid1.json`, `PAPER.txt`). On paper (`mid1`) it lost $198 on 645 bets in 49 hours (t -1.1) and the owner retired it on 2026-12-11 |
| Kronos, a published model pre-trained on candlesticks, on 5- and 15-minute Bitcoin markets | `kronos/PLAN.txt`, `PLAN_CONFIRM.txt`, `predict.py`, `backtest.py`, `pull_earlier.py`, `build_set.py`, `confirm.py` (markets and bars from `gp15`, sets from `first_seconds/build.py`) | The model calls the next bar 50 to 51% of the time, not the 90% of the post that brought it. Three of four cells lost; the fourth (+2.14c a share, t 2.2) lost 1.40c on 7,712 bets in markets it had not seen. Failed twice. |
| Splitting money over every mix and letting the winners grow (Cover's universal portfolio, from a post) | `universal/PLAN.txt`, `PLAN_CONFIRM.txt`, `backtest.py`, `confirm.py` (15-minute bars from `gp15`, the five-minute set from `first_seconds/build.py`; `confirm.py` pulls daily prices itself) | It ends near the best fixed split, as promised, and the best fixed split of four coins over 2022 to 2026 was half cash: $1,000 became $877. On five-minute markets it lost 2.8c per dollar staked. The one positive variant, holding last month's winner, did not hold on earlier years or other coins. Failed three times. |
| The mid-window rule on markets that still charge a fee rate of 0.01: Ether, Solana and XRP 5-minute markets, hourly Bitcoin | `mid_window/PLAN_COINS.txt`, `PLAN_HOURLY.txt`, `coins.py`, `backtest.py` (it now takes the seconds and trades files, the window and the checkpoints as arguments; `first_seconds/pull_seconds.py` takes the coin) | Ether +0.32c a share (t 0.8), Solana and XRP zero, the three together +0.14c on 44,464 bets (t 0.4); hourly Bitcoin −1.65c on 1,241 bets (t −0.8). The rule does not carry off 5-minute Bitcoin. Failed twice. |
| Daily share and index "close" markets in the last ten minutes before the New York close | `index_close/PLAN.txt`, `backtest.py` (the side the share's own price favours); `PLAN_FAVOURITE.txt`, `favourite.py`, `favourite_checks.py` (the side Polymarket prices above 0.50); screen in `screens/index_updown.py` | The outside price adds nothing: +0.55c a share (t 0.1). Polymarket's own favourite at 0.90 or less made +4.88c on 627 bets in 230 earlier trading days (t 3.4, both halves): the second pass of a bar written first. A buyer a minute later got the same. Fills are $17 at the median, so it is $90 to $260 a month if the book gives what the tape shows. To paper as `close1` (`index_close/close1.json`, `PAPER.txt`), where it failed in two weeks and was retired on 2026-12-24: 30 bets, -$40.42, 2.62c paid over the trigger against the 2.0c allowed (`reports/2026-12-24/close1-paper.txt`). |
| Stops and loss-based sizing on the options rule | `opt_stops/PLAN.txt`, `collect.py` (then `crypto_targets/collect_trades.py`), `backtest.py`, `PAPER.txt` | No stop beats selling at model value: price stops give up 5 to 7 points per dollar staked and fill far under their level (95th percentile loss 46% of the stake for a 20% stop). Per dollar of risk the 20% stop ties (+10.1% against +9.8%). Failed its rule; a loss-budget kind without a stop goes to paper, with the stop beside it as a measurement. |
| A limit on the time left at entry on the options rule | `opt_horizon/PLAN.txt`, `backtest.py` (data of `opt_stops`) | Entries a day out earn +2.7% a dollar (se 2.9) and one to three days out −1.0%; the signal is strongest three to seven days out. No limit meets the rule set first. A seven-day limit made more with a larger fall and misses narrowly. |
| An account promoted for a market-making bot on 5-minute Bitcoin markets | `screens/updown_account.py`, `updown_account_report.py` | Its resting fills make +0.30c a share in a week (t 0.7) and nothing in the second half; it has paid $198k in taker fees and half its profit is rebates. The published bot loses in its own paper test. |
| The favourite in the last 30 seconds of 5-minute Bitcoin markets | `late_favourite/PLAN.txt`, `pull.py`, `backtest.py` | +1.14c a share on 796 bets (t 1.38), +0.61c for a follower two seconds later. Failed its bar. |
| Buying the side a clarification note favours after it posts | `clarifications/PLAN.txt`, `trial43.py`, `trial43_checks.py`, the reader's prompt and labels beside them; screens in `screens/clarifications.py`, `clarification_lead.py`, `clarification_feed.py`, `clarification_queue.py` | Trial 43 meets its bar: +5.07c a share over 114 texts (t +3.20), both halves up, +$2,088 on $20,988; against the label -7.25c. About $70 to $150 a month at $200 a market, and most texts are older than the reader's knowledge, so it goes to paper first. |
| Quotes left from before an engine stop (the migration of 2026-12-14) | `screens/restart_books.py` (the recording), `screens/restart_read.py` (the reading) | Makers had 12 minutes to cancel before matching came back. $276 of best quotes were off with hindsight, against $30 to $390 at an ordinary read; the clear $93 went in one to six seconds. Dropped. |
| Weekly magnitude-6.5 earthquake counts against a Poisson pace | `quake_counts/PLAN.txt`, `screens/quake_counts.py` | Trial 45: +18.4% a week over 19 weeks (t +1.31), halves of opposite sign. Failed its bar. The last day of the week is up in both samples; that is idea 72, not a result. |
| The weekly market on the odds of another market | `odds_of_odds/PLAN.txt`, `screens/odds_of_odds.py` | Planned as trial 44; it runs when 20 settlement prints have a bet. |
| Round 5's screens: temperature bins from the running maximum, hourly crypto ladders, thin hours, Parcl home values, Netflix weekly, box office, pools large against volume, Anthropic KPI pools, penny bids, low-tier tennis | `screens/temp_running_max.py`, `hourly_ladder_makers.py`, `hour_markout.py`, `parcl_bins.py`, `netflix_weekly.py`, `box_office.py`, `pool_vs_volume.py`, `anthropic_pools.py`, `penny_bids.py`, `tennis_low_tier.py` | Eight dropped, Parcl and the pools wait, box office is a narrow lead. `reports/2026-12-21/screen-round-5.txt`. |
| The cheap side of ladders in their last days | `tails/PLAN.txt`, `tails/follow.py`, `tails/score.py`, `tails/shadow.py`, `tails/shadow/` | Trials 46 and 47, both failed: numeric ladders +1.91c a share (t +2.26) on the period the screen had not read, crypto +0.50c (t +0.77). `shadow.py` saves the real asks at each pass and settles them later; its reads are kept in `tails/shadow/` because a session's disk is not. `reports/2026-12-24/ladder-tails.txt`. |
| Round 6's screens: who was right in the last days of settled markets (two passes), disputed resolutions, directional lines, and the pools of the French department, OpenRouter and AI lab markets | `screens/settled_census.py`, `calibration.py`, `taker_bands.py`, `taker_band_cuts.py`, `disputes.py`, `directional_lines.py`, `pool_vs_volume.py` | Nine dropped, the French department pools wait for the farm variant, the numeric ladders went to trial 46. `calibration.py` is the first pass and is not evidence (midpoints, and markets kept by whole-life volume); `taker_bands.py` replaced it. `reports/2026-12-24/screen-round-6.txt`. |
| The cheap side of ladders with a resting bid | `tails/PLAN_REST.txt`, `tails/rest.py` (one bid, filled when traded through); `tails/PLAN_FRONT.txt`, `tails/front.py` (the front of the queue and one tick inside) | Trials 48 to 51, all failed. By market the front of the queue made +4.22c, +3.45c and +1.87c a share on three periods; in dollars a bid loses at the back of the queue (-$6,939) and one tick inside on the third period (-$1,779), because it fills in full where the favourite wins. `reports/2026-12-28/ladder-resting.txt`. |
| Round 7's screens: maker markout on the new engine, the size of the fill, weekends, culture favourites, games by sport, the first hours of a new market, Kalshi's temperature prices | `screens/hour_markout.py`, `tape_cuts.py`, `first_hours.py`; `tails/follow.py --only culture` | Nine dropped and one unfinished (Kalshi). `tape_cuts.py` reads only tapes that `taker_bands.py` or `follow.py` cached. `reports/2026-12-28/screen-round-7.txt`. |

## Rules for calling something a result

Adopted on 2026-12-01 after three results in two days turned out to be artefacts.

1. **Count the tries.** Every direction and variant goes into `TRIALS.md`, including the failures. A result is read against the whole list.
2. **A backtest claim needs a t-statistic of 3.** Below that it is a lead: worth a paper run, not real money.
3. **Prices must be ones that could be traded.** Logged midpoints are not, when books are empty or wide. Use executed trades or order books.
4. **Nothing from after the decision may choose what is tested.** No selecting markets on final volume, no weights that depend on later trading.
5. **Costs in.** Fees, spread and queue position.
6. **The same sign in each part of the period.**
7. **Know who is on the other side** and why they would keep losing.
8. **One account or one month is a story.** A top-ranked account is a survivor.
9. **Reserved data is opened once**, for a strategy about to get real money. The blocks are listed in `TRIALS.md`.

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

`extract.py DATE HOUR HOURS OUT` pulls contiguous hours of the PMXT order book archive (`r2v2.pmxt.dev`, hourly files from mid-May to early August 2026 were present when this was run; later dates were not) and keeps 600 sampled markets. Markets are chosen from the first hour only, and that hour is not traded. `meta.py` and `analyze.py` expect `blocks/` and `sim/` in the current directory. `sim.py` shares `desired_quotes` from `pmarb.strategy` and `apply_trades` and `crossed_fill` from `pmarb.orders`, so a change to those rules changes the replay. The event scripts follow the same pattern with `neg/` and `simneg/`.

## Reading the results

- The replay is position-blind for single markets: every fill is scored by where the midpoint went 1, 10 and 60 minutes later. Dollars per market-day are therefore on the high side; the percentage of dollars filled is not affected.
- Quotes placed inside the spread assume nobody outbids them. That flatters the strategy.
- Six blocks of seven hours from May to July 2026 is a sample, not a history. The archive had no files for the most recent three months. On 2026-12-24 the archive host answered "Forbidden" for every hour asked, so the replay has no public source of books as things stand.
- The crypto target study prices every market from one implied-volatility index, not from each strike's own option price, and covers 27 weeks of a single Bitcoin path.
- The copy-trading scripts were written by a helper session and spot-checked, not rerun. Their working directory is `COPY_STUDY_DIR` (default `data/copytrading`).
- Two earlier ways of measuring favourites gave conflicting answers and were dropped: selecting markets on final volume over-samples upsets, and averaging trades inside an event with share weights is biased. `first_trade.py` avoids both.
