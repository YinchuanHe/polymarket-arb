"""Check that the owner's passkey signed an operator action (a WebAuthn assertion, ES256).

The portal's page signs the exact text of an action: the WebAuthn challenge is the SHA-256 of that text. The
worker holds the passkey's public key, installed over SSH (deploy/hk-worker/azure/worker.py trust-passkey), so
neither the portal nor anyone with its password can make an action the worker accepts.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS

B64URL = re.compile(r"[A-Za-z0-9_-]+")
PRESENT, VERIFIED = 0x01, 0x04  # authenticator data flags: user present, user verified


def decode(value: str, limit: int = 4096) -> bytes:
    if not isinstance(value, str) or not 0 < len(value) <= limit or not B64URL.fullmatch(value):
        raise ValueError("expected base64url text")
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def fingerprint(public_key: str) -> str:
    """A short name for a public key, shown on the portal and by trust-passkey so the two can be compared."""
    return hashlib.sha256(decode(public_key)).hexdigest()[:16]


def load_key(public_key: str) -> ECC.EccKey:
    key = ECC.import_key(decode(public_key))
    if key.curve != "NIST P-256" or key.has_private():
        raise ValueError("the passkey must be a P-256 public key")
    return key


def verify(passkey: dict, text: str, assertion: dict) -> None:
    """Raise ValueError unless assertion is the passkey's signature of text, made on the portal with the user verified."""
    if not isinstance(assertion, dict) or set(assertion) != {"credential_id", "authenticator_data", "client_data", "signature"}:
        raise ValueError("the signature is incomplete")
    if assertion["credential_id"] != passkey["credential_id"]:
        raise ValueError("signed with a passkey this worker does not trust")
    client_bytes = decode(assertion["client_data"])
    client = json.loads(client_bytes)
    if not isinstance(client, dict) or client.get("type") != "webauthn.get":
        raise ValueError("not a WebAuthn signature")
    if client.get("challenge") != encode(hashlib.sha256(text.encode()).digest()):
        raise ValueError("the signature is for a different action")
    if client.get("origin") != passkey["origin"] or client.get("crossOrigin"):
        raise ValueError("signed on a page other than the portal")
    authenticator = decode(assertion["authenticator_data"])
    if len(authenticator) < 37 or authenticator[:32] != hashlib.sha256(passkey["rp_id"].encode()).digest():
        raise ValueError("signed for another site")
    if authenticator[32] & (PRESENT | VERIFIED) != PRESENT | VERIFIED:
        raise ValueError("the passkey did not verify the owner")
    signed = SHA256.new(authenticator + hashlib.sha256(client_bytes).digest())
    try:
        DSS.new(load_key(passkey["public_key"]), "fips-186-3", encoding="der").verify(signed, decode(assertion["signature"]))
    except ValueError:
        raise ValueError("the signature does not match the trusted passkey") from None
