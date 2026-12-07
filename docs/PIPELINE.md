# PolyTrading pipeline design and handoff

Last verified operational snapshot on 2026-12-05, Shanghai time. Inspect Railway for current deployment state. The [README](../README.md) has run commands, configuration names, and test instructions.

## Modules and handoffs

| Stage | Owner | Inputs and outputs |
| --- | --- | --- |
| Discovery | [Scanner](../pmarb/discovery.py), [maker markout](../pmarb/markout.py) | Public market, book, and trade data become structural arbitrage candidates, unsafe flags, and maker watchlists. Scan output is `data/scans-YYYYMMDD.jsonl`. |
| Historical backtesting | [Backtest CLI](../pmarb/backtest.py), [replay code](../research/replay/) | Prepared historical order-book blocks produce maker and complete-set replay JSONL. The replays reuse maker quoting and simulated fill primitives. The CLI can also read forward paper data for review. |
| Strategy | [Strategy registry](../pmarb/registry.py), [registry source](../pmarb/source.py), [pipeline commands](../pmarb/pipeline.py), [maker rules](../pmarb/strategy.py), [paper runner](../pmarb/paper.py), [options rules and market data](../pmarb/taker.py) | Records in the `registry` branch choose which strategies run with which parameters; trials, reports and approvals sit beside them. Market data and inventory become desired maker quotes or entry and exit decisions. The options paper and live runners share market selection and signal rules. |
| Orders | [Paper fills](../pmarb/fills.py), [order handlers](../pmarb/orders.py), [live options runner](../pmarb/live_options.py) | Paper orders update simulated positions. Live options orders use price-protected fill-and-kill orders, a durable SQLite journal, confirmed trade sizes, and wallet balance reconciliation. The separate [reward-farm calibration runner](../pmarb/live.py) uses post-only orders. |

A discovery candidate enters research review, then historical replay when suitable data exists. Forward paper trials run against current market data. An operator reviews the evidence before activation. For live options, each intent is journaled before submission. An unresolved submission blocks later orders while the operator reconciles it. Paper and live positions use separate stores.

## Strategies as entities

A strategy is a kind (code, registered in `pmarb/registry.py`) plus a record (data, one JSON file in the `registry` branch). Only a new or changed kind needs a code change. The [README](../README.md#strategy-records) has the record format and the commands. The work is in three phases:

1. **Merged in PR #27.** Records, versions computed per strategy from its kind's modules and params, a paper runner that trades every paper-stage record, and `/status` and equity snapshots that carry the version. Options and maker code no longer share modules, so a change to one leaves the other's version alone. A replay of recorded venue inputs checks that `opt1` decides exactly as before.
2. **Merged in PR #28.** Records, trial manifests, trial reports, approvals and an audit log live in the `registry` branch, which the paper services re-read every five minutes, so a registry change needs no deploy. `pmarb.pipeline` adds, retunes and retires records, starts and scores trials and records approvals, one checked and logged commit each. Trials are pinned to the strategy version, and an equity row from another version fails a trial. The portal lists records, trials and registry changes from the paper services' `/registry`.
3. **Done on `strategy-live`.** A record can be at stage `live`, which needs an approval in the registry. `pmarb.live_options` trades any live options record, not only `opt1`. It uses the record's params with the money scaled to the approved capital, and refuses a record whose version on the worker differs from the version the trial observed. Live strategies share one wallet (`/etc/polytrading/live.env`, see [Shared wallet](#shared-wallet)); each has its own book in its own journal (`/var/lib/polytrading/live/<id>/`) and its own systemd unit (`polytrading-live@<id>`). The second factor for an approval on the public branch is activation on the worker: over SSH, the operator restates the approved limits, and the worker checks the trial evidence against the report's digests. A running strategy reads the registry and pauses when its record leaves `live`; a registry change cannot enlarge a tier. The portal and worker monitor show one row per live strategy. A live record's next tier rests on a trial of its running tier: `worker.py export` saves the journal's tier and equity without the wallet, `pipeline trial-start --journal` and `trial-score --journal` open and score the trial from such exports, and activating the next tier on the worker checks that its own journal rows are the ones the recorded report assessed. The portal follows a live trial through the worker's heartbeat.

Rollout of phases 1 to 3:

1. Done on 2026-12-07: the `registry` branch holds `tests/data/registry` with a fresh `registry.init` timestamp. It must exist before any service runs the new code, because a service that starts without a reachable registry or a cached snapshot trades nothing until it can read one.
2. Done on 2026-12-07: `paper-validation` runs `17092e9`. It read the registry at `d05c045` and continued its `opt1` and `farm2` state. The portal runs `04fed26`, and its unused `PORTAL_TRIAL` variable was removed. The Hong Kong worker runs `e94df88`. It reads the registry and computes the same versions, has the unit template, and no live strategy is installed or running. Until `paper-trials` runs the new code, the portal asks it for `opt1` by its alias `options`.
3. Done on 2026-12-07 at 13:02 Shanghai time, before w2 ended, at the owner's request: `paper-trials` runs `0946201` (the GitHub `paper-trader` branch was fast-forwarded). It reports `opt1` at version `a05294e23488eb42` and `farm2` at `f60adf8192baceab`, and both continued from their last equity after a 38-second restart. Its Railway start command is still `python -m pmarb.paper --out /data/paper`, which runs the registry runner.
4. Done: w2 was scored as failed, with the reason "the strategy version changed", because the deploy fell inside its window. It could not have funded a live tier anyway: its version is a git commit, and activation requires the record's version on the worker to equal the trial's.
5. Done: w3 (`opt1-w3`) observes `paper-trials / opt1` from **2026-12-07 13:03:52 to 2026-12-10 13:03:52 Shanghai time**, pinned to `a05294e23488eb42`, baseline **$1,887.33**, scored on positions opened in the window, 300-second maximum gap. Do not deploy a change to the options kind's modules or `opt1`'s params before it ends. Other deploys leave its version alone. The worker scores it about two minutes after it ends and keeps its evidence; a job on the owner's Mac tries again at 14:30 Shanghai time in case the worker could not. If it qualifies, the owner may promote `opt1` on the portal with the trial as its basis.

Running on 2026-12-08: the portal at `0f92393` (operating from the portal, PR #42), the Hong Kong worker at `4914ab3` (shared wallet, PR #47), and `paper-trials` at `c68474f`, which neither touches. On the worker, the operator helper, its sudo rule, `operator.env`, the registry deploy key (read-write, made on the VM) and the owner's passkey are installed, so the portal offers Promote, Resume and Start trial, and the worker scores ended trials. The wallet's session key is `/etc/polytrading/live.env`, shared by every live strategy. `opt1` is promoted by hand to tier 1 (`opt1-manual-1`) and staged live. Its first activation from the portal was refused under the earlier rule that a strategy's wallet hold no more than its capital, so nothing has traded and no live strategy runs. `paper-trials` was redeployed during w3 at 02:23 Shanghai time without changing `opt1`'s version `a05294e23488eb42`.

## Portal design and data sources

[PolyTrading portal](https://pipeline-portal-production.up.railway.app) serves an authenticated view and is where the owner operates the pipeline: promote, start a live tier, resume, open a trial, pause. The [portal source](../portal/) contains the page, client logic, server, and data adapters. Each surface distinguishes unavailable data from a real zero or empty result.

| View | Scope | Source |
| --- | --- | --- |
| Dashboard | Real-money performance for all live strategies together or one at a time, over 1H, 24H, 7D, 30D or all time: net P&L and return on allocated capital, P&L over the range, equity and allocated capital; a P&L chart with a line per strategy and their total; each strategy's drawdown against its loss limit; a table comparing the strategies (tier, P&L, return, drawdown, closed trades, win rate, last fill), with Pause, or Resume, per strategy; open positions; execution health | The worker's heartbeat summaries of each live strategy's SQLite journal (`live/<id>/options.sqlite`), or journals beneath `PORTAL_DATA_DIR` |
| Orders & Fills | Live order intents, reconciliation, and confirmed fills | Same live journal |
| Discovery | The idea funnel: the pool, what is in backtest, what is in paper and what was dropped. Below it, the latest structural candidates and maker watchlist | The funnel is [research/IDEAS.md](../research/IDEAS.md) on `trading-pipeline`, read from GitHub every five minutes (`PORTAL_IDEAS_URL`; empty turns it off), so a merged change to the pool needs no deploy. The scanner tables read `scans-*.jsonl` |
| Backtests | Historical replay outputs | `replay/*.jsonl` |
| Trials | Paper equity, simulated fills, positions, strategies, trials and their recorded reports, approvals and registry changes. Promote and Start trial per strategy, and the operator's actions with the worker's results | The `paper-trials` private status API, including its `/registry`; venue eligibility from the worker heartbeat |

The Dashboard is the default view. Each heartbeat carries every live strategy's book and its last 40 minutes of equity rows, each with its P&L against the capital allocated when it was taken; the portal keeps them at one row per minute (`history` in `worker-telemetry.sqlite`), so its charts cover any range and bridge a worker outage of up to 40 minutes. A round trip is a market's position from its first buy until it is sold or redeemed to nothing; it is won when it returned more cash than it took. All paper activity belongs in Trials. The browser calls the portal's authenticated API, and the server calls the paper services over Railway private networking. Paper status tokens stay server-side. Portal login uses the `operator` account and the Railway service's `PORTAL_PASSWORD`. Each paper chart shows a recent window from the status API. Full-window promotion assessment uses the complete equity log. Transferred SQLite artifacts need transaction-consistent snapshots.

At the last verification, on 2026-12-08, the paper feed supplied real snapshots and the Discovery funnel read `research/IDEAS.md`. The live journal, scanner and replay feeds had no connected artifacts in the deployed portal. The portal reads those artifacts when present and leaves their production feeds unconnected until a source is configured.

### Operating from the portal

The portal cannot reach the worker; the worker posts a heartbeat every 30 seconds and the portal answers with what the owner asked for. Every request is a same-origin POST that needs the operator login and an `X-Portal-Action` header that a cross-site request cannot send.

- **Pause** (`/api/pause`) needs only the login, because it can only stop trading. The monitor writes the strategy's `PAUSE` file and never removes one; the runner settles what it sent and sends nothing new.
- **Promote, Resume and Start trial** (`/api/action`) are signed in the browser with the owner's passkey (Touch ID or Face ID): the WebAuthn challenge is the SHA-256 of the action's exact text. The portal stores the text and signature and relays them; it cannot check or forge them. The monitor hands each one to the operator helper (`pmarb/operate.py`), which runs as root through one sudo rule and checks the signature against the passkey installed on the worker over SSH (`worker.py trust-passkey`). An action must be under ten minutes old and runs once.
- **Promote** records the approval of the next tier, on a trial the worker scored or without a trial with the owner's reason (see below), stages the record live, activates the tier with the signed limits, which allocates its capital from the shared wallet's unallocated cash, and starts it. A running strategy is stopped for the activation and restarted, at its old tier if the activation fails. **Resume** removes a pause and starts a stopped strategy. **Start trial** opens a paper trial on `paper-trials`, or a trial of a live record's running tier on its journal.
- **Scoring** needs no request: every five minutes the helper scores each trial whose window ended two minutes ago, keeps the evidence on the worker and records the report.

The helper writes the registry with its own deploy key (`worker.py registry-key`), so its commits are checked, logged and public like any other. A leaked portal password, or control of the Railway service, can therefore pause trading and register a passkey that nobody has installed, but cannot fund, restart or change a strategy. Each result appears under Operator actions on the Trials page.

## Direct execution host

[Hong Kong worker runbook](HK_WORKER.md). The execution process can run separately from Railway on a venue-eligible direct Hong Kong connection. It runs on an Azure East Asia VM with a session key; the live service is installed but not enabled. Its monitor publishes bounded journal summaries and a heartbeat to a dedicated authenticated route. The portal displays them, and relays the owner's signed actions, without holding the execution host's wallet credentials.

## Manual promotion

Promote on the portal with "No trial" as its basis, or `pipeline promote ID --capital USD --loss-limit USD --reason TEXT`, records the owner's promotion of a record to its next tier without a qualifying trial, as `approvals/<id>-manual-<tier>.json` with the reason and the record's version. The registry accepts it only as the record's next tier (each tier above the first needs an approved tier below it). It has no cap. A manual approval lets the record go live like any other. Activation on the worker still needs the limits restated, by the passkey-signed action or over SSH with `--manual` to confirm there is no evidence to check, and the version the owner promoted.

## Shared wallet

The worker has one wallet, a Polymarket Deposit Wallet whose session key is in `/etc/polytrading/live.env`, and every live strategy trades from it. The limits live in our system, not in the wallet: each strategy's journal keeps its book (the capital allocated to it, its cash and its positions), and the strategy's capital cap and loss limit apply to that book (`Pool` in [`pmarb/live_options.py`](../pmarb/live_options.py)). Equity, P&L and trials on the portal are per book.

- Activating a tier allocates its approved capital to the book from the wallet's unallocated cash, which is whatever the wallet holds beyond the cash of all the books. A next tier tops the book up to its new capital. Activation fails only when the unallocated cash is short.
- The owner can deposit or withdraw unallocated cash at any time. If the wallet holds less than the books' cash, each strategy halts when it next checks.
- One order settles on the wallet at a time, and a market belongs to one book at a time, so each change to the wallet while an order settles belongs to that order's book. A strategy leaves alone a market the wallet holds outside the books.
- Not built yet: a wallet-wide loss limit, and returning a retired strategy's book to the unallocated cash.

## Railway ownership

Project `polytrading` (renamed from `hong-kong-proxy` on 2026-12-05), environment `production`.

| Service | Role | Release and storage |
| --- | --- | --- |
| `paper-trials` | Paper-trades every paper- and live-stage record in the registry (`opt1`, `farm2`) and serves their status and `/registry` | Tracks the GitHub `paper-trader` branch. Owns the original `/data` volume. |
| `portal` | Web portal: views, and the owner's relayed requests | Uploaded from `trading-pipeline` with `portal/` as the Docker context. Owns its artifact volume and reads the paper service's private status API and `/registry`. |

On 2026-12-05 the services were renamed from `paper-trader`, `pipeline-paper` and `pipeline-portal`, and the unused `hk-proxy` service was removed. Internal hostnames, public domains and volume names kept their original names, for example `paper-trader.railway.internal` and `paper-trader-volume`. Records before that date use the old service names. On 2026-12-07 `paper-validation` was deleted with its volume: once both services ran the registry, it ran the same records with the same code as `paper-trials`, and no trial observed it.

When uploading the portal, use a named target so it cannot replace `paper-trials`. Check the paper run's deployment ID and recent polls before and after a change. Trial manifests name the service as well as the run, so a later paper service can run the same record without mixing evidence.

## Options trial and promotion decisions

- The approved first live tier has a **$100 total capital cap and $20 loss limit**. This is conditional on qualifying paper evidence and a passing eligibility check. Local direct eligibility returned blocked during the build. Real-money execution was tested with simulated and SDK-backed fixtures.
- The first options trial observed `paper-trader / opt1` from **2026-12-04 00:40:33 to 2026-12-07 00:40:33 Shanghai time**. It started at **$1,436.03** equity under commit `4a536136c5f4fafe1e9195d4fc81551801598f35`, with a 300-second maximum gap between observations.
- On **2026-12-05 at 10:45 Shanghai time**, Railway deployed `10d3449d52743f74fc274334f783e3c0a1b2cdb8` to `paper-trader`. This preceded the portal deployment. The paper service kept producing data, and the portal flags the version change. The mixed-version window cannot qualify under the original manifest.
- A fresh window started for `paper-trials / opt1` from **2026-12-05 18:20:21 to 2026-12-08 18:20:21 Shanghai time** under commit `10d3449d52743f74fc274334f783e3c0a1b2cdb8` (deployment `8f9eddfa`), baseline **$1,922.76**, 300-second maximum gap. It is recorded in the registry as `opt1-w2`; the manifest was first kept in `data/trials/options-72h-w2.json`. The change from `4a53613` touched only `pmarb/live.py`, a report, the trial log and a test, not the options strategy. On 2026-12-07 at 13:02 Shanghai time `paper-trials` was deployed inside this window at the owner's request, and w2 was recorded as failed. w3 followed; see the rollout above.
- [Promotion](../pmarb/promotion.py) checks the completed window, positive incremental net equity, continuity, halt state, and the configured drawdown limit when applicable. A higher tier requires a fresh qualifying trial in the current live journal and explicit approval of the new capital and loss limits. The live runner checks eligibility before initializing its broker.
- The older [research decision table](../research/TRIALS.md#decision-gates) records separate experimental criteria and proposed budgets. For the options workflow on `trading-pipeline`, use the version-bound activation rules and the explicit limits above.

The original trial manifest and approval were stored in ignored `data/trials/` files and summarized in the portal configuration. The dates, commit, baseline, gap limit, and approved amounts are recorded here so a fresh checkout can recover the context without those local files. Equity files, raw fills, wallet state, and credentials remain outside Git.
