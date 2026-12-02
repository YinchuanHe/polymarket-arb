# polymarket-arb

Read-only scanner for structural arbitrage on Polymarket. It places no orders and uses no credentials.

## Run

```bash
pip install -r requirements.txt
```

```bash
python -m pmarb.scan
```

```bash
python -m pmarb.scan --loop 120
```

Each pass prints a summary and appends one JSON line to `data/scans-YYYYMMDD.jsonl`.
A full pass over every open event takes one to two minutes over REST.

## What it checks

For every negRisk (multi-outcome, mutually exclusive) event whose quoted prices are within 3 cents of an arbitrage, it fetches live order books and walks the depth, net of taker fees:

- `neg_no_set`: buy one NO on each of k outcomes. At most one loses, so the set pays at least k-1. Safe on any subset of outcomes.
- `neg_yes_set`: buy one YES on every outcome for less than $1. Only safe when the listed outcomes are exhaustive, so it is marked unsafe if the event is augmented, or if any market has closed, stopped trading or has a resolution proposed.

Single-market YES + NO sets are not scanned: Polymarket's book is unified (a YES bid at p is a NO ask at 1-p), so they cannot be bought below $1 from a resting book.

It also writes a maker watchlist: markets with a wide spread and real 24h volume, which is where resting limit orders could earn the spread.

Fees follow the published formula, `shares * rate * (p * (1 - p)) ** exponent`, using each market's own `feeSchedule`.

## Maker markout study

```bash
python -m pmarb.markout --per-tier 130 --pool 2100 --days 5
```

Samples markets across volume tiers, pulls their taker fills and per-minute midpoints, and measures what resting orders made after each fill: the spread earned minus how far the price then moved against the maker. It reports the result against two reference prices, by category, volume tier, spread and taker trade size, plus the edge for a quoter who takes at most $20 of each trade. See the module docstring for what the numbers leave out. `reports/` keeps dated outputs.

## Paper trader

```bash
python -m pmarb.paper
```

```bash
python -m pmarb.paper --report
```

**Stopped on 2026-12-02** after 25 hours: −$67.76 on $5,559 filled, in line with the historical replay. The service no longer runs it; its record stays readable. What it did: it tested the small-size maker strategy without placing orders. It rests a virtual $20 bid and ask at the best prices of up to 20 liquid, tight, fee-paying markets, skipping the categories where makers lost in the markout study and anything within a day of resolution or kick-off. When the spread is three ticks or more it quotes one tick inside it on both sides, so it is first in line; with two ticks only the side with the longer queue steps in. Where it can only join the best price, it skips a side whose queue is worth more than 2% of the market's 24h volume. Fills come from the public trade tape under pessimistic queue rules for joined levels and an optimistic one for improved levels (see the module docstring). That tape is cached for five minutes per URL, so each poll asks for a fresh copy. Because even a fresh copy trails the book by a few seconds, an order is also filled as soon as the other side of the book moves past its price, and an order that was pulled still takes the trades that happened while it rested. Quotes are pulled for ten minutes after a $2,000 taker trade or a 2c move between polls, and everything halts at a $200 loss. It also estimates the liquidity reward its resting orders would earn, using Polymarket's published scoring and assuming every other order in the book is credited in full. The estimate is logged as `rewards` beside the P&L and is not part of it. State and logs live in `data/paper/run<N>/`, so a restart carries on; `N` changes whenever the fill rules do, so results under different rules never mix.

The reward farm has its own $1,000, state and logs (`data/paper/farm2/`). Every hour it ranks all rewarded markets by estimated reward per dollar tied up, takes up to 25 (one per event, no weather, more than three days from resolution), and rests the minimum rewarded size on both sides, 60% of the way from the midpoint to the edge of the reward range. Once $900 is in positions it only quotes the side that closes a position, and it keeps offering out of a market after leaving it. It exists to measure whether liquidity rewards outweigh what the fills cost, so read its P&L and its `rewards` estimate together. The first version (`farm1`, 24 hours) lost $29.93 on fills against an estimated $161 of rewards, but ended with $1,036 of positions in markets it had stopped quoting, which a $1,000 account could not have carried.

A third strategy, `pmarb/taker.py`, takes liquidity instead of providing it. For Bitcoin and Ethereum markets of the form "above K on a date" or "reaches K during a period" it computes the probability implied by the spot price and Deribit's option marks, buys YES or NO at the prices showing in the book when that differs from the price by more than five cents after the taker fee, and sells when the book comes back to fair value. It deploys at most $300 of its $1,000, half of it at most in bets that all win the same way. State and logs are in `data/paper/opt1/`. On historical executed prices this rule earned +9% per dollar with a standard error of 13, so it is a lead being watched, not a result.

It polls over REST every 20 seconds, so it reacts slower than a live bot would. That makes the adverse-selection side of the result pessimistic and the fill side roughly fair.

### Watching a remote run

Set `STATUS_TOKEN` in the environment and the paper trader also serves a read-only HTTP view on `$PORT` (default 8080):

```bash
curl -H "Authorization: Bearer $STATUS_TOKEN" https://your-host/status
```

`/status` returns the config, running commit, latest equity, positions, resting orders and each market's reward settings and estimated reward so far. `/fills?since=TS` and `/equity?since=TS` return logged rows after a timestamp. With no `run` it shows the stopped spread strategy. Add `run=farm` to read the reward farm (`run=farm1` for its first version), or `run=options` for the option-implied strategy. `/health` needs no token. Nothing can be changed through it; strategy changes go through git.

## Real-money calibration (not running anywhere)

```bash
python -m pmarb.live run
```

The reward income in the paper farm is an estimate, and Polymarket only pays rewards on real orders. `pmarb/live.py` is a small test to check the estimate against what is actually paid: it quotes the farm's minimum-size orders in up to four rewarded markets with a $150 budget and logs the estimate, whether each order is scoring, and the rewards paid per day.

Without `--live` it is a dry run that sends nothing. Real orders need `--live`, `PMARB_LIVE=yes` in the environment, credentials (see the module docstring) and a pass from Polymarket's own location check. Every order is a post-only buy that expires by itself after ten minutes; a $30 loss, a file named `STOP` in the output directory, Ctrl-C or SIGTERM cancel the orders it placed. The deployed paper service does not start it.

```bash
pip install -r requirements.txt -r requirements-live.txt
```

```bash
python -m pmarb.live preflight
```

```bash
PMARB_LIVE=yes python -m pmarb.live run --live
```

```bash
python -m pmarb.live report
```

It has only been exercised in dry-run mode and against a fake exchange in the tests. The first live run should be watched.

## Research

The studies behind the strategy choices (historical order book replay, calibration, copy trading, weather, reward survey) are in `research/`, with their outputs in `reports/`. See `research/README.md`.

## Tests

```bash
python -m pytest -q
```

## Limits

- REST polling only, so opportunities that live for seconds are missed. A websocket feed is the next step and needs a host that allows websockets.
- A positive result is a snapshot, not a fill: the legs are separate orders and prices can move between them.
- Order minimums and gas are not modelled.
