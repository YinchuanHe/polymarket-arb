# Direct Hong Kong order worker

Railway hosts the portal and the paper runners. A separate machine in Hong Kong can run the options worker over its own direct connection once Polymarket confirms it is eligible. The portal receives health and journal summaries over HTTPS. Its browser interface is read-only, and the worker's wallet credentials and SQLite journal stay on the execution host.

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

`deploy` ships the committed `HEAD` with `git archive`, runs [bootstrap.sh](../deploy/hk-worker/bootstrap.sh), installs both requirement files, records the commit in `/opt/polytrading/DEPLOYED_COMMIT` and restarts the monitor. It writes `monitor.env` only when it is missing and never enables or starts the live service.

### Session key

The live service signs with a Polymarket session key rather than the wallet owner's key. The key is generated on the VM and its private half stays in `/etc/polytrading/live.env` (root, 0600). The owner key is used once on the operator machine to authorize it.

```bash
python3 deploy/hk-worker/azure/session_key.py generate             # prints the new key's address
.venv/bin/python deploy/hk-worker/azure/session_key.py authorize <address> [--apply]
python3 deploy/hk-worker/azure/session_key.py install              # relayer key and wallet address to the VM
.venv/bin/python deploy/hk-worker/azure/session_key.py check       # read-only check from the VM
```

The current key was authorized on the dedicated Deposit Wallet on 2026-12-05 with scope `CLOB`, valid until 2027-06-03. `session_key.py check` prints both addresses. Revoke the key on Polymarket's Session keys page. The on-chain authorization carries only the address and expiry; the scope is sent to Polymarket's relayer. Whether the key can make wallet transactions other than trades, including redemptions or transfers, has not been verified, so keep the wallet funded only to the approved tier.

On 2026-12-05 a manual round trip through `OptionsSdkBroker` from the VM confirmed eligibility, signing, fill-and-kill handling and settlement: 5.285715 shares bought at 0.280 and 5.28 sold at 0.279, net cost $0.03. These orders are not in the live journal.

## Activate live execution

Follow the [live activation instructions](../README.md#live-options-execution) after the operator approves a qualifying trial at the intended tier. Keep `PMARB_EXECUTION_COUNTRY=HK` on the execution host. Keep wallet credentials in the execution host's protected environment, separate from `monitor.env`. The example live unit checks eligibility at startup. Start it explicitly after activation, using the same journal directory as the activation command. The monitoring service does not sign or submit orders.
