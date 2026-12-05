"""Manage the Hong Kong worker VM on Azure from an operator machine.

    python deploy/hk-worker/azure/worker.py allow-my-ip     # point the SSH rule at this machine's current IP
    python deploy/hk-worker/azure/worker.py pin             # pin the VM's host keys, read through Azure's control plane
    python deploy/hk-worker/azure/worker.py deploy          # ship committed HEAD, install, (re)start the monitor
    python deploy/hk-worker/azure/worker.py status          # service states and eligibility

`deploy` writes /etc/polytrading/monitor.env only when it is missing. Set RAILWAY_LINKED_DIR to a directory linked
to the hong-kong-proxy project so the portal worker token can be read. It never enables or starts the live service.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RG, VM, NSG, IP = "polytrading-hk", "polytrading-hk-worker", "polytrading-hk-worker-nsg", "polytrading-hk-worker-ip"
KEY = Path.home() / ".ssh/polytrading_hk_azure"
KNOWN_HOSTS = Path.home() / ".ssh/polytrading_hk_known_hosts"
REPO = Path(__file__).resolve().parents[3]
BUNDLE = ["pmarb", "portal", "deploy/hk-worker", "requirements.txt", "requirements-live.txt"]
PORTAL = "https://pipeline-portal-production.up.railway.app"


def az(*args: str) -> str:
    return subprocess.check_output(["az", *args, "-o", "tsv"], text=True).strip()


def vm_ip() -> str:
    return str(ipaddress.IPv4Address(az("network", "public-ip", "show", "-g", RG, "-n", IP, "--query", "ipAddress")))


def ssh(*remote: str, **kw) -> subprocess.CompletedProcess:
    base = ["ssh", "-i", str(KEY), "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes",
            "-o", f"UserKnownHostsFile={KNOWN_HOSTS}", "-o", "StrictHostKeyChecking=yes",
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=10", f"polyadmin@{vm_ip()}"]
    return subprocess.run([*base, *remote], check=True, **kw)


def allow_my_ip() -> None:
    mine = subprocess.check_output(["curl", "-4", "--noproxy", "*", "-fsS", "--max-time", "15",
                                    "https://checkip.amazonaws.com"], text=True).strip()
    ipaddress.IPv4Address(mine)
    az("network", "nsg", "rule", "update", "-g", RG, "--nsg-name", NSG, "-n", "ssh-from-admin",
       "--source-address-prefixes", f"{mine}/32")
    print(f"SSH now allowed from {mine} only.")


def pin() -> None:
    ip = vm_ip()
    raw = az("vm", "run-command", "invoke", "-g", RG, "-n", VM, "--command-id", "RunShellScript", "--scripts",
             "cat /etc/ssh/ssh_host_ed25519_key.pub /etc/ssh/ssh_host_ecdsa_key.pub", "--query", "value[0].message")
    keys = [line.split()[:2] for line in raw.splitlines() if re.match(r"^(ssh-ed25519|ecdsa-sha2-nistp256) ", line)]
    if not keys:
        raise SystemExit("Azure returned no host keys.")
    KNOWN_HOSTS.write_text("".join(f"{ip} {kind} {key}\n" for kind, key in keys))
    print(f"Pinned {len(keys)} host keys for {ip} in {KNOWN_HOSTS}.")


def worker_token() -> str:
    linked = os.environ.get("RAILWAY_LINKED_DIR")
    if not linked:
        raise SystemExit("monitor.env is missing on the VM; set RAILWAY_LINKED_DIR to read PORTAL_WORKER_TOKEN.")
    out = subprocess.run(["railway", "variable", "list", "--service", "pipeline-portal", "--json"],
                         cwd=linked, capture_output=True, text=True, check=True).stdout
    token = json.loads(out)["PORTAL_WORKER_TOKEN"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise SystemExit("PORTAL_WORKER_TOKEN has an unexpected format.")
    return token


def deploy() -> None:
    head = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    archive = subprocess.check_output(["git", "-C", str(REPO), "archive", "--format=tar.gz", "HEAD", *BUNDLE])
    ssh("umask 077; cat > /tmp/polytrading-worker-source.tar.gz", input=archive)
    ssh("bash -s", input=(REPO / "deploy/hk-worker/bootstrap.sh").read_bytes())
    has_env = ssh("sudo test -f /etc/polytrading/monitor.env && echo yes || echo no",
                  capture_output=True, text=True).stdout.strip() == "yes"
    if not has_env:
        config = "\n".join(("PMARB_EXECUTION_COUNTRY=HK", "PORTAL_WORKER_ID=hk-options",
                            f"PORTAL_MONITOR_URL={PORTAL}", f"PORTAL_WORKER_TOKEN={worker_token()}", ""))
        ssh('set -e; umask 077; f=$(mktemp); trap \'rm -f "$f"\' EXIT; cat > "$f"; '
            'sudo install -o root -g root -m 0600 "$f" /etc/polytrading/monitor.env', input=config, text=True)
    ssh(f"echo {head} | sudo tee /opt/polytrading/DEPLOYED_COMMIT >/dev/null; "
        "sudo systemctl enable --now polytrading-monitor.service; sudo systemctl restart polytrading-monitor.service")
    print(f"Deployed {head[:12]}. Monitor restarted; the live service was not touched.")
    status()


def status() -> None:
    ssh('echo "commit: $(cat /opt/polytrading/DEPLOYED_COMMIT 2>/dev/null || echo unknown)"; '
        'echo "monitor: $(systemctl is-active polytrading-monitor.service)"; '
        'echo "live: $(systemctl is-active polytrading-live.service)"; '
        'cd /opt/polytrading && sudo -u polytrading env PMARB_EXECUTION_COUNTRY=HK .venv/bin/python -m pmarb.worker_monitor preflight')


if __name__ == "__main__":
    commands = {"allow-my-ip": allow_my_ip, "pin": pin, "deploy": deploy, "status": status}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        raise SystemExit(__doc__)
    try:
        commands[sys.argv[1]]()
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"{' '.join(map(str, error.cmd[:3]))}... exited {error.returncode}") from None
