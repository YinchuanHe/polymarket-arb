# Direct Hong Kong order worker

Railway hosts the portal and the paper runners. A separate machine in Hong Kong can run the options worker over its own direct connection once Polymarket confirms it is eligible. The portal receives health and journal summaries over HTTPS and relays the owner's passkey-signed actions back in its answers, which the worker checks itself. The worker's wallet credentials and SQLite journal stay on the execution host.

## Set up monitoring first

Use an existing machine with a verified direct Hong Kong connection or a Hong Kong Linux VM under the user's control. Install the repository and its Python virtual environment. On a Linux host using systemd, the example units in [deploy/hk-worker](../deploy/hk-worker/) use a `polytrading` service account, the checkout under `/opt/polytrading`, and persistent state under `/var/lib/polytrading`. The service account needs read access to the checkout and write access to the state directory.

Run the read-only eligibility check on the intended worker.

```bash
PMARB_EXECUTION_COUNTRY=HK .venv/bin/python -m pmarb.worker_monitor preflight
```

The expected result is `{"status":"eligible","country":"HK"}`. A blocked result, a different country, or an unavailable check leaves live activation pending.

Set `PORTAL_WORKER_ID=hk-options` and a dedicated `PORTAL_WORKER_TOKEN` in Railway's portal service. Configure the same ID and token in the execution host's monitoring environment, with `PORTAL_MONITOR_URL=https://pipeline-portal-production.up.railway.app` and `PMARB_EXECUTION_COUNTRY=HK`. On Linux, use `/etc/polytrading/monitor.env` with access restricted to administrators.

```bash
.venv/bin/python -m pmarb.worker_monitor --data /var/lib/polytrading publish
```

Verify the worker heartbeat and eligibility on the portal dashboard. The monitor unit can run continuously before a live journal exists. It sends only monitoring data through its dedicated credential. The portal marks the worker stale after two minutes without a fresh heartbeat. The monitoring credential cannot read the portal or enable trades.

## Current host: Azure East Asia

The worker runs on `polytrading-hk-worker` in resource group `polytrading-hk` (Azure East Asia, Hong Kong): a `Standard_B2pts_v2` Arm VM with Ubuntu 24.04 and a static IP. SSH is allowed from one operator IP only. AWS Lightsail was tried first, but its Hong Kong region setup did not finish, so no Lightsail resources exist.

```bash
deploy/hk-worker/azure/provision.sh                        # create the VM (re-runnable)
python3 deploy/hk-worker/azure/worker.py pin               # pin host keys read through Azure, into ~/.ssh/polytrading_hk_known_hosts
python3 deploy/hk-worker/azure/worker.py allow-my-ip       # after the operator's IP changes
RAILWAY_LINKED_DIR=<linked dir> python3 deploy/hk-worker/azure/worker.py deploy   # ship committed HEAD
python3 deploy/hk-worker/azure/worker.py status
```

`deploy` ships the committed `HEAD` with `git archive`, runs [bootstrap.sh](../deploy/hk-worker/bootstrap.sh), installs both requirement files, records the commit in `/opt/polytrading/DEPLOYED_COMMIT` and restarts the monitor. It writes `monitor.env` only when it is missing and never starts a live strategy. It installs the unit template [`polytrading-live@.service`](../deploy/hk-worker/polytrading-live@.service), one instance per live strategy, which systemd starts again a minute after its runner exits on an error, however often that happens, but not after a halt (exit status 3). `worker.py start` and the operator helper enable the instance they start, so it starts again after a reboot, and `deploy` enables those already running; `worker.py stop` disables it. `deploy` also removes the first layout's single `polytrading-live.service` if it was never enabled. `status` lists the live instances and whether the wallet is installed, runs the eligibility check and reads the registry from the VM, as the live runners do.

### Session key

The live strategies sign with one Polymarket session key for one Deposit Wallet, which they share ([Shared wallet](PIPELINE.md#shared-wallet)), rather than with the wallet owner's key. The key is generated on the VM and its private half stays in `/etc/polytrading/live.env` (root, 0600). The owner key is used once on the operator machine to authorize it.

```bash
python3 deploy/hk-worker/azure/session_key.py generate             # prints the new key's address
.venv/bin/python deploy/hk-worker/azure/session_key.py authorize <address> [--apply]
python3 deploy/hk-worker/azure/session_key.py install              # relayer key and wallet address to the VM
.venv/bin/python deploy/hk-worker/azure/session_key.py check       # read-only check from the VM
```

The current key was authorized on the dedicated Deposit Wallet on 2026-12-05 with scope `CLOB`, valid until 2027-06-03. `session_key.py check` prints both addresses. Revoke the key on Polymarket's Session keys page. The on-chain authorization carries only the address and expiry; the scope is sent to Polymarket's relayer. Whether the key can make wallet transactions other than trades, including redemptions or transfers, has not been verified. If it can, everything in the wallet is exposed to the worker, not only what is allocated to strategies, so keep in the wallet only what the strategies need plus what you are willing to expose that way.

On 2026-12-05 a manual round trip through `OptionsSdkBroker` from the VM confirmed eligibility, signing, fill-and-kill handling and settlement: 5.285715 shares bought at 0.280 and 5.28 sold at 0.279, net cost $0.03. These orders are not in the live journal.

## Activate live execution

A strategy trades with real money only after four separate steps. Approval, which only the owner decides, and staging are registry changes made on the operator machine. Activation and start are commands on the worker, run over SSH from the operator machine:

```bash
python -m pmarb.pipeline approve opt1-w3 --capital 100 --loss-limit 20   # the owner's decision, recorded in the registry
python -m pmarb.pipeline stage opt1 live
python3 deploy/hk-worker/azure/worker.py activate opt1 opt1-w3 --capital 100 --loss-limit 20
python3 deploy/hk-worker/azure/worker.py start opt1                       # asks you to type the id
python3 deploy/hk-worker/azure/worker.py stop opt1
```

The registry branch is public, and anyone who can push to it could write an approval. An approval therefore releases nothing by itself. `activate` needs SSH access to the worker, which allows one key from one IP address, and the operator restates the approved capital and loss limit there. It uploads the trial's evidence from `data/trials/<trial>/`, written by `pipeline trial-score`, and the worker checks it against the digests in the recorded report and assesses it again. It also checks that, with the worker's code, the record has the version the trial observed. Activation runs `pmarb.live_options activate` with the shared wallet and allocates the approved capital to the strategy's book from the wallet's unallocated cash. It does not start trading.

These steps are what the portal's Promote does in one action, once the owner's passkey is installed; see [Operating from the portal](PIPELINE.md#operating-from-the-portal). The commands remain for operating over SSH.

### The owner's passkey and the worker's registry key

```bash
python3 deploy/hk-worker/azure/worker.py registry-key    # once: a deploy key, made on the VM, that can push the registry
python3 deploy/hk-worker/azure/worker.py trust-passkey   # after Set up passkey on the portal
```

`trust-passkey` reads the passkey registered on the portal, shows its fingerprint, which the portal shows too, and installs it as `/var/lib/polytrading-operator/passkey.json` once you type the fingerprint. To replace the passkey, register a new one on the portal and run it again. The operator helper (`/usr/local/sbin/polytrading-operate`, `pmarb/operate.py`) keeps its registry clone, the evidence of the trials it scored and the actions it has run under `/var/lib/polytrading-operator/private/`. `deploy` installs the helper, its sudo rule and `/etc/polytrading/operator.env`, which holds the paper service's status token for scoring.

### Promotion without a trial

The owner can promote a strategy without a qualifying trial, one tier at a time, with the reason kept in the registry. Activating it is the same, with `--manual` to confirm there is no trial evidence to check:

```bash
python -m pmarb.pipeline promote opt1 --capital 100 --loss-limit 20 --reason "..."   # the owner's decision
python -m pmarb.pipeline stage opt1 live
python3 deploy/hk-worker/azure/worker.py activate opt1 opt1-manual-1 --capital 100 --loss-limit 20 --manual
```

### Pause and resume

```bash
python3 deploy/hk-worker/azure/worker.py pause opt1    # or the Pause button on the portal's dashboard
python3 deploy/hk-worker/azure/worker.py resume opt1   # or Resume on the portal, signed with the passkey
```

A pause writes `/var/lib/polytrading/live/<id>/PAUSE`. The strategy settles any order it already sent, sends nothing new and keeps its positions until the file is removed. The portal's Pause button asks the monitor to write it in the answer to the next heartbeat, and the monitor never removes one; only a passkey-signed Resume or `worker.py resume` does. A paused strategy records no equity, so a pause inside a live-tier trial leaves a gap that fails the trial.

Each running strategy reads the registry every five minutes. It pauses, settling any order already sent but sending nothing new, when the record leaves stage `live` or changes. It resumes within its activated tier when the record is live again. To stop for good, run `stop`, or create a `STOP` file in `/var/lib/polytrading/live/<id>/`, which halts the strategy. Keep `PMARB_EXECUTION_COUNTRY=HK` on the execution host. Each unit runs the eligibility check before it starts. The monitoring service does not sign or submit orders. It reports every strategy's journal to the portal.

### Next tier

A higher tier rests on a trial of the running tier in the strategy's own journal. Export the journal just before opening the trial and again after it ends; the export holds the tier and equity rows, not the wallet or positions:

```bash
python3 deploy/hk-worker/azure/worker.py export opt1 && \
  python -m pmarb.pipeline trial-start opt1-t1 opt1 --journal data/live-exports/opt1.json --hours 72 --max-drawdown 15
python3 deploy/hk-worker/azure/worker.py export opt1 && \
  python -m pmarb.pipeline trial-score opt1-t1 --journal data/live-exports/opt1.json
python -m pmarb.pipeline approve opt1-t1 --capital 250 --loss-limit 40       # the owner's decision
python3 deploy/hk-worker/azure/worker.py stop opt1
python3 deploy/hk-worker/azure/worker.py activate opt1 opt1-t1 --capital 250 --loss-limit 40
python3 deploy/hk-worker/azure/worker.py start opt1
```

`activate` refuses while the strategy runs. For a higher tier it uploads nothing: the worker reads its own journal, checks that those rows are the ones whose digest the registry's report recorded, assesses them again, and carries the book's cash and positions into the new tier, topping its allocation up to the new capital from the wallet's unallocated cash.

## US worker: Azure North Central US

A second VM trades nothing yet. It is the execution host for [Polymarket US](https://docs.polymarket.us) (`api.polymarket.us`), the US exchange, which is separate from polymarket.com: it has its own markets, its own account with identity verification, and API keys instead of a wallet. `polytrading-us-worker` runs in resource group `polytrading-us-ncus` (Azure North Central US, Chicago). It is a `Standard_B2pts_v2` Arm VM, the same size as the Hong Kong worker, about $6 a month plus its static IP and disk, with Ubuntu 24.04. Polymarket US's API sits behind Cloudflare and answers from Northern Virginia: an uncached request takes about 11 ms after the TLS handshake from Azure East US and about 30 ms from North Central US (2026-12-11). East US and East US 2 offer this subscription no B-series, and their smallest Arm size, `Standard_D1pls_v7`, costs about $32 a month, so the worker moved to the nearest US region that has one. A strategy that needs the 20 ms back can be rebuilt in East US at that size (`SIZE=Standard_D1pls_v7`, with the region changed in `provision.sh`). SSH is allowed from one operator IP only. It has its own SSH key (`~/.ssh/polytrading_us_azure`) and pinned host keys (`~/.ssh/polytrading_us_known_hosts`).

```bash
WORKER=us deploy/hk-worker/azure/provision.sh                 # create the VM (re-runnable)
python3 deploy/hk-worker/azure/worker.py --worker us pin
python3 deploy/hk-worker/azure/worker.py --worker us allow-my-ip
python3 deploy/hk-worker/azure/worker.py --worker us deploy   # ship committed HEAD; starts no monitor
python3 deploy/hk-worker/azure/worker.py --worker us install-key
python3 deploy/hk-worker/azure/worker.py --worker us status   # the key, and the account's balances read from the VM
```

The owner makes the API key at polymarket.us/developer, which shows the secret once, and pastes its key ID and secret into the operator machine's `.env` (ignored by Git) as `POLYMARKET_US_KEY_ID` and `POLYMARKET_US_SECRET_KEY`. `install-key` checks their format, installs them as `/etc/polytrading/polymarket-us.env` (root, 0600) without printing them, and runs `pmarb.polymarket_us check` on the VM as the `polytrading` user. The check signs a read of `/v1/account/balances` with the key (Ed25519, over the millisecond timestamp, the method and the path) and prints the cash balance and buying power. Anyone with the key can trade the account. Revoke it at polymarket.us/developer if it may have leaked.

The key was installed on 2026-12-07, and its first authenticated request, made from the VM, read the account's balances. On 2026-12-09 the VM was deleted by mistake, while nothing in the repository yet said what it was for, and rebuilt the same day with these commands from the same SSH key and the same API key; the check passed from its new address. On 2026-12-11 it was rebuilt in North Central US the same way, to cut its cost. It is kept for trading price differences between polymarket.com and Polymarket US on the same events (idea 35 in [`research/IDEAS.md`](../research/IDEAS.md)), so do not remove it because it trades nothing yet.

What the US worker does not have yet:

- **A portal heartbeat.** The portal accepts one worker's heartbeat (`PORTAL_WORKER_ID`, `PORTAL_WORKER_TOKEN`), the Hong Kong worker's, so the US worker runs no monitor. It must not reuse the Hong Kong worker's ID or token.
- **A live runner.** `pmarb.live_options` trades polymarket.com's CLOB through its SDK. Polymarket US has different markets and order types, and its own API, so a strategy needs a broker for it, and evidence from Polymarket US markets, before it can be activated there. `worker.py --worker us` refuses `activate`, `start` and the other live commands.
