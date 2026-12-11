"""Manage the worker VMs on Azure from an operator machine: the Hong Kong worker, and with --worker us the US worker.

    python deploy/hk-worker/azure/worker.py allow-my-ip     # point the SSH rule at this machine's current IP
    python deploy/hk-worker/azure/worker.py pin             # pin the VM's host keys, read through Azure's control plane
    python deploy/hk-worker/azure/worker.py deploy          # ship committed HEAD, install, (re)start the monitor
    python deploy/hk-worker/azure/worker.py status          # services, eligibility and the registry as the VM reads it
    python deploy/hk-worker/azure/worker.py registry-key    # once: the VM's deploy key for the registry branch
    python deploy/hk-worker/azure/worker.py trust-passkey   # install the passkey the owner registered on the portal

The portal is how the owner runs the pipeline: each promote, resume or new trial is signed with the owner's passkey
in the browser, relayed by the portal and checked and carried out on the VM by pmarb/operate.py, which also scores
trials when they end. trust-passkey installs the passkey after showing its fingerprint, which the portal shows too.
The commands below do the same by hand over SSH.

Live strategies, each with its own unit (polytrading-live@ID), sharing one wallet (/etc/polytrading/live.env):

    python deploy/hk-worker/azure/worker.py activate ID TRIAL --capital USD --loss-limit USD [--manual]
    python deploy/hk-worker/azure/worker.py start ID                     # start real-money trading (asks first)
    python deploy/hk-worker/azure/worker.py stop ID
    python deploy/hk-worker/azure/worker.py export ID                    # the journal's tier and equity, for a live trial
    python deploy/hk-worker/azure/worker.py pause ID                     # stop new orders, keep positions
    python deploy/hk-worker/azure/worker.py resume ID                    # the only way to undo a pause, the portal's included

`activate` runs `pmarb.live_options activate` on the VM with the shared wallet. Restating the capital and loss
limit there is the confirmation an approval in the public registry needs before it allocates a tier's capital
from the wallet's unallocated cash. For a first tier
it uploads the paper trial's evidence from data/trials/TRIAL/ (written by `pipeline trial-score`); a higher tier is
checked against the strategy's own journal on the VM, so stop the strategy first. It does not
start trading. `export` writes data/live-exports/ID.json for `pipeline trial-start --journal` and `trial-score
--journal`; it carries no wallet or positions. `--manual` confirms an owner's promotion without a trial
(`pipeline promote`), named ID-manual-TIER.

`deploy` writes /etc/polytrading/monitor.env and operator.env (the paper service's status token, for scoring) only
when they are missing. Set RAILWAY_LINKED_DIR to a directory linked to the polytrading Railway project so the tokens
can be read. It never starts a live strategy.

The US worker (Azure North Central US) holds a Polymarket US API key and has no live runner yet:

    python deploy/hk-worker/azure/worker.py --worker us pin|allow-my-ip|deploy|status
    python deploy/hk-worker/azure/worker.py --worker us install-key   # from .env, or the file POLYMARKET_US_ENV names

`install-key` reads POLYMARKET_US_KEY_ID and POLYMARKET_US_SECRET_KEY, installs them as
/etc/polytrading/polymarket-us.env (root, 0600) without printing them, and reads the account's balances from the VM.
Its `deploy` starts no monitor: the portal takes one worker's heartbeat, the Hong Kong worker's.
"""
from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

WORKERS = {"hk": ("polytrading-hk", "polytrading-hk-worker"), "us": ("polytrading-us-ncus", "polytrading-us-worker")}
WORKER = "hk"
RG, VM, NSG, IP = "polytrading-hk", "polytrading-hk-worker", "polytrading-hk-worker-nsg", "polytrading-hk-worker-ip"
KEY = Path.home() / ".ssh/polytrading_hk_azure"
KNOWN_HOSTS = Path.home() / ".ssh/polytrading_hk_known_hosts"
US_KEY = "/etc/polytrading/polymarket-us.env"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
REPO = Path(__file__).resolve().parents[3]
BUNDLE = ["pmarb", "portal", "deploy/hk-worker", "requirements.txt", "requirements-live.txt"]
PORTAL = "https://pipeline-portal-production.up.railway.app"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")  # registry record and trial ids
PYTHON = "/opt/polytrading/.venv/bin/python"


def use(worker: str) -> None:
    global WORKER, RG, VM, NSG, IP, KEY, KNOWN_HOSTS
    if worker not in WORKERS:
        raise SystemExit(f"--worker must be one of {', '.join(WORKERS)}")
    WORKER, (RG, VM) = worker, WORKERS[worker]
    NSG, IP = f"{VM}-nsg", f"{VM}-ip"
    KEY, KNOWN_HOSTS = Path.home() / f".ssh/polytrading_{worker}_azure", Path.home() / f".ssh/polytrading_{worker}_known_hosts"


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


def railway(service: str) -> dict:
    linked = os.environ.get("RAILWAY_LINKED_DIR")
    if not linked:
        raise SystemExit(f"set RAILWAY_LINKED_DIR to read the {service} service's variables from Railway.")
    out = subprocess.run(["railway", "variable", "list", "--service", service, "--environment", "production", "--json"],
                         cwd=linked, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def worker_token() -> str:
    token = railway("portal")["PORTAL_WORKER_TOKEN"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise SystemExit("PORTAL_WORKER_TOKEN has an unexpected format.")
    return token


def install_secret(path: str, text: str) -> None:
    ssh('set -e; umask 077; f=$(mktemp); trap \'rm -f "$f"\' EXIT; cat > "$f"; '
        f'sudo install -o root -g root -m 0600 "$f" {path}', input=text, text=True)


def missing(path: str) -> bool:
    return ssh(f"sudo test -f {path} && echo yes || echo no", capture_output=True, text=True).stdout.strip() == "no"


def operator_env() -> str:
    paper = railway("paper-trials")
    domain, token = paper["RAILWAY_PUBLIC_DOMAIN"], paper["STATUS_TOKEN"]
    if not re.fullmatch(r"[a-z0-9.-]+", domain) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise SystemExit("paper-trials has an unexpected domain or STATUS_TOKEN.")
    return f"STATUS_URL=https://{domain}\nSTATUS_TOKEN={token}\n"


def deploy() -> None:
    head = subprocess.check_output(["git", "-C", str(REPO), "rev-parse", "HEAD"], text=True).strip()
    archive = subprocess.check_output(["git", "-C", str(REPO), "archive", "--format=tar.gz", "HEAD", *BUNDLE])
    ssh("umask 077; cat > /tmp/polytrading-worker-source.tar.gz", input=archive)
    ssh(f"WORKER={WORKER} bash -s", input=(REPO / "deploy/hk-worker/bootstrap.sh").read_bytes())
    if WORKER == "us":
        ssh(f"echo {head} | sudo tee /opt/polytrading/DEPLOYED_COMMIT >/dev/null")
        print(f"Deployed {head[:12]}. No monitor runs on the US worker; no live strategy was started.")
        return status()
    if missing("/etc/polytrading/monitor.env"):
        install_secret("/etc/polytrading/monitor.env", "\n".join((
            "PMARB_EXECUTION_COUNTRY=HK", "PORTAL_WORKER_ID=hk-options", f"PORTAL_MONITOR_URL={PORTAL}",
            f"PORTAL_WORKER_TOKEN={worker_token()}", "")))
    if missing("/etc/polytrading/operator.env"):
        install_secret("/etc/polytrading/operator.env", operator_env())
    ssh(f"echo {head} | sudo tee /opt/polytrading/DEPLOYED_COMMIT >/dev/null; "
        "sudo systemctl enable --now polytrading-monitor.service; sudo systemctl restart polytrading-monitor.service; "
        # a running strategy starts again after a reboot, as one started from now on does
        "for unit in $(systemctl list-units 'polytrading-live@*' --state=active --no-legend --plain | cut -d' ' -f1); "
        'do sudo systemctl enable "$unit" 2>/dev/null; done')
    print(f"Deployed {head[:12]}. Monitor restarted; no live strategy was started.")
    status()


def status() -> None:
    if WORKER == "us":
        ssh('echo "commit: $(cat /opt/polytrading/DEPLOYED_COMMIT 2>/dev/null || echo unknown)"; '
            f'echo "Polymarket US key: $(sudo test -f {US_KEY} && echo installed || echo missing)"')
        return us_check()
    ssh('echo "commit: $(cat /opt/polytrading/DEPLOYED_COMMIT 2>/dev/null || echo unknown)"; '
        'echo "monitor: $(systemctl is-active polytrading-monitor.service)"; '
        'echo "live strategies:"; systemctl list-units "polytrading-live@*" --all --no-legend --plain | sed "s/^/  /"; '
        'echo "wallet: $(sudo test -f /etc/polytrading/live.env && echo live.env || echo missing)"; '
        f'cd /opt/polytrading && sudo -u polytrading env PMARB_EXECUTION_COUNTRY=HK {PYTHON} -m pmarb.worker_monitor preflight; '
        f'sudo -u polytrading {PYTHON} -m pmarb.registry list')


def us_check() -> None:
    """Read the account's balances from the VM with the installed key, as the polytrading user."""
    try:
        ssh(f"sudo test -f {US_KEY} || {{ echo 'no key: run install-key'; exit 1; }}; "
            f"sudo systemd-run --quiet --pipe --wait --collect --unit=polytrading-us-check -p User=polytrading "
            f"-p WorkingDirectory=/opt/polytrading -p EnvironmentFile={US_KEY} {PYTHON} -m pmarb.polymarket_us check")
    except subprocess.CalledProcessError:
        raise SystemExit("The Polymarket US check did not pass.") from None


def install_key() -> None:
    """Install the Polymarket US API key from a local env file on the VM, root-only, without printing it."""
    path = Path(os.environ.get("POLYMARKET_US_ENV") or REPO / ".env")
    values = {}
    for line in path.read_text().splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and not name.startswith("#"):
            values[name.strip()] = value.strip().strip("\"'")
    key_id, secret = values.get("POLYMARKET_US_KEY_ID", ""), values.get("POLYMARKET_US_SECRET_KEY", "")
    if not UUID.fullmatch(key_id):
        raise SystemExit(f"POLYMARKET_US_KEY_ID in {path} is not a UUID.")
    try:
        size = len(base64.b64decode(secret, validate=True))
    except ValueError:
        size = 0
    if size not in (32, 64):
        raise SystemExit(f"POLYMARKET_US_SECRET_KEY in {path} is not a base64 Ed25519 key.")
    install_secret(US_KEY, f"POLYMARKET_US_KEY_ID={key_id}\nPOLYMARKET_US_SECRET_KEY={secret}\n")
    print(f"Installed key {key_id[:8]}… as {US_KEY}. Reading the account from the VM:", flush=True)
    us_check()


def registry_key() -> None:
    """Give the VM a deploy key that can push the registry branch, so the operator helper can record what the owner
    signs. The private key is made on the VM and never leaves it; GitHub's host keys come from its API."""
    known = subprocess.run(["gh", "api", "meta", "--jq", ".ssh_keys[]"], capture_output=True, text=True, check=True).stdout
    lines = "".join(f"github.com {key}\n" for key in known.split("\n") if re.fullmatch(r"(ssh-ed25519|ecdsa-sha2-nistp256|ssh-rsa) \S+", key))
    if not lines:
        raise SystemExit("GitHub's API returned no SSH host keys.")
    ssh('set -e; f=$(mktemp); trap \'rm -f "$f"\' EXIT; cat > "$f"; '
        'sudo install -o root -g root -m 0644 "$f" /etc/polytrading/github_known_hosts', input=lines, text=True)
    key = "/etc/polytrading/registry_deploy_key"
    public = ssh(f"sudo test -f {key} || sudo ssh-keygen -q -t ed25519 -N '' -C polytrading-hk-registry -f {key}; "
                 f"sudo cat {key}.pub", capture_output=True, text=True).stdout.split()
    repo = "YinchuanHe/polymarket-arb"
    listed = subprocess.run(["gh", "repo", "deploy-key", "list", "-R", repo, "--json", "key"],
                            capture_output=True, text=True, check=True).stdout
    if not any(item["key"].split()[:2] == public[:2] for item in json.loads(listed or "[]")):  # nothing when it has none
        subprocess.run(["gh", "repo", "deploy-key", "add", "-", "-R", repo, "--allow-write",
                        "--title", "polytrading-hk-worker registry"], input=" ".join(public[:2]), text=True, check=True)
    ssh(f"sudo env GIT_SSH_COMMAND='ssh -i {key} -o IdentitiesOnly=yes -o BatchMode=yes "
        f"-o UserKnownHostsFile=/etc/polytrading/github_known_hosts -o StrictHostKeyChecking=yes' "
        f"git ls-remote git@github.com:{repo}.git refs/heads/registry")
    print("The VM's deploy key reads the registry branch.")


def trust_passkey() -> None:
    """Install the passkey the owner registered on the portal, so the operator helper accepts what it signs."""
    password = railway("portal")["PORTAL_PASSWORD"]
    request = urllib.request.Request(PORTAL + "/api/operator", headers={
        "Authorization": "Basic " + base64.b64encode(f"operator:{password}".encode()).decode()})
    with urllib.request.urlopen(request, timeout=30) as response:
        registered = json.loads(response.read()).get("registered")
    if not registered:
        raise SystemExit("No passkey is registered on the portal. Use Set up passkey there first.")
    key = base64.urlsafe_b64decode(registered["public_key"] + "=" * (-len(registered["public_key"]) % 4))
    if len(key) != 91 or not key.startswith(bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")):
        raise SystemExit("The registered passkey is not a P-256 key.")
    mark = hashlib.sha256(key).hexdigest()[:16]
    stamp = time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(registered["registered_at"]))
    print(f"Passkey {mark}, registered on the portal at {stamp}.")
    if input("Type its fingerprint to trust it: ").strip() != mark:
        raise SystemExit("Not installed.")
    host = urlsplit(PORTAL).hostname
    trusted = {"credential_id": registered["credential_id"], "public_key": registered["public_key"], "rp_id": host,
               "origin": PORTAL, "installed_at": int(time.time())}
    ssh('set -e; f=$(mktemp); trap \'rm -f "$f"\' EXIT; cat > "$f"; '  # checked with the worker's own code first
        f'(cd /opt/polytrading && {PYTHON} -c "import json; from pmarb.passkey import load_key; '
        'load_key(json.load(open(\'$f\'))[\'public_key\'])"); '
        'sudo install -o root -g root -m 0644 "$f" /var/lib/polytrading-operator/passkey.json',
        input=json.dumps(trusted), text=True)
    print(f"Installed. The worker accepts actions signed with passkey {mark}.")


def strategy_id(value: str) -> str:
    if not NAME.fullmatch(value):
        raise SystemExit(f"{value!r} is not a registry id")
    return value


def activate(strategy: str, trial: str, capital: float, loss_limit: float, manual: bool = False) -> None:
    folder = REPO / "data" / "trials" / trial
    # pipeline trial-score saves status.json only for a paper trial, whose evidence a first tier rests on.
    # A higher tier's trial is checked against the strategy's own journal on the VM.
    paper = not manual and (folder / "status.json").is_file()
    if paper and not (folder / "equity.jsonl").is_file():
        raise SystemExit(f"{folder} has no equity evidence; run `python -m pmarb.pipeline trial-score {trial}` first")
    ssh(f"set -e; sudo test -f /etc/polytrading/live.env || "
        f"{{ echo 'no wallet: /etc/polytrading/live.env is missing'; exit 1; }}; "
        f"if systemctl is-active --quiet polytrading-live@{strategy}.service; then "
        f"echo '{strategy} is running; stop it before activating a tier'; exit 1; fi")
    flag = ""
    if paper:
        names = [n for n in ("equity.jsonl", "status.json", "fills.jsonl") if (folder / n).is_file()]
        bundle = subprocess.check_output(["tar", "-czf", "-", "-C", str(folder), *names])
        evidence = f"/var/lib/polytrading/evidence/{trial}"
        ssh(f"set -e; sudo rm -rf {evidence}; sudo install -d -o polytrading -g polytrading -m 0750 {evidence}; "
            f"sudo -u polytrading tar -xzf - -C {evidence}", input=bundle)
        flag = f" --evidence {evidence}"
    ssh(f"sudo systemd-run --quiet --pipe --wait --collect --unit=polytrading-activate-{strategy} "
        f"-p User=polytrading -p WorkingDirectory=/opt/polytrading -p EnvironmentFile=/etc/polytrading/live.env "
        f"-E PMARB_EXECUTION_COUNTRY=HK -E PMARB_LIVE=yes {PYTHON} -m pmarb.live_options --root /var/lib/polytrading/live "
        f"activate {strategy} {trial} --capital {capital!r} --loss-limit {loss_limit!r}{flag}{' --manual' if manual else ''}")
    print(f"Activated. Trading starts only with: python3 deploy/hk-worker/azure/worker.py start {strategy}")


def pause(strategy: str) -> None:
    directory = f"/var/lib/polytrading/live/{strategy}"
    write = f"import time; from pathlib import Path; from pmarb.live_options import write_pause; " \
            f"write_pause(Path('{directory}/PAUSE'), 'operator', int(time.time()))"
    ssh(f"set -e; sudo test -f {directory}/options.sqlite || {{ echo 'no live journal for {strategy}'; exit 1; }}; "
        f"if sudo test -e {directory}/PAUSE; then echo '{strategy} is already paused'; exit 0; fi; "
        f"cd /opt/polytrading && sudo -u polytrading {PYTHON} -c \"{write}\"; "
        f"echo '{strategy} paused: it settles what it sent and sends nothing new'")


def resume(strategy: str) -> None:
    directory = f"/var/lib/polytrading/live/{strategy}"
    ssh(f"set -e; if ! sudo test -e {directory}/PAUSE; then echo '{strategy} is not paused'; exit 0; fi; "
        f"sudo -u polytrading cat {directory}/PAUSE; echo; sudo -u polytrading rm -f {directory}/PAUSE; "
        f"echo '{strategy} resumed; it trades again while the registry stages it live'; "
        f"systemctl is-active polytrading-live@{strategy}.service || true")


def export(strategy: str) -> None:
    out = ssh(f"cd /opt/polytrading && sudo -u polytrading {PYTHON} -m pmarb.live_options --root /var/lib/polytrading/live "
              f"export {strategy}", capture_output=True, text=True).stdout
    data = json.loads(out)
    path = REPO / "data" / "live-exports" / f"{strategy}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data) + "\n")
    state, rows = data["state"] or {}, data["equity"]
    latest = rows[-1]["ts"] if rows else None
    print(f"Saved {path}: run {state.get('run')}, tier {(state.get('plan') or {}).get('tier')}, {len(rows)} equity rows, "
          f"latest {data['exported_at'] - latest if latest else '-'} s before the export.")


def start(strategy: str) -> None:
    if input(f"Type {strategy} to start real-money trading of {strategy}: ").strip() != strategy:
        raise SystemExit("Not started.")
    ssh(f"sudo systemctl reset-failed polytrading-live@{strategy}.service 2>/dev/null; "
        f"sudo systemctl enable --now polytrading-live@{strategy}.service; "
        f"systemctl --no-pager status polytrading-live@{strategy}.service | head -5")


def stop(strategy: str) -> None:
    ssh(f"sudo systemctl disable --now polytrading-live@{strategy}.service; "
        f"echo \"{strategy}: $(systemctl is-active polytrading-live@{strategy}.service)\"")


if __name__ == "__main__":
    commands = {"allow-my-ip": allow_my_ip, "pin": pin, "deploy": deploy, "status": status, "registry-key": registry_key,
                "trust-passkey": trust_passkey}
    per_strategy = {"start": start, "stop": stop, "export": export, "pause": pause,
                    "resume": resume}
    args = sys.argv[1:]
    if args[:1] == ["--worker"] and len(args) >= 2:
        use(args[1])
        args = args[2:]
    if WORKER == "us":  # no live runner trades Polymarket US yet
        commands = {name: commands[name] for name in ("allow-my-ip", "pin", "deploy", "status")} | {"install-key": install_key}
        per_strategy = {}
        args = [] if args[:1] == ["activate"] else args
    try:
        if len(args) == 1 and args[0] in commands:
            commands[args[0]]()
        elif len(args) == 2 and args[0] in per_strategy:
            per_strategy[args[0]](strategy_id(args[1]))
        elif (len(args) in (7, 8) and args[0] == "activate" and args[3] == "--capital" and args[5] == "--loss-limit"
              and args[7:] in ([], ["--manual"])):
            activate(strategy_id(args[1]), strategy_id(args[2]), float(args[4]), float(args[6]), args[7:] == ["--manual"])
        else:
            raise SystemExit(__doc__)
    except subprocess.CalledProcessError as error:
        raise SystemExit(f"{' '.join(map(str, error.cmd[:3]))}... exited {error.returncode}") from None
