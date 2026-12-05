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

## Activate live execution

Follow the [live activation instructions](../README.md#live-options-execution) after the operator approves a qualifying trial at the intended tier. Keep `PMARB_EXECUTION_COUNTRY=HK` on the execution host. Keep wallet credentials in the execution host's protected environment, separate from `monitor.env`. The example live unit checks eligibility at startup. Start it explicitly after activation, using the same journal directory as the activation command. The monitoring service does not sign or submit orders.
