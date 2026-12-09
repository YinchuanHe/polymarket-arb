#!/usr/bin/env bash
# Install or update the worker on an Ubuntu host from /tmp/polytrading-worker-source.tar.gz.
# Installs the monitor unit and the operator helper, which acts only on the owner's passkey-signed actions.
# The live unit template is installed but no instance is enabled or started here.
set -euo pipefail

export DEBIAN_FRONTEND=noninteractive
sudo apt-get -o DPkg::Lock::Timeout=120 update -qq
sudo apt-get -o DPkg::Lock::Timeout=120 install -y -qq python3-venv ca-certificates git openssh-client
if ! id polytrading >/dev/null 2>&1; then
    sudo useradd --system --home-dir /var/lib/polytrading --shell /usr/sbin/nologin polytrading
fi
sudo install -d -m 0755 /opt/polytrading
sudo install -d -m 0750 /etc/polytrading
sudo install -d -o polytrading -g polytrading -m 0750 /var/lib/polytrading /var/lib/polytrading/live /var/lib/polytrading/evidence
sudo install -d -m 0755 /var/lib/polytrading-operator
sudo install -d -m 0700 /var/lib/polytrading-operator/private
sudo tar -xzf /tmp/polytrading-worker-source.tar.gz --no-same-owner -C /opt/polytrading
rm -f /tmp/polytrading-worker-source.tar.gz
[ -x /opt/polytrading/.venv/bin/python ] || sudo python3 -m venv /opt/polytrading/.venv
sudo /opt/polytrading/.venv/bin/python -m pip install --quiet -r /opt/polytrading/requirements.txt -r /opt/polytrading/requirements-live.txt
sudo install -m 0644 /opt/polytrading/deploy/hk-worker/polytrading-monitor.service /etc/systemd/system/polytrading-monitor.service
sudo install -m 0644 /opt/polytrading/deploy/hk-worker/polytrading-live@.service /etc/systemd/system/polytrading-live@.service
# The single live unit of the first layout was never enabled; one wallet per strategy replaces it.
# is-enabled succeeds for a "static" unit, so compare its answer rather than its exit status.
if [ "$(systemctl is-enabled polytrading-live.service 2>/dev/null || true)" != "enabled" ] \
        && ! systemctl is-active --quiet polytrading-live.service; then
    sudo rm -f /etc/systemd/system/polytrading-live.service
fi
sudo install -m 0755 /opt/polytrading/deploy/hk-worker/polytrading-operate /usr/local/sbin/polytrading-operate
sudo visudo -cqf /opt/polytrading/deploy/hk-worker/sudoers-polytrading-operate
sudo install -m 0440 /opt/polytrading/deploy/hk-worker/sudoers-polytrading-operate /etc/sudoers.d/polytrading-operate
sudo systemctl daemon-reload
# The US worker trades Polymarket US, not polymarket.com; its key check is worker.py --worker us status.
if [ "${WORKER:-hk}" = hk ]; then
    echo "Preflight from the instance:"
    sudo -u polytrading bash -c 'cd /opt/polytrading && env PMARB_EXECUTION_COUNTRY=HK .venv/bin/python -m pmarb.worker_monitor preflight' || true
fi
