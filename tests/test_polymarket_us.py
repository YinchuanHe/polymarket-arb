"""The US worker reads its Polymarket US account with a signed request and never trades."""

import base64

import pytest
import requests
from Crypto.Signature import eddsa

from pmarb.polymarket_us import BALANCES, Key, amount, check, from_env

SEED = bytes(range(32))
PUBLIC = eddsa.import_private_key(SEED).public_key().export_key(format="raw")
KEY_ID = "0b6f1c2e-8f4a-4d6b-9a51-3c2d7e8f9a10"
SECRET = base64.b64encode(SEED + PUBLIC).decode()


class Response:
    def __init__(self, status, body=None, text=""):
        self.status_code, self.body, self.text = status, body, text

    def json(self):
        if self.body is None:
            raise ValueError("no JSON")
        return self.body


class Session:
    def __init__(self, answer):
        self.answer, self.calls, self.trust_env = answer, [], True

    def get(self, url, **kw):
        self.calls.append((url, kw))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_signs_timestamp_method_and_path_without_query():
    headers = Key(KEY_ID, SECRET).headers("get", "/v1/orders/open?limit=5", 1_765_000_000_123)
    assert headers["X-PM-Access-Key"] == KEY_ID and headers["X-PM-Timestamp"] == "1765000000123"
    verifier = eddsa.new(eddsa.import_public_key(PUBLIC), "rfc8032")
    verifier.verify(b"1765000000123GET/v1/orders/open", base64.b64decode(headers["X-PM-Signature"]))


def test_accepts_a_bare_seed_and_refuses_malformed_keys():
    assert Key(KEY_ID, base64.b64encode(SEED).decode()).public == PUBLIC
    with pytest.raises(ValueError, match="UUID"):
        Key("not-a-uuid", SECRET)
    with pytest.raises(ValueError, match="base64"):
        Key(KEY_ID, "not base64!")
    with pytest.raises(ValueError, match="32- or 64-byte"):
        Key(KEY_ID, base64.b64encode(SEED[:16]).decode())
    with pytest.raises(ValueError, match="public half"):
        Key(KEY_ID, base64.b64encode(SEED + bytes(32)).decode())


def test_reads_the_key_from_the_environment():
    assert from_env({"POLYMARKET_US_KEY_ID": f" {KEY_ID} ", "POLYMARKET_US_SECRET_KEY": SECRET}).key_id == KEY_ID
    with pytest.raises(ValueError):
        from_env({})


def test_check_reports_balances_with_a_signed_direct_request(monkeypatch):
    for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.delenv(name, raising=False)
    session = Session(Response(200, {"balances": [{"currency": "USD", "currentBalance": "125.50", "buyingPower": 100,
                                                   "pendingWithdrawals": []}]}))
    result = check(Key(KEY_ID, SECRET), session, clock=lambda: 1_765_000_000.5)
    assert result == {"status": "eligible", "venue": "polymarket-us",
                      "balances": [{"currency": "USD", "balance": "125.50", "buying_power": "100"}]}
    url, kw = session.calls[0]
    assert url == "https://api.polymarket.us" + BALANCES and session.trust_env is False
    assert kw["headers"]["X-PM-Timestamp"] == "1765000000500" and kw["allow_redirects"] is False


def test_check_separates_a_refused_key_from_an_unavailable_api(monkeypatch):
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("https_proxy", raising=False)
    key = Key(KEY_ID, SECRET)
    assert check(key, Session(Response(401, text="Unauthorized")))["status"] == "rejected"
    assert check(key, Session(Response(500)))["status"] == "unavailable"
    assert check(key, Session(Response(200, {"unexpected": True})))["status"] == "unavailable"
    assert check(key, Session(requests.ConnectionError()))["status"] == "unavailable"


def test_check_refuses_a_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example:8080")
    with pytest.raises(ValueError, match="direct connection"):
        check(Key(KEY_ID, SECRET), Session(Response(200, {"balances": []})))


def test_amounts_are_decimal_strings():
    assert [amount(v) for v in (12, 0.5, "3.25", "x", None, True, float("nan"))] == ["12", "0.5", "3.25", None, None, None, None]
