# polymarket-arb

Polymarket strategy research, historical replay, forward paper trading and order execution.

See the [pipeline design and handoff](docs/PIPELINE.md) for module boundaries, portal behavior, Railway service ownership, and the options trial record.

## Trading pipeline

| Stage | Module | Output |
| --- | --- | --- |
| Discovery | `pmarb.discovery`, `pmarb.markout` | Structural arbitrage candidates and a maker watchlist, plus trade-tape evidence for evaluating new ideas. |
| Backtest | `pmarb.backtest`, `research/replay` | Historical fill simulations from prepared order-book blocks and forward paper results from Railway. |
| Strategy | `pmarb.registry`, `pmarb.pipeline`, `pmarb.taker`, `pmarb.strategy` | [Strategy records](#strategy-records) in the `registry` branch choose what runs with which parameters, and `pmarb.pipeline` moves them through trials and approvals. `pmarb.taker` makes option-implied entry and exit decisions; `pmarb.strategy` makes maker quotes, which `pmarb.paper` trades. |
| Orders | `pmarb.fills`, `pmarb.orders` | `pmarb.fills` applies simulated fills and quote changes. `pmarb.orders` submits, cancels and reconciles real orders through the configured broker. |

Record each discovery hypothesis in [the trial log](research/TRIALS.md) and use the [research workflow](research/README.md) to prepare historical inputs. Review replay results before configuring a paper run. The discovery scanner produces research leads. The paper runner uses its configured strategies.

```bash
pip install -r requirements.txt -r requirements-research.txt
python -m pmarb.discovery
python -m pmarb.backtest replay maker WORK/blocks/2026-07-08T14 data/replay/maker.jsonl
```

Use `complete-set` with a prepared event block containing `events.json` instead of the maker selection file. The historical simulators share the paper strategy's maker quote and fill rules.

The existing Railway `polytrading / paper-trials` service (named `paper-trader` until 2026-12-05) runs forward paper trading from the `paper-trader` branch and stores its state under `/data/paper`. To fetch results, set `PMARB_PAPER_STATUS_URL` to the service's HTTPS origin and provide its existing `STATUS_TOKEN` through the environment.

```bash
python -m pmarb.backtest railway --run options
python -m pmarb.backtest railway --run farm --view equity --since 0 --limit 100
python -m pmarb.paper --report
```

The Railway reader uses the deployed service's authenticated read-only status endpoint. The existing calibration CLI defaults to a dry broker.

### Promoting a strategy

Paper trials, their reports and approvals are registry changes, made with `pmarb.pipeline` (see [Strategy records](#strategy-records)):

```bash
export STATUS_URL=https://<paper-trials origin> STATUS_TOKEN=<its token>   # or RAILWAY_LINKED_DIR=<dir linked to the Railway project>
python -m pmarb.pipeline trial-start opt1-w3 opt1 --hours 72 --scoring opened_in_window
python -m pmarb.pipeline trial-score opt1-w3          # after the window ends
python -m pmarb.pipeline approve opt1-w3 --capital 100 --loss-limit 20
```

`trial-start` opens the window at the service's latest poll and pins it to the strategy version the service reports. `trial-score` pages through the complete equity and fill logs, assesses them with `pmarb.promotion`, keeps the evidence under `data/trials/<trial>/` and records the report with the evidence digests. An equity row produced by another version fails the trial. `approve` records an operator's decision and is refused unless the recorded report is eligible. Only run it on the owner's explicit decision.

The owner can also promote a strategy without a qualifying trial, when their own judgement is the evidence: Promote on the portal with "No trial" as its basis, or from the command line. It is the next tier only, with no cap on its size, and the reason is kept in the registry beside the approval:

```bash
python -m pmarb.pipeline promote opt1 --capital 100 --loss-limit 20 --reason "Why it is promoted without a trial"
```

It writes `approvals/opt1-manual-<tier>.json`, which lets the record go live like any approval. Activating it on the worker needs `--manual` as well as the restated limits, and the record must have the version there that the owner promoted.

A live strategy's next tier rests on a trial of its running tier, read from its own journal on the worker instead of a paper service:

```bash
python3 deploy/hk-worker/azure/worker.py export opt1 && \
  python -m pmarb.pipeline trial-start opt1-t1 opt1 --journal data/live-exports/opt1.json --hours 72 --max-drawdown 15
python3 deploy/hk-worker/azure/worker.py export opt1 && \
  python -m pmarb.pipeline trial-score opt1-t1 --journal data/live-exports/opt1.json   # after the window ends
python -m pmarb.pipeline approve opt1-t1 --capital 250 --loss-limit 40
```

`export` saves the journal's active tier and equity rows, without the wallet or positions. `trial-start --journal` needs equity recorded in the last two minutes, so export just before it. The trial is pinned to the tier, capital and live version the journal runs, is scored on equity, and fails at `--max-drawdown`, which may not exceed the tier's loss limit. `trial-score --journal` assesses the journal's rows through the export's time and records their digest.

The rest of this section is the assessment itself, which can also be run by hand on downloaded evidence. Start a fresh observation window at each capital tier. The trial manifest records the strategy, run, version, starting equity, observation window, and maximum gap between snapshots. For a live trial, also record its current capital and the maximum permitted drawdown during the trial.

Use the complete `equity.jsonl` for the named run. The Railway paper runner stores equity under `/data/paper/<run>/equity.jsonl`. The results endpoint returns at most 500 rows per request; page with `order=asc`.

```bash
python -m pmarb.promotion TRIAL.json EQUITY.jsonl
```

A trial qualifies after the full window if its score is positive, the strategy stayed active, and the data met the continuity and drawdown limits in the manifest. The manifest's `scoring` field fixes the rule before results arrive. `equity`, the default, scores the change from baseline equity. `opened_in_window` scores only markets the strategy first entered inside the window, so a position carried in from before the window cannot decide the result. It needs the run's complete fill log (page through the status API's `/fills`) and a `/status` snapshot taken after the window ends.

```bash
python -m pmarb.promotion TRIAL.json EQUITY.jsonl --fills FILLS.jsonl --positions STATUS.json
```

Live tiers keep `equity` scoring until the live journal supports per-position scoring. Provide the newly approved capital and loss limits to produce the next-tier plan.

```bash
python -m pmarb.promotion TRIAL.json EQUITY.jsonl --capital 100 --loss-limit 20
```

### Live options execution

`pmarb.live_options` trades a strategy record with real money. It uses the paper runner's market selection and decision rules with the record's params, scales the record's money (`start_cash`, stakes and caps) from the paper capital it was tried with to the approved capital, and sends price-protected fill-and-kill orders through the Polymarket SDK. Each live strategy has its own wallet, its own journal under `<root>/<id>/` and, on the Hong Kong worker, its own systemd unit `polytrading-live@<id>`. Paper positions stay on Railway.

A strategy goes live in four steps, each a separate decision:

1. `python -m pmarb.pipeline approve TRIAL --capital 100 --loss-limit 20` records the owner's approval of a qualifying trial in the registry, or `promote ID ... --reason` the owner's promotion without one.
2. `python -m pmarb.pipeline stage ID live` moves the record to stage `live`. The registry refuses a live record without an approval of one of its trials. The paper service keeps paper trading it.
3. `activate` on the execution host funds the tier. It reads the registry and restates the approved limits, which is the confirmation an approval on the public registry branch needs before it releases money. A first tier also checks the trial's evidence against the digests in the recorded report, re-assesses it, and requires the record to have, with the host's code, the version the trial observed.
4. `run`, or starting the worker's unit, trades it.

```bash
pip install -r requirements.txt -r requirements-live.txt
PMARB_LIVE=yes python -m pmarb.live_options activate opt1 opt1-w3 --capital 100 --loss-limit 20 --evidence data/trials/opt1-w3
PMARB_LIVE=yes python -m pmarb.live_options activate opt1 opt1-manual-1 --capital 100 --loss-limit 20 --manual
PMARB_LIVE=yes python -m pmarb.live_options run opt1
python -m pmarb.live_options status opt1
python -m pmarb.live_options equity opt1 > live-equity.jsonl
python -m pmarb.live_options export opt1 > opt1-export.json   # tier and equity for a live trial, without the wallet
```

When eligible, fund one Polymarket Deposit Wallet, which the live strategies share, each within the capital allocated to its own book ([Shared wallet](docs/PIPELINE.md#shared-wallet)), with the credentials documented in `pmarb.orders`. The runner requires a direct connection and checks eligibility before initializing the SDK. On the worker, use `deploy/hk-worker/azure/worker.py activate` and `start` ([runbook](docs/HK_WORKER.md#activate-live-execution)).

The capital cap limits the strategy's allocation and open purchase cost. The loss budget sets a cash floor against total loss of held shares. A drawdown to the loss limit halts further orders on the next observed valuation. The runner reserves fees, records each intent before submitting it, and advances only once settlement shows in the wallet's balances. An order whose posting gets no definitive answer is never retried: five minutes later the runner looks it up in the account's trades and settles it by what they and the wallet show.

While running, the runner reads the registry every five minutes and trades only while the newest valid snapshot has the record at stage `live` with the params it was activated with. Otherwise it pauses: it settles an order already sent, sends nothing new and holds its positions. Moving the record back to `live` resumes it within the activated tier. A registry change can pause or resume a tier but never enlarge it, because the limits and params are pinned in the journal at activation. A `PAUSE` file in the strategy's directory pauses it the same way until the file is removed: the portal's Pause button and `worker.py pause ID` write it, and only a passkey-signed Resume on the portal or `worker.py resume ID` removes it. A `STOP` file in the strategy's directory halts it for good. The journal also pins the strategy's live version, its version plus the live execution modules (`live_options.py`, `orders.py`, `promotion.py`), so a code change that alters it stops the runner. When only those modules changed, the owner's passkey-signed Re-activate on the portal carries the active tier onto the new code, with the same book, limits and tier (`live_options reactivate`); a change to the strategy's own code or params needs fresh evidence and a new activation. A market the runner may not enter, because another strategy or the wallet already holds it, is passed over once with a printed reason, and the poll goes on to the next one. An order the exchange refuses with HTTP 400 counts as not filled, and a buy must clear the exchange's $1 minimum after the order library's fee estimate. A redemption that has left no trace after five minutes is tried again. A market-data request that fails or times out skips that poll; any other error stops the runner, and systemd starts it again a minute later, however often that happens. A halt (the loss limit, a `STOP` file, or a wallet that no longer matches the books) is the owner's to clear: the runner exits with status 3, which systemd does not restart. A started strategy also starts again after the host reboots.

For a higher tier, the trial is an observation window in the strategy's own live journal ([Promoting a strategy](#promoting-a-strategy)), recorded in the registry with `tier`, `current_capital` and `max_drawdown`, and approved as before. Stop the runner and call `activate` again without `--evidence`; it tops the strategy's allocation up to the new capital from the wallet's unallocated cash. Activation checks that the journal's own rows are the ones whose digest the registry's report recorded, assesses them again and carries forward cash and positions.

## Discovery scanner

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
python -m pmarb.registry list     # strategy records, stages and versions
python -m pmarb.registry run      # trade every paper-stage record; python -m pmarb.paper does the same
python -m pmarb.registry report
```

**Stopped on 2026-12-02** after 25 hours: −$67.76 on $5,559 filled, in line with the historical replay. The service no longer runs it; its record stays readable. What it did: it tested the small-size maker strategy without placing orders. It rests a virtual $20 bid and ask at the best prices of up to 20 liquid, tight, fee-paying markets, skipping the categories where makers lost in the markout study and anything within a day of resolution or kick-off. When the spread is three ticks or more it quotes one tick inside it on both sides, so it is first in line; with two ticks only the side with the longer queue steps in. Where it can only join the best price, it skips a side whose queue is worth more than 2% of the market's 24h volume. Fills come from the public trade tape under pessimistic queue rules for joined levels and an optimistic one for improved levels (see the module docstring). That tape is cached for five minutes per URL, so each poll asks for a fresh copy. Because even a fresh copy trails the book by a few seconds, an order is also filled as soon as the other side of the book moves past its price, and an order that was pulled still takes the trades that happened while it rested. Quotes are pulled for ten minutes after a $2,000 taker trade or a 2c move between polls, and everything halts at a $200 loss. It also estimates the liquidity reward its resting orders would earn, using Polymarket's published scoring and assuming every other order in the book is credited in full. The estimate is logged as `rewards` beside the P&L and is not part of it. State and logs live in `data/paper/run<N>/`, so a restart carries on; `N` changes whenever the fill rules do, so results under different rules never mix.

The reward farm has its own $1,000, state and logs (`data/paper/farm2/`). Every hour it ranks all rewarded markets by estimated reward per dollar tied up, takes up to 25 (one per event, no weather, more than three days from resolution), and rests the minimum rewarded size on both sides, 60% of the way from the midpoint to the edge of the reward range. Once $900 is in positions it only quotes the side that closes a position, and it keeps offering out of a market after leaving it. It exists to measure whether liquidity rewards outweigh what the fills cost, so read its P&L and its `rewards` estimate together. The first version (`farm1`, 24 hours) lost $29.93 on fills against an estimated $161 of rewards, but ended with $1,036 of positions in markets it had stopped quoting, which a $1,000 account could not have carried.

A third strategy, `pmarb/taker.py`, takes liquidity instead of providing it. For Bitcoin and Ethereum markets of the form "above K on a date" or "reaches K during a period" it computes the probability implied by the spot price and Deribit's option marks, buys YES or NO at the prices showing in the book when that differs from the price by more than five cents after the taker fee, and sells when the book comes back to fair value. It deploys at most $300 of its $1,000, half of it at most in bets that all win the same way. State and logs are in `data/paper/opt1/`. On historical executed prices this rule earned +9% per dollar with a standard error of 13, so it is a lead being watched, not a result.

It polls over REST every 20 seconds, so it reacts slower than a live bot would. That makes the adverse-selection side of the result pessimistic and the fill side roughly fair.

A second kind on the same signal, `optrisk` (`pmarb/risk.py`), sizes by a loss budget instead of fixed stakes and a direction cap. Each entry may lose `risk_share` of the budget (`stop_loss`), and what is open plus what has been lost since the start may not pass `book_share` of it. A position counts its whole cost, or with a stop (`stop_frac` below 1) the stop's share plus `gap_frac`, the allowance for a fill under the stop; a stopped position is sold at the bid and its market is left alone for `stop_cooldown_s`. `max_hours_left` keeps entries to markets that end within that many hours (0 is no limit). It imports the options rule's signal and exit from `pmarb/taker.py` and changes nothing there, so `opt1`'s version is the same. Trial 28 found no stop that beats selling at fair value (`reports/2026-12-08/opt-stops.txt`). The proposed records are [`research/opt_stops/risk1.json`](research/opt_stops/risk1.json) (no stop) and [`stop1.json`](research/opt_stops/stop1.json) (a 20% stop, to measure the gap on real books); add one with `python -m pmarb.pipeline add`. The kind is paper only: it has no live runner (see [the pipeline handoff](docs/PIPELINE.md#loss-budget-options-kind)).

A fifth paper strategy, kind `midwin` (`pmarb/midwindow.py`), bets inside the window of 5-minute Bitcoin markets (trial 27). At 60, 120, 180 and 240 seconds in, a model on Binance prices to the second gives the chance of Up; where that beats the ask of a side plus the fee by `margin`, `stake_usd` of that side is bought on paper at the ask shown `fill_delay_s` after the chance was ready, and held to resolution. The gain in the backtest is being about a second ahead of the book, so the 20-second poll is of no use to it: the runner listens to Binance's stream on a thread of its own and `step()` only records equity. Each bet logs the asks it saw for `watch_s`, so the cost of a tenth of a second can be read from `fills.jsonl`. The models are data (`pmarb/midwindow_model.json`, written by `research/mid_window/export_model.py`) and part of the version. It is paper only. The proposed record is [`research/mid_window/mid1.json`](research/mid_window/mid1.json), with its criteria in [`PAPER.txt`](research/mid_window/PAPER.txt). Its record `mid1` was retired by the owner on 2026-12-11 after two days on paper; the kind stays for a later record.

A sixth paper strategy, kind `closefav` (`pmarb/closefav.py`), follows a taker into the favourite of daily share and index markets in the last ten minutes before the New York close (trial 40). When the public trade feed shows a taker buy at a price above 0.50 and at most 0.90, it buys the same side on paper at its ask while the ask is in that band, and holds to resolution. It sends no orders. Its record and criteria are `research/index_close/close1.json` and `PAPER.txt`.

A seventh paper strategy, kind `notes` (`pmarb/notes.py`), reads Polymarket's public feed of clarification notes (trial 43). A model is given each note with the market's question, its rules and the last price before the post; on a YES or NO label the run buys that side on paper at its asks of 0.98 or less, 30 to 300 seconds after the post, and holds to resolution or seven days. It sends no orders. The reader takes its key from `ANTHROPIC_API_KEY` in the service's environment; without one it bets nothing. Its record and criteria are `research/clarifications/note1.json` and `PAPER.txt`. It is prepared and not yet deployed.

### Strategy records

A strategy is a kind plus a record. The kind is code, registered in `pmarb/registry.py`: its parameter type, its paper runner, the modules whose source decides its behaviour, and for a kind that can trade live, the modules that execute it (`options`, `optrisk`, `midwin`, `farm`, `spread`). The record is data: one JSON file in the `strategies/` folder of the [`registry` branch](https://github.com/YinchuanHe/polymarket-arb/tree/registry), named after its id:

```json
{"id": "opt1", "kind": "options", "stage": "paper", "aliases": ["options"], "params": {"edge_in": 0.05, "...": "every parameter"}}
```

- The id names the strategy's state directory (`data/paper/<id>/`) and its status API run.
- `stage` is `paper` (the paper service trades it), `live` (the paper service still trades it, and the execution host may trade it with real money under a tier activated there; see [Live options execution](#live-options-execution)) or `retired` (its history is served; nothing trades). A live record needs an approval in the registry, and its kind needs a live runner; `options` has one.
- `params` lists every parameter of the kind, so the record states exactly what runs and a changed default in code cannot alter it.

A strategy's version is a hash of its kind's modules and its params, shown by `list` and `/status` and written into every equity snapshot. Changing a kind's modules gives every record of that kind a new version, which has to earn promotion again. Deploying changes to anything else, including other kinds, leaves the version unchanged. A test (`tests/test_registry.py`) checks that each kind's module list covers everything its code imports.

The registry branch also holds trial manifests (`trials/`), recorded trial reports (`reports/`), approvals (`approvals/`) and `log.jsonl`, one line per change. It is kept apart from the code, so no change to it needs a deploy. The paper services check it every five minutes. They start records that become paper-stage and stop retired ones without a restart. A snapshot that fails any check is ignored, and the last good one keeps running. A record's params are pinned to its state directory on its first run, so a record that comes back with other params is refused: retune under a new id. Change the registry with `pmarb.pipeline`, which edits the branch in a temporary git worktree, checks the whole registry, logs the change and pushes one commit:

```bash
python -m pmarb.pipeline show                            # records, trials, reports, approvals, recent changes
python -m pmarb.pipeline retune opt1 opt2 edge_in=0.06   # a new paper record from opt1's params
python -m pmarb.pipeline stage opt2 retired              # stop paper trading it
python -m pmarb.pipeline stage opt1 live                 # allow live trading under a tier activated on the worker
python -m pmarb.pipeline add RECORD.json                 # a new record, for example of a new kind
```

A new strategy goes from research to a paper trial by [From a discovery to a paper trial](docs/NEW_STRATEGY.md). Add `--dry-run` to see the change without pushing it. `python -m pmarb.registry list --registry DIR` reads a local directory instead of the branch.

`tests/test_options_replay.py` replays recorded venue inputs through `opt1` and checks the fills and equity against those produced by the commit named in the fixture. A deliberate change to the options decisions needs a regenerated fixture (`tests/options_replay.py`).

### Railway deployment

The Docker image runs `pmarb.registry run`, which paper-trades every paper-stage record in the registry (`$REGISTRY`, default `github:YinchuanHe/polymarket-arb#registry`) and stores results under `/data/paper/<id>`, with the last good registry snapshot in `/data/paper/registry.json`. The `paper-trials` service builds it from the GitHub `paper-trader` branch; fast-forward that branch to `trading-pipeline` to deploy. A deploy that changes a kind's modules gives its records new versions and fails their open trials, so check `python -m pmarb.pipeline show` first.

### Pipeline monitor

The portal is a separate service and the place the owner operates the pipeline. Its dashboard and order journal show live execution, with Pause and Resume per live strategy. Trials shows paper runs, trials and their promotion status, with Promote and Start trial per strategy and the worker's results under Operator actions. Pause needs only the login. Promote, Resume and Start trial are signed with the owner's passkey in the browser and checked by the worker, which carries them out: see [Operating from the portal](docs/PIPELINE.md#operating-from-the-portal). The portal hands each request to the worker in its answer to the next heartbeat, within about a minute. Missing feeds appear as unavailable or unconnected.

Build with `portal/` as the Docker context. Set `PORTAL_PASSWORD` to a strong secret of at least 24 characters and sign in as `operator`. Set `PORTAL_ORIGINAL_URL` to the paper service's private status origin, with its `PORTAL_ORIGINAL_TOKEN` stored server-side. Strategies, trials, trial reports, approvals and registry changes come from the paper service's `/registry`. Venue eligibility comes from the Hong Kong worker's latest heartbeat.

The Discovery view shows the idea funnel from `research/IDEAS.md`, which the portal reads from the public repository's `trading-pipeline` branch every five minutes. `PORTAL_IDEAS_URL` points it at another copy, and an empty value turns it off.

The portal reads sources under `PORTAL_DATA_DIR` (default `/data`). Provide each live strategy's SQLite journal at `live/<id>/options.sqlite` (or the first layout's single journal at `options-live/options.sqlite`), discovery scan exports as `scans-*.jsonl`, and history replay exports under `replay/`. SQLite snapshots transferred between hosts must be consistent database backups. Paper equity charts show the latest snapshots from the status API. Final trial results use the report recorded in the registry.

### Watching a remote run

Set `STATUS_TOKEN` in the environment and the paper trader also serves a read-only HTTP view on `$PORT` (default 8080):

```bash
curl -H "Authorization: Bearer $STATUS_TOKEN" https://your-host/status
```

`/status` returns the strategy record and version, config, running commit, registry commit, latest equity, positions, resting orders and each market's reward settings and estimated reward so far. `/fills?since=TS` and `/equity?since=TS` return the newest 500 rows after a timestamp, or the oldest with `order=asc`. `/registry` returns the registry snapshot the service runs, which records are running or refused, and the last sync error. Add `run=` with a record's id or alias: `run=opt1` (alias `options`) for the option-implied strategy, `run=farm2` (alias `farm`) for the reward farm, `run=farm1` for its first version. With no `run` it shows the stopped spread strategy (`run2`). `/health` needs no token. Nothing can be changed through it; strategy changes are record changes.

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
