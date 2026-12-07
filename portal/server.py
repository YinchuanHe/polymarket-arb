"""Serve the authenticated PolyTrading portal, and relay the operator's requests to the worker.

Every request that changes something is a POST from the portal's own page: it needs the operator login, an
X-Portal-Action header (which a cross-site form or request cannot send without a preflight this server never
grants) and a same-origin Sec-Fetch-Site or Origin.

- /api/pause asks the worker to pause a live strategy. The login alone allows it: a pause only stops trading.
- /api/action relays an action signed with the owner's passkey: promote, resume, re-activate, reconcile or
  open a trial. The worker checks the signature against the passkey installed on it, so this server, or anyone
  with its password, cannot make an action the worker accepts.
- /api/passkey keeps a passkey the owner registered in the browser until it is installed on the worker over SSH.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import telemetry
from .sources import RANGES, Sources

ROOT = Path(__file__).parent
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")  # a strategy or trial id, as pmarb/registry.py allows
ASSETS = {"/": ("index.html", "text/html; charset=utf-8"), "/app.js": ("app.js", "text/javascript; charset=utf-8"),
          "/style.css": ("style.css", "text/css; charset=utf-8")}


def make_handler(sources: Sources, password: str):
    expected = ("operator:" + password).encode()
    worker = sources.env.get("PORTAL_WORKER_ID")
    token = sources.env.get("PORTAL_WORKER_TOKEN", "")
    telemetry_auth = ("Bearer " + token).encode() if worker and len(token) >= 24 else None

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status: int, data: bytes, media: str, challenge: bool = False):
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'none'")
            if challenge:
                self.send_header("WWW-Authenticate", 'Basic realm="PolyTrading", charset="UTF-8"')
            self.end_headers()
            self.wfile.write(data)

        def api(self, status: int, result):
            self.respond(status, json.dumps(result, allow_nan=False).encode(), "application/json; charset=utf-8")

        def authenticated(self) -> bool:
            scheme, _, credential = self.headers.get("Authorization", "").partition(" ")
            try:
                provided = base64.b64decode(credential, validate=True) if scheme.lower() == "basic" else b""
            except (ValueError, binascii.Error):
                return False
            return hmac.compare_digest(provided, expected)

        def do_GET(self):  # noqa: N802
            url = urlsplit(self.path)
            if url.path == "/health":
                return self.respond(200, b"ok", "text/plain")
            if not self.authenticated():
                return self.respond(401, b"Authentication required", "text/plain", challenge=True)
            if url.path in ASSETS:
                filename, media = ASSETS[url.path]
                return self.respond(200, (ROOT / filename).read_bytes(), media)
            try:
                if url.path == "/api/trials":
                    params = parse_qs(url.query)
                    selected = params.get("source", ["original"])[0]
                    run = params.get("run", [None])[0]
                    trial = params.get("trial", [None])[0]
                    view = params.get("view", ["equity"])[0]
                    if (selected not in sources.paper or view not in {"equity", "activity"}
                            or not all(name is None or NAME.fullmatch(name) for name in (run, trial))):
                        return self.api(400, {"error": "Invalid trial view."})
                    return self.api(200, sources.trials(selected, run, view, trial))
                if url.path == "/api/live":
                    span = parse_qs(url.query).get("range", ["24h"])[0]
                    if span not in RANGES:
                        return self.api(400, {"error": "Invalid range."})
                    return self.api(200, sources.live(span=span))
                readers = {"/api/orders": lambda: sources.live(orders=True),
                           "/api/operator": sources.operator,
                           "/api/discovery": lambda: {**sources.discovery(), "funnel": sources.funnel()},
                           "/api/backtests": sources.backtests}
                if url.path in readers:
                    return self.api(200, readers[url.path]())
            except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
                return self.api(503, {"error": "Pipeline data is temporarily unavailable."})
            return self.api(404, {"error": "Not found."})

        def same_origin(self) -> bool:
            site = self.headers.get("Sec-Fetch-Site")
            origin = self.headers.get("Origin")
            host = self.headers.get("Host", "")
            if site is not None and site != "same-origin":
                return False
            return origin is None or urlsplit(origin).netloc == host

        def pause(self):
            if not self.authenticated():
                return self.respond(401, b"Authentication required", "text/plain", challenge=True)
            if self.headers.get("X-Portal-Action") != "pause" or not self.same_origin():
                return self.api(403, {"error": "Pauses are made from the portal's own page."})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 200:
                    return self.api(400, {"error": "Invalid pause request."})
                name = json.loads(self.rfile.read(size)).get("strategy")
                now = int(sources.clock())
                snapshot = telemetry.read(sources.data / "worker-telemetry.sqlite", worker, now) if worker else None
                running = {row["name"] for row in (snapshot or {}).get("live", {}).get("strategies", [])}
                if not isinstance(name, str) or not NAME.fullmatch(name) or name not in running:
                    return self.api(400, {"error": "The worker reports no live strategy of that name."})
                at = telemetry.request_pause(sources.data / "worker-telemetry.sqlite", worker, name, now)
                return self.api(200, {"strategy": name, "requested_at": at})
            except (ValueError, TypeError, AttributeError):
                return self.api(400, {"error": "Invalid pause request."})
            except (OSError, sqlite3.Error):
                return self.api(503, {"error": "Pause storage is unavailable."})

        def body(self, action: str, limit: int):
            """The JSON body of a POST from the portal's own page, or None after answering with the refusal."""
            if not self.authenticated():
                self.respond(401, b"Authentication required", "text/plain", challenge=True)
                return None
            if self.headers.get("X-Portal-Action") != action or not self.same_origin():
                self.api(403, {"error": "Make this request from the portal's own page."})
                return None
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= limit or self.headers.get("Transfer-Encoding"):
                    raise ValueError
                value = json.loads(self.rfile.read(size))
                if not isinstance(value, dict):
                    raise ValueError
                return value
            except ValueError:
                self.api(400, {"error": "Invalid request."})
                return None

        def operate(self):
            request = self.body("operate", 12_000)
            if request is None:
                return
            if not worker:
                return self.api(503, {"error": "No worker is connected."})
            try:
                action_id = telemetry.store_action(sources.data / "worker-telemetry.sqlite", worker, request.get("action"),
                                                   request.get("assertion"), int(sources.clock()))
                return self.api(200, {"id": action_id})
            except OverflowError as error:
                return self.api(429, {"error": str(error).capitalize() + "."})
            except (ValueError, TypeError):
                return self.api(400, {"error": "Invalid action."})
            except sqlite3.IntegrityError:
                return self.api(409, {"error": "That action was already sent."})
            except (OSError, sqlite3.Error):
                return self.api(503, {"error": "Action storage is unavailable."})

        def passkey(self):
            request = self.body("passkey", 4_000)
            if request is None:
                return
            try:
                key = telemetry.register_passkey(sources.data / "worker-telemetry.sqlite", request.get("credential_id"),
                                                 request.get("public_key"), int(sources.clock()))
                return self.api(200, {"fingerprint": key})
            except (ValueError, TypeError):
                return self.api(400, {"error": "The browser sent a passkey the worker cannot use."})
            except (OSError, sqlite3.Error):
                return self.api(503, {"error": "Passkey storage is unavailable."})

        def do_POST(self):  # noqa: N802
            if self.path == "/api/pause":
                return self.pause()
            if self.path == "/api/action":
                return self.operate()
            if self.path == "/api/passkey":
                return self.passkey()
            if self.path != telemetry.PATH or telemetry_auth is None:
                return self.api(404, {"error": "Not found."})
            authorization = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(authorization, telemetry_auth):
                return self.api(401, {"error": "Unauthorized."})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= telemetry.MAX_BYTES or self.headers.get("Transfer-Encoding"):
                    return self.api(413, {"error": "Invalid monitoring payload size."})
                self.connection.settimeout(8)
                payload = json.loads(self.rfile.read(size))
                snapshot = telemetry.validate(payload, worker, int(sources.clock()))
                saved = telemetry.save(sources.data / "worker-telemetry.sqlite", snapshot)
                if saved:
                    telemetry.record_history(sources.data / "worker-telemetry.sqlite", snapshot)
                asked = telemetry.pending(sources.data / "worker-telemetry.sqlite", worker, snapshot)
                actions = telemetry.actions_for(sources.data / "worker-telemetry.sqlite", worker, snapshot)
                return self.api(200, {"accepted": saved, "pause": asked, "actions": actions})
            except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
                return self.api(400, {"error": "Invalid monitoring payload."})
            except (OSError, sqlite3.Error):
                return self.api(503, {"error": "Monitoring storage is unavailable."})

        def log_message(self, format, *args):
            print("%s %s" % (self.command, args[1] if len(args) > 1 else ""), flush=True)

    return Handler


def main():
    password = os.environ.get("PORTAL_PASSWORD", "")
    if len(password) < 24:
        raise SystemExit("Configure PORTAL_PASSWORD with at least 24 characters.")
    sources = Sources(Path(os.environ.get("PORTAL_DATA_DIR", "/data")))
    server = ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), make_handler(sources, password))
    print(f"PolyTrading portal listening on {server.server_address[1]}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
