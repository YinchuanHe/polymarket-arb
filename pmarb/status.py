"""Read-only HTTP view of a paper-trading run, for watching it from another machine.

    GET /health              no auth, returns "ok"
    GET /status              config, version, latest equity, positions and resting orders
    GET /fills?since=TS      fills logged after TS (newest 500 by default)
    GET /equity?since=TS     equity snapshots after TS (newest 500 by default)

Add `run=<strategy id or alias>` to any of the three to read that strategy, for example `run=opt1`
or `run=options`. /status names the strategy record and its version when the run has one.

Everything except /health needs `Authorization: Bearer <STATUS_TOKEN>`. There are
no endpoints that change anything. The server only starts when STATUS_TOKEN is set.
"""

from __future__ import annotations

import hmac
import json
import os
import threading
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

MAX_ROWS = 500


def _rows(path: Path, since: int, limit: int) -> list[dict]:
    if not path.exists():
        return []
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    return [r for r in rows if r.get("ts", 0) > since][-limit:]


def snapshot(out: Path, cfg, strategy: dict | None = None) -> dict:
    state_path = out / "state.json"
    state = json.loads(state_path.read_text()) if state_path.exists() else {"books": []}
    equity = _rows(out / "equity.jsonl", 0, 1)
    shown = ("slug", "question", "category", "pos", "cash", "orders", "last_mid", "cooldown_until", "active",
             "reward", "reward_rate", "reward_spread", "reward_min_size")
    books = [
        {k: b.get(k) for k in shown}
        for b in state["books"]
        if b["active"] or abs(b["pos"]) > 1e-9 or abs(b.get("cash") or 0) > 1e-9 or (b.get("reward") or 0) > 0
    ]
    view = {
        "version": os.environ.get("RAILWAY_GIT_COMMIT_SHA", "unknown")[:12],
        "config": cfg if isinstance(cfg, dict) else asdict(cfg),
        "started": state.get("started"),
        "halted": state.get("halted", False),
        "latest": equity[0] if equity else None,
        "books": books,
    }
    if strategy is not None:
        view["strategy"] = strategy
    return view


def make_handler(out: Path | None, cfg, token: str, runs: dict | None = None):
    # name -> (directory, config) or (directory, config, strategy description)
    runs = {**({"": (out, cfg)} if out is not None else {}), **(runs or {})}

    class Handler(BaseHTTPRequestHandler):
        def _send(self, code: int, body, content_type="application/json") -> None:
            data = body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802 (http.server's naming)
            url = urlparse(self.path)
            if url.path == "/health":
                return self._send(200, "ok", "text/plain")
            given = self.headers.get("Authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {token}".encode()):
                return self._send(401, {"error": "unauthorized"})
            query = parse_qs(url.query)
            try:
                since = int(query.get("since", ["0"])[0])
                limit = max(1, min(MAX_ROWS, int(query.get("limit", [str(MAX_ROWS)])[0])))
            except ValueError:
                return self._send(400, {"error": "since and limit must be integers"})
            name = query.get("run", [""])[0]
            if name not in runs:
                return self._send(404, {"error": "unknown run"})
            run_out, run_cfg, *strategy = runs[name]
            if url.path == "/status":
                return self._send(200, snapshot(run_out, run_cfg, *strategy))
            if url.path in ("/fills", "/equity"):
                return self._send(200, _rows(run_out / f"{url.path[1:]}.jsonl", since, limit))
            self._send(404, {"error": "not found"})

        def log_message(self, *args) -> None:  # keep the trader's log readable
            pass

    return Handler


def serve(out: Path | None, cfg, token: str, port: int, host: str = "0.0.0.0", runs: dict | None = None) -> ThreadingHTTPServer:
    """Start the status server on a daemon thread and return it. Without `out`, runs must name every run served."""
    if not token:
        raise ValueError("refusing to serve status without a token")
    server = ThreadingHTTPServer((host, port), make_handler(out, cfg, token, runs))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
