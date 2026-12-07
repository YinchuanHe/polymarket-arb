"""Set up a Polymarket session key for the Hong Kong worker. Never prints key material.

    python deploy/hk-worker/azure/session_key.py generate           # create the key on the VM; prints its address
    python deploy/hk-worker/azure/session_key.py authorize ADDRESS  # read-only preview from this machine
    python deploy/hk-worker/azure/session_key.py authorize ADDRESS --apply
    python deploy/hk-worker/azure/session_key.py install            # copy relayer key and wallet address to the VM
    python deploy/hk-worker/azure/session_key.py check              # read-only check from the VM

Add --strategy ID to any command to work on that live strategy's own wallet, /etc/polytrading/live-ID.env.
Without it the commands use /etc/polytrading/live.env, which holds a key not yet given to a strategy
(`worker.py assign-wallet ID` gives it to one).

The session key's private half is created on the VM and stays in its env file (root, 0600).
`authorize` and `install` read ~/.config/polytrading/live.env on this machine (chmod 600):
POLYMARKET_OWNER_PRIVATE_KEY (authorize only; delete it afterwards), POLYMARKET_RELAYER_API_KEY,
POLYMARKET_RELAYER_API_KEY_ADDRESS and optionally POLYMARKET_WALLET_ADDRESS. Run `authorize` with the repo's .venv.
"""
from __future__ import annotations

import base64
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from worker import ssh  # noqa: E402

LOCAL = Path.home() / ".config/polytrading/live.env"
SCOPES = ["CLOB"]
VENV = "sudo /opt/polytrading/.venv/bin/python -I -"

GENERATE = r'''
import os, sys
from pathlib import Path
from eth_account import Account
p = Path("/etc/polytrading/live.env")
if p.exists():
    for line in p.read_text().splitlines():
        if line.startswith("POLYMARKET_PRIVATE_KEY="):
            print(Account.from_key(line.split("=", 1)[1]).address); sys.exit()
    raise SystemExit("live.env exists without a session key; not touching it")
acct = Account.create(); key = acct.key.hex(); key = key if key.startswith("0x") else "0x" + key
fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); os.write(fd, f"POLYMARKET_PRIVATE_KEY={key}\n".encode()); os.close(fd)
print(acct.address)
'''

INSTALL = r'''
import os, sys
from pathlib import Path
p = Path("/etc/polytrading/live.env")
keep = {"POLYMARKET_RELAYER_API_KEY", "POLYMARKET_RELAYER_API_KEY_ADDRESS", "POLYMARKET_WALLET_ADDRESS"}
lines = [l for l in p.read_text().splitlines() if l.split("=", 1)[0] not in keep]
new = [l.strip() for l in sys.stdin if l.split("=", 1)[0] in keep]
if len(new) != 3: raise SystemExit("expected relayer key, relayer address and wallet address")
tmp = p.with_suffix(".tmp"); fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
os.write(fd, ("\n".join(lines + new) + "\n").encode()); os.close(fd); os.replace(tmp, p)
print("live.env now has:", [l.split("=", 1)[0] for l in p.read_text().splitlines()])
'''

CHECK = r'''
from pathlib import Path
from polymarket import RelayerApiKey, SecureClient
env = dict(l.split("=", 1) for l in Path("/etc/polytrading/live.env").read_text().splitlines() if "=" in l)
c = SecureClient.create(private_key=env["POLYMARKET_PRIVATE_KEY"], wallet=env["POLYMARKET_WALLET_ADDRESS"],
                        api_key=RelayerApiKey(key=env["POLYMARKET_RELAYER_API_KEY"], address=env["POLYMARKET_RELAYER_API_KEY_ADDRESS"]))
try:
    print("signer:", c.signer, c._ctx.signer_type); print("wallet:", c.wallet, c.wallet_type)
    print("cash: %.2f USDC" % (c.get_balance_allowance(asset_type="COLLATERAL").balance / 1e6))
    print("closed-only:", c.get_closed_only_mode())
    print("open orders:", next(c.list_wallet_open_orders().iter_items(), None) is not None)
finally:
    c.close()
'''


def local_env() -> dict[str, str]:
    if LOCAL.stat().st_mode & 0o077:
        raise SystemExit(f"{LOCAL} is readable by other users; chmod 600 it first.")
    values = {}
    for line in LOCAL.read_text().splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, _, v = s.partition("=")
            if v.strip():
                values[k.strip()] = v.strip()
    return values


def authorize(session: str, apply: bool) -> None:
    from polymarket import RelayerApiKey, SecureClient
    from polymarket._internal.actions.relayer.deployed import fetch_deployed_sync
    from polymarket.clients.secure import _relayer_transaction_type_for_wallet

    env = local_env()
    # _create skips the SDK's automatic Deposit Wallet deployment; deployment is checked explicitly instead.
    client = SecureClient._create(private_key=env["POLYMARKET_OWNER_PRIVATE_KEY"], wallet=env.get("POLYMARKET_WALLET_ADDRESS"),
                                  api_key=RelayerApiKey(key=env["POLYMARKET_RELAYER_API_KEY"],
                                                        address=env["POLYMARKET_RELAYER_API_KEY_ADDRESS"]))
    try:
        print(f"Deposit Wallet: {client.wallet} ({client.wallet_type}, signer {client._ctx.signer_type})")
        if client.wallet_type != "DEPOSIT_WALLET" or client._ctx.signer_type != "OWNER":
            raise SystemExit("The owner key does not own this Deposit Wallet. Nothing was submitted.")
        if not fetch_deployed_sync(client._ctx.relayer, address=str(client.wallet),
                                   type=_relayer_transaction_type_for_wallet(client.wallet_type)):
            raise SystemExit("This Deposit Wallet is not deployed. Nothing was submitted.")
        print(f"Cash: {client.get_balance_allowance(asset_type='COLLATERAL').balance / 1e6:.2f} USDC")
        active = client.fetch_session_keys()
        print("Active session keys:", [(k.address, list(k.scopes), k.valid_until.date().isoformat()) for k in active] or "none")
        if any(k.address.lower() == session.lower() for k in active):
            print("Already authorized.")
        elif apply:
            k = client.authorize_session_key(address=session, scopes=SCOPES).session_key
            print(f"Authorized {k.address} with {list(k.scopes)} until {k.valid_until.isoformat()}")
        else:
            print(f"Preview only. Add --apply to authorize {session} with {SCOPES}.")
    finally:
        client.close()


def install() -> None:
    env = local_env()
    wallet = env.get("POLYMARKET_WALLET_ADDRESS")
    if not wallet:
        raise SystemExit("Set POLYMARKET_WALLET_ADDRESS (shown by `authorize`) in the local live.env first.")
    body = "".join(f"{k}={env[k]}\n" for k in ("POLYMARKET_RELAYER_API_KEY", "POLYMARKET_RELAYER_API_KEY_ADDRESS"))
    body += f"POLYMARKET_WALLET_ADDRESS={wallet}\n"
    # The script travels as an argument (it holds no secrets); stdin carries only the values.
    script = base64.b64encode(INSTALL.encode()).decode()
    ssh(f"sudo /opt/polytrading/.venv/bin/python -I -c 'import base64; exec(base64.b64decode(\"{script}\"))'",
        input=body, text=True)


if __name__ == "__main__":
    args = sys.argv[1:]
    target = "/etc/polytrading/live.env"
    if "--strategy" in args:
        at = args.index("--strategy")
        strategy = args[at + 1] if at + 1 < len(args) else ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", strategy):
            raise SystemExit("--strategy needs a registry record id")
        target = f"/etc/polytrading/live-{strategy}.env"
        del args[at:at + 2]
    GENERATE, INSTALL, CHECK = (s.replace("/etc/polytrading/live.env", target) for s in (GENERATE, INSTALL, CHECK))
    if args[:1] == ["generate"]:
        ssh(VENV, input=GENERATE, text=True)
    elif args[:1] == ["authorize"] and len(args) >= 2:
        authorize(args[1], "--apply" in args)
    elif args[:1] == ["install"]:
        install()
    elif args[:1] == ["check"]:
        ssh(VENV, input=CHECK, text=True)
    else:
        raise SystemExit(__doc__)
