"""Idea 35, step 1: the contracts polymarket.com and Polymarket US both list. Usage: cross_venue_match.py OUTDIR

Reads both venues' open markets (public endpoints, no key) and writes OUTDIR/pairs.json: one row per matched
contract, giving the Polymarket US market slug, the polymarket.com token whose YES is the same outcome as the US
market's YES, both fee rates, start and end times. Plan: research/cross_venue/PLAN.txt.

Games are matched by start time (within 3 hours) and both team names. Futures, politics, culture and macro are
matched by the event's title and the outcome's name; those candidates are written to OUTDIR/families.json for a
hand check and count only once a family is listed in research/cross_venue/families_ok.txt.
"""

import json
import re
import sys
import time
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path

import requests

US = "https://gateway.polymarket.us/v1/markets"
GAMMA = "https://gamma-api.polymarket.com/events/keyset"
US_TAKER = 0.0695  # Polymarket US API taker coefficient, the standard schedule (docs.polymarket.us fees)
TWO_WAY = {"basketball_team_full_game_winner", "football_team_full_game_winner", "hockey_team_full_game_winner",
           "lacrosse_team_full_game_winner", "tennis_match_winner", "table_tennis_match_winner", "darts_match_winner",
           "ufc_fight_winner", "boxing_match_winner", "esports_match_winner"}
SOCCER = "soccer_team_full_time_winner"
DROP = {"fc", "cf", "sc", "afc", "ac", "club", "de", "the", "and", "of", "w", "women", "womens", "vs", "v", "cd",
        "fk", "sk", "if", "bk", "ud", "rc", "sv", "us", "as", "ss", "ca", "cp", "real"}
HOUR = 3600
EXACT = {"table_tennis_match_winner": 300}  # the same players meet several times a day: starts must agree to 5 minutes


def get(session, url, params):
    for attempt in range(6):
        try:
            r = session.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
        except requests.RequestException:
            pass
        time.sleep(1 + 2 * attempt)
    raise RuntimeError(f"no answer from {url}")


def us_markets(session):
    out, offset = [], 0
    while True:
        page = get(session, US, {"limit": 500, "offset": offset, "active": "true", "closed": "false"}).get("markets") or []
        out += page
        offset += len(page)
        if len(page) < 500:
            return out


def pm_events(session):
    out, cursor = [], None
    while True:
        page = get(session, GAMMA, {"closed": "false", "active": "true", "limit": 100, **({"after_cursor": cursor} if cursor else {})})
        out += page.get("events") or []
        cursor = page.get("next_cursor")
        if not page.get("events") or not cursor:
            return out


def tokens(text):
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower().replace("&", " and ")
    return {t for t in re.sub(r"[^a-z0-9 ]", " ", text).split() if t not in DROP}


def same(a, b):
    """Overlap of two names' words: 1 when one name's words all appear in the other."""
    a, b = tokens(a), tokens(b)
    return len(a & b) / min(len(a), len(b)) if a and b else 0.0


def close(a, b):
    """same(), with ties broken by the share of all words in common, so "Paris FC" is closer to "Paris FC" than to
    "Paris Saint-Germain FC"."""
    x, y = tokens(a), tokens(b)
    return same(a, b), len(x & y) / len(x | y) if x | y else 0.0


def ts(text):
    if not text:
        return None
    text = text.replace(" ", "T").replace("Z", "+00:00")
    if re.search(r"[+-]\d\d$", text):
        text += ":00"
    try:
        return int(datetime.fromisoformat(text).timestamp())
    except ValueError:
        return None


def women(text):
    return bool(re.search(r"\(W\)|women", text or "", re.I))


def us_games(markets):
    """US full-game markets grouped into games: names of the two sides, start, and the markets of each outcome."""
    games = {}
    for m in markets:
        kind, q = m.get("sportsMarketType"), m.get("question") or ""
        start = ts(m.get("gameStartTime"))
        if not start or not m.get("slug"):
            continue
        if kind in TWO_WAY:
            hit = re.search(r"event (.+?) vs\.? (.+?) scheduled", q)
            sides = m.get("marketSides") or []
            longs = [s for s in sides if s.get("long")]
            shorts = [s for s in sides if not s.get("long")]
            if not hit or not longs or not shorts:
                continue
            a = f"{hit.group(1)} {longs[0].get('description') or ''}"
            b = f"{hit.group(2)} {shorts[0].get('description') or ''}"
            games[m["slug"]] = {"kind": kind, "a": a, "b": b, "start": start, "women": women(q),
                                "markets": [{"slug": m["slug"], "outcome": "a", "end": m.get("endDate"), "question": q}]}
        elif kind == SOCCER:
            draw = re.search(r"match (.+?) vs\.? (.+?) end in a draw", q)
            win = re.search(r"Will (.+?) win against (.+?) in the", q)
            if not (draw or win):
                continue
            a, b = (draw or win).group(1), (draw or win).group(2)
            key = f"soccer|{start}|" + "|".join(sorted([" ".join(sorted(tokens(a))), " ".join(sorted(tokens(b)))]))
            g = games.setdefault(key, {"kind": kind, "a": a, "b": b, "start": start, "women": women(q), "markets": []})
            g["markets"].append({"slug": m["slug"], "outcome": "draw" if draw else ("a" if close(a, g["a"]) >= close(a, g["b"]) else "b"),
                                 "end": m.get("endDate"), "question": q})
    return list(games.values())


def pm_games(events):
    """polymarket.com games: the two names, start, women's flag, and the token for each outcome."""
    games = []
    for e in events:
        title = e.get("title") or ""
        hit = re.search(r"(?:^|: )([^:]+?) vs\.? (.+?)(?: \(|$)", title)
        lines = [m for m in e.get("markets") or [] if m.get("sportsMarketType") == "moneyline" and not m.get("closed")]
        if not hit or not lines:
            continue
        a, b = hit.group(1), hit.group(2)
        g = {"slug": e.get("slug"), "title": title, "a": a, "b": b, "start": None, "outcomes": {},
             "women": women(title) or any(t.get("slug") in ("cwbb", "wnba") for t in e.get("tags") or [])}
        for m in lines:
            g["start"] = g["start"] or ts(m.get("gameStartTime"))
            names, ids = json.loads(m.get("outcomes") or "[]"), json.loads(m.get("clobTokenIds") or "[]")
            row = {"market": m.get("id"), "question": m.get("question"), "fee": fee_rate(m), "end": m.get("endDate"), "neg_risk": m.get("negRisk")}
            if names == ["Yes", "No"]:
                q = m.get("question") or ""
                if "draw" in q.lower():
                    g["outcomes"]["draw"] = {**row, "token": ids[0]}
                else:
                    team = re.search(r"Will (.+?) win", q)
                    if team:
                        g["outcomes"]["a" if close(team.group(1), a) >= close(team.group(1), b) else "b"] = {**row, "token": ids[0], "name": team.group(1)}
            elif len(names) == 2:
                for name, token in zip(names, ids):
                    g["outcomes"]["a" if close(name, a) >= close(name, b) else "b"] = {**row, "token": token, "name": name}
        if g["start"] and g["outcomes"]:
            games.append(g)
    return games


def match_games(us, pm):
    by_hour = defaultdict(list)
    for g in pm:
        by_hour[g["start"] // HOUR].append(g)
    pairs, unmatched = [], Counter()
    for u in us:
        best = None
        for h in range(u["start"] // HOUR - 3, u["start"] // HOUR + 4):
            for p in by_hour[h]:
                gap = abs(p["start"] - u["start"])
                if gap > EXACT.get(u["kind"], 3 * HOUR) or p["women"] != u["women"]:
                    continue
                for flip in (False, True):
                    pa, pb = (p["b"], p["a"]) if flip else (p["a"], p["b"])
                    score = (*min(close(u["a"], pa), close(u["b"], pb)), -gap)  # names first, then the nearer start
                    if score[0] >= 0.66 and (best is None or score > best[0]):
                        best = (score, p, flip)
        if best is None:
            unmatched[u["kind"]] += 1
            continue
        score, p, flip = best
        for m in u["markets"]:
            side = {"a": "b", "b": "a"}.get(m["outcome"], m["outcome"]) if flip else m["outcome"]
            o = p["outcomes"].get(side)
            if not o:
                continue
            day = re.search(r"\d{4}-\d\d-\d\d", o["question"] or "")
            if day and abs(ts(day.group(0) + "T12:00:00Z") - u["start"]) > 36 * HOUR:
                unmatched["rescheduled on polymarket.com"] += 1  # the question still names another day
                continue
            pairs.append({"kind": u["kind"], "family": "game", "us_slug": m["slug"], "us_question": m["question"],
                          "us_names": [u["a"], u["b"]], "pm_event": p["slug"], "pm_title": p["title"], "pm_market": o["market"],
                          "pm_question": o["question"], "pm_outcome": o.get("name") or side, "pm_token": o["token"],
                          "pm_fee": o["fee"], "us_fee": US_TAKER, "score": round(score[0], 2), "start": u["start"],
                          "start_gap_s": p["start"] - u["start"], "us_end": m["end"], "pm_end": o["end"]})
    return pairs, unmatched


def similarity(a, b):
    """Token-set ratio: the shared words against each name's full set of words, the best of the three comparisons."""
    common = " ".join(sorted(a & b))
    left, right = f"{common} {' '.join(sorted(a - b))}".strip(), f"{common} {' '.join(sorted(b - a))}".strip()
    return max(SequenceMatcher(None, common, left).ratio(), SequenceMatcher(None, common, right).ratio(),
               SequenceMatcher(None, left, right).ratio()) if common else 0.0


def candidates(markets, events):
    """Futures, politics, culture, macro. A US question is matched to polymarket.com event titles that share its
    rarest words, then each US outcome to the event's market of the same name."""
    pm, df, index = {}, Counter(), defaultdict(set)
    for e in events:
        rows = []
        for m in e.get("markets") or []:
            ids = json.loads(m.get("clobTokenIds") or "[]")
            if m.get("closed") or m.get("sportsMarketType") or json.loads(m.get("outcomes") or "[]") != ["Yes", "No"] or not ids:
                continue
            rows.append({"outcome": m.get("groupItemTitle") or "", "question": m.get("question") or "", "market": m.get("id"),
                         "token": ids[0], "fee": fee_rate(m), "end": ts(m.get("endDate")), "end_text": m.get("endDate")})
        if rows:
            words = tokens(e.get("title"))
            pm[e.get("slug")] = {"title": e.get("title") or "", "words": words, "rows": rows}
            for w in words:
                df[w] += 1
                index[w].add(e.get("slug"))
    families = defaultdict(list)
    for m in markets:
        if m.get("sportsMarketType") in (None, "", "futures") and m.get("category") not in ("crypto", "finance"):
            families[m.get("question") or ""].append(m)
    found = []
    for q, ms in families.items():
        words = tokens(q)
        rare = sorted((w for w in words if df[w]), key=lambda w: df[w])[:3]
        for slug in set().union(*(index[w] for w in rare)) if rare else ():
            event = pm[slug]
            score = similarity(words, event["words"])
            if score < 0.85:
                continue
            for m in ms:
                end, name = ts(m.get("endDate")), tokens(m.get("title"))
                best = []
                for row in event["rows"]:
                    if end and row["end"] and abs(row["end"] - end) > 31 * 86400:
                        continue
                    other = tokens(row["outcome"] or row["question"])
                    overlap = len(name & other) / max(len(name), len(other)) if name and other else 0.0
                    if overlap >= 0.99 or (row["outcome"] and name and name <= other and len(other) - len(name) <= 1):
                        best.append((overlap, row))
                if len(best) != 1:
                    continue
                row = best[0][1]
                found.append({"family": f"{q} || {event['title']}", "us_slug": m["slug"], "us_question": q,
                              "us_title": m.get("title"), "pm_event": slug, "pm_title": event["title"], "pm_market": row["market"],
                              "pm_question": row["question"], "pm_outcome": row["outcome"], "pm_token": row["token"],
                              "pm_fee": row["fee"], "us_fee": US_TAKER, "score": round(score, 2), "us_end": m.get("endDate"),
                              "pm_end": row["end_text"], "kind": m.get("category")})
    return found


def fee_rate(m):
    return float((m.get("feeSchedule") or {}).get("rate") or 0.0) if m.get("feesEnabled") else 0.0


def listings(out, session):
    """Both venues' open markets, saved in OUTDIR and reused when less than an hour old."""
    us_file, pm_file = out / "us_markets.json", out / "pm_events.json"
    if us_file.exists() and pm_file.exists() and time.time() - us_file.stat().st_mtime < 3600:
        return json.loads(us_file.read_text()), json.loads(pm_file.read_text())
    us, events = us_markets(session), pm_events(session)
    us_file.write_text(json.dumps(us))
    pm_file.write_text(json.dumps(events))
    return us, events


def main(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    us, events = listings(out, session)
    print("Polymarket US open markets", len(us), "| polymarket.com open events", len(events), flush=True)
    ug, pg = us_games(us), pm_games(events)
    games, unmatched = match_games(ug, pg)
    print("US games", len(ug), "| polymarket.com games", len(pg), "| matched contracts", len(games), flush=True)
    print("US games without a match, by kind:", dict(unmatched.most_common()), flush=True)
    fams = candidates(us, events)
    families = Counter(f["family"] for f in fams)
    print("futures and other candidates", len(fams), "in", len(families), "families", flush=True)
    ok_file = Path(__file__).resolve().parents[1] / "cross_venue" / "families_ok.txt"
    ok = {line.strip() for line in ok_file.read_text().splitlines() if line.strip() and not line.startswith("#")} if ok_file.exists() else set()
    pairs = games + [f for f in fams if f["family"] in ok]
    (out / "families.json").write_text(json.dumps(sorted(families.items(), key=lambda kv: -kv[1]), indent=1))
    (out / "candidates.json").write_text(json.dumps(fams))
    (out / "pairs.json").write_text(json.dumps(pairs))
    print("pairs", len(pairs), dict(Counter(p["kind"] for p in pairs).most_common()), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
