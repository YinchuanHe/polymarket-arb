"""One snapshot of Polymarket's share-price markets with Schwab option chains for the same tickers.

    SCHWAB_ACCESS_TOKEN=... python research/screens/shares_snapshot.py snapshot.json
    python research/screens/shares_snapshot.py snapshot.json --no-chains     # Polymarket side only

Run it during US market hours, when option quotes are live. It only reads: Polymarket's public
markets and books, and Schwab's market-data option chains. The token comes from the environment
(or from a schwab-py token file named in SCHWAB_TOKEN_FILE) and is never written to the output.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from pmarb.api import GAMMA, Api  # noqa: E402

TAGS = ("equities", "stocks", "pyth-finance", "sp-500")
CHAINS = "https://api.schwabapi.com/marketdata/v1/chains"
SCHWAB_SYMBOL = {"SPX": "$SPX", "NDX": "$NDX", "DJI": "$DJI", "RUT": "$RUT", "VIX": "$VIX"}
KEEP = ("putCall", "expirationDate", "daysToExpiration", "strikePrice", "bid", "ask", "mark", "volatility", "delta", "openInterest")


def markets() -> list[dict]:
    """Open share and index markets, each with its ticker from the event title."""
    session, seen, out = requests.Session(), set(), []
    session.headers["User-Agent"] = "pmarb-scanner/0.1"
    for tag in TAGS:
        offset = 0
        while True:
            page = session.get(f"{GAMMA}/events", params={"closed": "false", "active": "true", "tag_slug": tag, "limit": 100, "offset": offset}, timeout=40).json()
            for e in page:
                ticker = re.search(r"\(([A-Z.]{1,6})\)", e.get("title") or "")
                if e["slug"] in seen or not ticker:
                    continue
                seen.add(e["slug"])
                for m in e.get("markets") or []:
                    try:
                        yes, no = json.loads(m["clobTokenIds"])
                    except (KeyError, ValueError, TypeError):
                        continue
                    if m.get("closed") or not m.get("acceptingOrders"):
                        continue
                    fees = m.get("feeSchedule") or {}
                    out.append({"ticker": ticker.group(1), "event": e["slug"], "title": e.get("title"), "question": m.get("question"), "strike_label": m.get("groupItemTitle"),
                                "slug": m.get("slug"), "condition": m.get("conditionId"), "yes": yes, "no": no, "start": m.get("startDate"), "end": m.get("endDate"),
                                "fee_rate": float(fees.get("rate") or 0) if m.get("feesEnabled") else 0.0, "volume24h": m.get("volume24hr") or 0})
            offset += len(page)
            if len(page) < 100:
                break
    return out


def token() -> str:
    direct = os.environ.get("SCHWAB_ACCESS_TOKEN")
    if direct:
        return direct
    path = os.environ.get("SCHWAB_TOKEN_FILE")
    if path:
        body = json.loads(Path(path).read_text())
        return (body.get("token") or body)["access_token"]
    raise SystemExit("set SCHWAB_ACCESS_TOKEN or SCHWAB_TOKEN_FILE, or pass --no-chains")


def chain(session: requests.Session, ticker: str, bearer: str) -> dict:
    today = date.today()
    response = session.get(CHAINS, timeout=40, headers={"Authorization": f"Bearer {bearer}"}, params={
        "symbol": SCHWAB_SYMBOL.get(ticker, ticker), "contractType": "ALL", "strategy": "SINGLE", "includeUnderlyingQuote": "true",
        "fromDate": today.isoformat(), "toDate": (today + timedelta(days=60)).isoformat()})
    if response.status_code != 200:
        return {"error": f"{response.status_code}: {response.text[:200]}"}
    body = response.json()
    contracts = [{k: c.get(k) for k in KEEP} for side in ("callExpDateMap", "putExpDateMap")
                 for strikes in (body.get(side) or {}).values() for rows in strikes.values() for c in rows]
    underlying = body.get("underlying") or {}
    return {"ts": int(time.time()), "price": body.get("underlyingPrice") or underlying.get("mark") or underlying.get("last"),
            "underlying": {k: underlying.get(k) for k in ("bid", "ask", "last", "mark", "quoteTime", "delayed")}, "contracts": contracts}


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 1:
        raise SystemExit(__doc__)
    with_chains = "--no-chains" not in sys.argv
    bearer = token() if with_chains else ""
    found = markets()
    tickers = sorted({m["ticker"] for m in found})
    print(f"{len(found)} markets on {len(tickers)} tickers", flush=True)
    chains = {}
    if with_chains:
        session = requests.Session()
        for ticker in tickers:
            chains[ticker] = chain(session, ticker, bearer)
            got = chains[ticker]
            print(f"  {ticker}: {got.get('error') or str(len(got['contracts'])) + ' contracts at ' + str(got['price'])}", flush=True)
    books = Api().books([t for m in found for t in (m["yes"], m["no"])])  # last, so both sides are read within a minute
    Path(args[0]).write_text(json.dumps({"ts": int(time.time()), "markets": found, "books": books, "chains": chains}))
    print(f"wrote {args[0]}: {len(books)} books, {sum('contracts' in c for c in chains.values())} chains")


if __name__ == "__main__":
    main()
