"""
Scanner: find markets that exist on both Kalshi and Polymarket US, price them, and keep a
price history, so you don't have to paste links by hand.

How it works
  1. Lists every open event on both platforms (parlays skipped).
  2. Finds likely pairs with text and date similarity (team names are understood, so
     "Minnesota vs New England" lines up with "MIN Vikings vs NE Patriots").
  3. Asks Claude (a quick, cheap model) to confirm each likely pair and match up outcomes
     that mean the same thing. Confirmed matches are saved, so later runs don't ask again.
  4. Prices every matched pair, works out each hedge's edge after estimated fees, ranks
     them, and appends a snapshot to history/prices.csv (the start of a price dataset).
  5. Optionally runs the full rules check on the top pairs (--check N).

Usage
  python scanner.py                 find new matches, then price everything
  python scanner.py --prices-only   just re-price known matches (no AI calls, run it often)
  python scanner.py --check 3       also run the full rules check on the top 3 pairs
  python scanner.py --max-ai 20     cap how many new event pairs Claude checks this run
  python scanner.py --days 30       only match events settling within 30 days (default 60, 0 = any)

Outputs (next to this file)
  matches.json        confirmed matches (the cache)
  matches.csv         latest prices and edges for every matched pair, best first
  pairs_found.csv     the same pairs in batch format:  python rules_checker.py --batch pairs_found.csv
  history/prices.csv  one row per pair per run: prices, order sizes and same-bet verdict
  settlements.csv     how each side settled, once events are over (feeds paper_trader.py)

Reading aid only, not advice. A price gap is usually a rule difference, a stale quote or
too small to cover fees; run the rules check before believing one.
"""

import argparse
import csv
import json
import os
import re
import sys
import time
from datetime import datetime, timezone

import anthropic
import requests

import rules_checker as rc

HERE = rc.HERE
MATCHES_FILE = os.path.join(HERE, "matches.json")
MATCHES_CSV = os.path.join(HERE, "matches.csv")
PAIRS_CSV = os.path.join(HERE, "pairs_found.csv")
HISTORY_CSV = os.path.join(HERE, "history", "prices.csv")
SETTLEMENTS_CSV = os.path.join(HERE, "settlements.csv")
DEBUG_BOOK_FILE = os.path.join(HERE, "debug_kalshi_orderbook.json")
MATCH_MODEL = os.environ.get("SCANNER_MODEL", "claude-haiku-5-5")

MAX_PAGES = 500           # safety cap; normally every page is read
DEFAULT_DAYS = 60         # only match events that settle within this many days (0 = no limit)
THIN_SPREAD = 0.10        # a bid/ask spread wider than 10c means the price isn't reliable
MAX_FAILURES_IN_A_ROW = 5 # connection failures in a row before the scan stops (internet down)
QUOTE_PAUSE = 0.15        # seconds between price lookups, to avoid being rate-limited
MIN_TOKEN_OVERLAP = 0.3   # names/words must really overlap, not just look alike letter by letter
MIN_SCORE = 0.22          # similarity needed to call two events a candidate pair
DATE_WINDOW_DAYS = 3      # events whose dates are further apart than this aren't compared
MAX_MARKETS_SHOWN = 60    # per event, when asking Claude to pair outcomes

HISTORY_COLUMNS = ["timestamp_utc", "kalshi_ticker", "poly_slug", "kalshi_yes_bid",
                   "kalshi_yes_ask", "poly_yes_bid", "poly_yes_ask", "best_gross_cents",
                   "best_net_cents", "kalshi_bid_size", "kalshi_ask_size", "poly_bid_size",
                   "poly_ask_size", "best_hedge", "best_hedge_size", "verdict", "event_date"]
SETTLEMENT_COLUMNS = ["kalshi_ticker", "poly_slug", "event", "kalshi_result", "poly_result",
                      "same", "recorded_utc"]
TRUSTED = {"LIKELY_EQUIVALENT", "EQUIVALENT_EXCEPT_EDGE_CASES"}
MATCH_COLUMNS = ["status", "liquidity", "verdict", "event", "kalshi_ticker", "kalshi_outcome", "poly_slug",
                 "poly_outcome", "kalshi_yes_bid", "kalshi_yes_ask", "poly_yes_bid", "poly_yes_ask",
                 "kalshi_bid_size", "kalshi_ask_size", "poly_bid_size", "poly_ask_size",
                 "best_hedge", "best_hedge_size", "best_gross_cents", "best_net_cents", "event_date"]

# =====================================================================
# text matching
# =====================================================================

STOP = set("""a an the of in on at by to for and or be will is are was what which who how
much many than with from vs v versus price market markets yes no end close game match
winner win wins won""".split())

# Team names, so a city, nickname or abbreviation all become the same token.
# (key: canonical id; values: names and abbreviations that mean that team)
TEAMS = {
    # NFL
    "nfl_ari": "arizona cardinals ARI", "nfl_atl": "atlanta falcons ATL",
    "nfl_bal": "baltimore ravens BAL", "nfl_buf": "buffalo bills BUF",
    "nfl_car": "carolina panthers CAR", "nfl_chi": "chicago bears CHI",
    "nfl_cin": "cincinnati bengals CIN", "nfl_cle": "cleveland browns CLE",
    "nfl_dal": "dallas cowboys DAL", "nfl_den": "denver broncos DEN",
    "nfl_det": "detroit lions DET", "nfl_gb": "green_bay packers GB",
    "nfl_hou": "houston texans HOU", "nfl_ind": "indianapolis colts IND",
    "nfl_jac": "jacksonville jaguars JAC JAX", "nfl_kc": "kansas_city chiefs KC",
    "nfl_lv": "las_vegas raiders LV", "nfl_lac": "chargers LAC",
    "nfl_lar": "rams LA LAR", "nfl_mia": "miami dolphins MIA",
    "nfl_min": "minnesota vikings MIN", "nfl_ne": "new_england patriots NE",
    "nfl_no": "new_orleans saints NO", "nfl_nyg": "giants NYG",
    "nfl_nyj": "jets NYJ", "nfl_phi": "philadelphia eagles PHI",
    "nfl_pit": "pittsburgh steelers PIT", "nfl_sf": "san_francisco 49ers SF",
    "nfl_sea": "seattle seahawks SEA", "nfl_tb": "tampa_bay buccaneers TB",
    "nfl_ten": "tennessee titans TEN", "nfl_was": "washington commanders WAS",
}
MULTI_WORD = {"green bay": "green_bay", "kansas city": "kansas_city", "las vegas": "las_vegas",
              "new england": "new_england", "new orleans": "new_orleans",
              "san francisco": "san_francisco", "tampa bay": "tampa_bay",
              "los angeles": "los_angeles", "new york": "new_york"}
# Other words that mean the same thing on the two platforms.
SYNONYMS = {"btc": "bitcoin", "eth": "ethereum", "sol": "solana", "fomc": "fed",
            "federal_reserve": "fed", "cpi": "inflation", "potus": "president",
            "january": "jan", "february": "feb", "march": "mar", "april": "apr", "june": "jun",
            "july": "jul", "august": "aug", "september": "sep", "sept": "sep", "october": "oct",
            "november": "nov", "december": "dec"}
MULTI_WORD["federal reserve"] = "federal_reserve"

WORD_TEAM, ABBR_TEAM = {}, {}
for _tid, _names in TEAMS.items():
    for _n in _names.split():
        (ABBR_TEAM if _n.isupper() else WORD_TEAM)[_n.lower() if not _n.isupper() else _n] = _tid


def number_token(t):
    """'45,000' / '$45k' / '45000.00' -> '45000'."""
    t = t.replace("$", "").replace(",", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([km]?)", t)
    if not m:
        return None
    v = float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6}[m.group(2)]
    return str(int(v)) if v == int(v) else str(v)


def tokens(text):
    """Meaningful tokens of a title: words, numbers and team ids."""
    raw = text or ""
    out = set()
    for ab in re.findall(r"\b[A-Z]{2,3}\b", raw):          # team abbreviations, in capitals only
        if ab in ABBR_TEAM:
            out.add(ABBR_TEAM[ab])
    low = raw.lower().replace("&", " and ")
    for phrase, joined in MULTI_WORD.items():
        low = low.replace(phrase, joined)
    for t in re.findall(r"\$?[a-z0-9_.,]+[km]?", low):
        t = t.strip(".,")
        if not t or t in STOP:
            continue
        t = SYNONYMS.get(t, t)
        num = number_token(t)
        if num:
            out.add(num)
        elif t in WORD_TEAM:
            out.add(WORD_TEAM[t])
        elif len(t) > 1:
            out.add(t)
    return out


def trigrams(text):
    s = re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()
    return {s[i:i + 3] for i in range(len(s) - 2)}


def jaccard(a, b):
    return len(a & b) / len(a | b) if a and b else 0.0


def parse_date(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def similarity(k, p):
    """0..1 score for two events, or -1 if their dates are too far apart."""
    if k["date"] and p["date"]:
        if abs((k["date"] - p["date"]).total_seconds()) > DATE_WINDOW_DAYS * 86400:
            return -1.0
    tok = jaccard(k["tokens"], p["tokens"])
    teams_k = {t for t in k["tokens"] if t.startswith("nfl_")}
    teams_p = {t for t in p["tokens"] if t.startswith("nfl_")}
    if len(teams_k) >= 2 and teams_k == teams_p:
        tok = max(tok, 0.9)                          # same two teams on (nearly) the same date
    elif tok < MIN_TOKEN_OVERLAP:
        return 0.0                                   # e.g. two different tennis matches
    return 0.65 * tok + 0.35 * jaccard(k["grams"], p["grams"])


def candidate_pairs(kalshi, poly, min_score=MIN_SCORE):
    """Best Kalshi event for each Polymarket event, if similar enough. Uses an index on
    tokens so it doesn't compare everything with everything."""
    index = {}
    for i, k in enumerate(kalshi):
        for t in k["tokens"]:
            index.setdefault(t, []).append(i)
    pairs = []
    for p in poly:
        seen = set()
        for t in p["tokens"]:
            seen.update(index.get(t, []))
        best, best_score = None, min_score
        for i in seen:
            sc = similarity(kalshi[i], p)
            if sc >= best_score:
                best, best_score = kalshi[i], sc
        if best:
            pairs.append((best, p, round(best_score, 3)))
    return sorted(pairs, key=lambda x: -x[2])


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def activity_field(poly_events):
    """Which Polymarket US field shows trading activity: 'liquidity' or 'volume' if the API
    fills it in for at least some events, else None (then nothing is filtered on it)."""
    for field in ("liquidity", "volume"):
        if sum(1 for e in poly_events if (e.get(field) or 0) > 0) >= max(3, len(poly_events) // 100):
            return field
    return None


def prioritize(pairs, now=None, days=DEFAULT_DAYS, field=None):
    """Which likely pairs to spend the AI budget on, best first:
    - skip events that settle more than `days` away (0 = no limit) or are already over
    - skip Polymarket US events with no open orders (nothing to trade or compare)
    - most actively traded first (Polymarket US liquidity, then volume), then soonest."""
    now = now or datetime.now(timezone.utc)
    keep = []
    for k, p, score in pairs:
        dates = [d for d in (k["date"], p["date"]) if d]
        settle = max(dates) if dates else None
        if settle and settle < now:
            continue
        if days and not (settle and (settle - now).total_seconds() / 86400 <= days):
            continue
        if field and not (p.get(field) or 0) > 0:
            continue
        keep.append((k, p, score))
    far = datetime.max.replace(tzinfo=timezone.utc)
    return sorted(keep, key=lambda x: (-((x[1].get(field) or 0) if field else 0), -(x[1].get("volume") or 0),
                                       min([d for d in (x[0]["date"], x[1]["date"]) if d] or [far]),
                                       -x[2]))


# =====================================================================
# fetching
# =====================================================================

def get_page(url, params, tries=6):
    """One listing page, waiting and retrying if the platform says we're going too fast
    (HTTP 429) or has a hiccup (5xx). Returns (status, data)."""
    wait = 1.0
    for attempt in range(tries):
        try:
            status, data = rc.get_json(url, params=params)
        except requests.RequestException:
            status, data = 0, {}
        if status == 200 or (status and status < 500 and status != 429):
            return status, data
        if attempt < tries - 1:
            time.sleep(wait)
            wait = min(wait * 2, 20)
    return status, data


def event_date(dates):
    ds = [d for d in (parse_date(x) for x in dates) if d]
    return min(ds) if ds else None


def fetch_kalshi_events(max_pages=MAX_PAGES):
    events, cursor = [], None
    for page in range(max_pages):
        if page and page % 25 == 0:
            print(f"  ...{len(events)} so far")
        params = {"status": "open", "with_nested_markets": "true", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        status, data = get_page(f"{rc.KALSHI_API}/events", params)
        if status != 200:
            print(f"  Kalshi stopped answering at page {page + 1} (HTTP {status}); "
                  f"continuing with {len(events)} events. Run again later for the full list.")
            break
        for e in data.get("events", []):
            ticker = e.get("event_ticker", "")
            if ticker.startswith("KXMVE"):                # multi-game parlays
                continue
            markets = [m for m in e.get("markets", []) if m.get("status", "active") in ("active", "open", "")]
            if not markets:
                continue
            title = " ".join(x for x in [e.get("title"), e.get("sub_title")] if x)
            events.append({
                "id": ticker, "title": title, "category": e.get("category", ""),
                "date": event_date([m.get("expected_expiration_time") or m.get("close_time") for m in markets]),
                "markets": [{"id": m.get("ticker"), "label": m.get("yes_sub_title") or m.get("title", ""),
                             "raw": m} for m in markets],
                "volume": sum(num(m.get("volume")) or 0 for m in markets),
            })
        cursor = data.get("cursor")
        if not cursor:
            break
    for e in events:
        e["tokens"], e["grams"] = tokens(e["title"]), trigrams(e["title"])
    return events


def fetch_poly_events(max_pages=MAX_PAGES, page_size=100):
    events = []
    for page in range(max_pages):
        if page and page % 25 == 0:
            print(f"  ...{len(events)} so far")
        status, data = get_page(f"{rc.POLY_US_API}/v1/events",
                                {"active": "true", "closed": "false", "ended": "false",
                                 "limit": page_size, "offset": page * page_size})
        if status != 200:
            print(f"  Polymarket US stopped answering at page {page + 1} (HTTP {status}); "
                  f"continuing with {len(events)} events.")
            break
        batch = data.get("events", []) if status == 200 and isinstance(data, dict) else []
        for e in batch:
            markets = [m for m in e.get("markets", []) if not m.get("closed")]
            if not markets:
                continue
            events.append({
                "id": e.get("slug", ""), "title": e.get("title", ""),
                "date": event_date([e.get("endTime"), e.get("startTime")]),
                "liquidity": num(e.get("liquidity")), "volume": num(e.get("volume")),
                "markets": [{"id": m.get("slug"), "label": " ".join(
                    x for x in [m.get("title"), m.get("outcome")] if x)} for m in markets],
            })
        if len(batch) < page_size:
            break
    for e in events:
        e["tokens"], e["grams"] = tokens(e["title"]), trigrams(e["title"])
    return events


def add_team_sides(poly_event):
    """A game-winner contract on Polymarket US doesn't say its team in the name; look it up
    so Claude can pair it with the right Kalshi side."""
    for m in poly_event["markets"]:
        if " vs" in m["label"].lower() and "team on contract" not in m["label"]:
            status, data = get_page(f"{rc.POLY_US_API}/v1/market/slug/{m['id']}", None, tries=2)
            team = ((data.get("market") or {}).get("team") or {}) if status == 200 else {}
            name = team.get("name") or team.get("safeName")
            if name:
                m["label"] += f" (team on contract: {name})"


# =====================================================================
# Claude confirms matches
# =====================================================================

MATCH_PROMPT = """Two prediction-market platforms list events. Decide whether these two events \
are about the same real-world event, and if so, pair up markets whose YES means the same outcome.

Rules:
- Only pair markets where YES on one and YES on the other are the same outcome (same team, same \
price range or threshold, same direction). A range never pairs with an above/below threshold.
- If a market names "team on contract", YES pays if that team wins.
- Skip anything you're unsure about. Fewer, correct pairs are better than many.
- Use the ids exactly as given.

Reply with ONLY JSON: {"same_event": true|false, "pairs": [{"kalshi": "<id>", "poly": "<id>"}]}"""


def shortlist(markets):
    """Main markets first: the shortest names are usually the main outcomes."""
    return sorted(markets, key=lambda m: len(m["label"]))[:MAX_MARKETS_SHOWN]


def ask_claude_to_pair(client, k, p):
    def block(name, e):
        lines = "\n".join(f"- {m['id']}: {m['label']}" for m in shortlist(e["markets"]))
        return f"{name} EVENT: {e['title']}\nDATE: {e['date'] or 'unknown'}\nMARKETS:\n{lines}"
    msg = f"{block('KALSHI', k)}\n\n{block('POLYMARKET US', p)}"
    last_error = None
    for attempt in range(2):                      # one retry if the answer comes back broken
        resp = client.messages.create(model=MATCH_MODEL, max_tokens=8000, system=MATCH_PROMPT,
                                      messages=[{"role": "user", "content": msg}])
        text = "".join(b.text for b in resp.content if b.type == "text")
        try:
            return validate_pairs(extract_json(text), k, p)
        except ValueError as e:
            last_error = e
    raise ValueError(f"answer wasn't valid JSON ({last_error})")


def extract_json(text):
    """The JSON object in Claude's answer, even with extra words or code fences around it."""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in the answer")
    return json.loads(text[start:end + 1])


def validate_pairs(answer, k, p):
    """Keep only pairs whose ids really exist, each market used once."""
    if not isinstance(answer, dict) or not answer.get("same_event"):
        return []
    k_ids = {m["id"]: m for m in k["markets"]}
    p_ids = {m["id"]: m for m in p["markets"]}
    used_k, used_p, out = set(), set(), []
    for pr in answer.get("pairs") or []:
        ki, pi = str(pr.get("kalshi", "")), str(pr.get("poly", ""))
        if ki in k_ids and pi in p_ids and ki not in used_k and pi not in used_p:
            used_k.add(ki)
            used_p.add(pi)
            out.append({"kalshi_ticker": ki, "kalshi_outcome": k_ids[ki]["label"],
                        "poly_slug": pi, "poly_outcome": p_ids[pi]["label"],
                        "poly_event": p["id"], "event": p["title"] or k["title"],
                        "event_date": k["date"].isoformat() if k["date"] else ""})
    return out


# =====================================================================
# cache of confirmed matches
# =====================================================================

def load_cache():
    try:
        with open(MATCHES_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"checked": {}, "pairs": []}


def save_cache(cache):
    with open(MATCHES_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, indent=2, ensure_ascii=False)


def find_new_matches(kalshi, poly, cache, max_ai, client=None, days=DEFAULT_DAYS):
    """Ask Claude about candidate event pairs not checked before, soonest-settling first.
    Returns how many it asked."""
    asked = 0
    field = activity_field(poly)
    found = candidate_pairs(kalshi, poly)
    cands = prioritize(found, days=days, field=field)
    todo = sum(1 for k, p, _ in cands if f"{k['id']}|{p['id']}" not in cache["checked"])
    traded = f"with {field} on Polymarket US, " if field else ""
    print(f"  {len(found)} likely pair(s) by name and date; {len(cands)} {traded}settling within "
          f"{days or 'any number of'} days; {todo} not checked yet")
    if field is None:
        print("  (Polymarket US didn't report trading activity, so likely pairs are taken soonest first.)")
    failures_in_a_row = 0
    for k, p, score in cands:
        key = f"{k['id']}|{p['id']}"
        if key in cache["checked"]:
            continue
        if asked >= max_ai:
            print(f"  Reached --max-ai {max_ai}; the rest will be checked next run.")
            break
        if failures_in_a_row >= MAX_FAILURES_IN_A_ROW:
            print(f"  {failures_in_a_row} checks in a row couldn't connect. Your internet may be down; "
                  "stopping here. Everything matched so far is saved. Run again when you're back online.")
            break
        client = client or anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"].strip())
        try:
            add_team_sides(p)
            pairs = ask_claude_to_pair(client, k, p)
        except (anthropic.APIError, ValueError, requests.RequestException) as e:
            failures_in_a_row += 1 if isinstance(e, (anthropic.APIConnectionError, requests.RequestException)) else 0
            print(f"  Couldn't check {k['title']} / {p['title']}: {str(e)[:120]}")
            continue
        failures_in_a_row = 0
        asked += 1
        cache["checked"][key] = len(pairs)
        known = {(x["kalshi_ticker"], x["poly_slug"]) for x in cache["pairs"]}
        new = [x for x in pairs if (x["kalshi_ticker"], x["poly_slug"]) not in known]
        cache["pairs"].extend(new)
        save_cache(cache)                         # save after every check, so nothing is lost
        when = (k["date"] or p["date"])
        print(f"  {'Matched' if pairs else 'No match'}: {p['title']}"
              f"{' (' + when.strftime('%b %d') + ')' if when else ''}  {len(new)} new pair(s)")
    return asked


# =====================================================================
# prices and outputs
# =====================================================================

def kalshi_market(ticker, raw_by_ticker):
    """The market's details (status, result), from the event listing if we have it."""
    m = raw_by_ticker.get(ticker)
    if m is None:
        status, data = get_page(f"{rc.KALSHI_API}/markets/{ticker}", None)
        m = data.get("market") if status == 200 else None
    return m


def kalshi_levels(ob, side):
    """[(price in dollars, quantity)] from Kalshi's order book, old (cents) or new (dollars) format."""
    if ob.get(f"{side}_dollars"):
        return [(num(p), num(q)) for p, q in ob[f"{side}_dollars"] if num(p) is not None and num(q)]
    return [(num(p) / 100, num(q)) for p, q in (ob.get(side) or []) if num(p) is not None and num(q)]


def best_level(levels, highest=True):
    """Best price and the total quantity at that price, or (None, None)."""
    if not levels:
        return None, None
    px = max(p for p, _ in levels) if highest else min(p for p, _ in levels)
    return px, sum(q for p, q in levels if p == px)


def kalshi_book(ticker):
    """YES bid/ask and their sizes. Kalshi's book lists bids only: the YES ask is
    1 - (best NO bid), with that bid's size."""
    status, data = get_page(f"{rc.KALSHI_API}/markets/{ticker}/orderbook", None)
    ob = {}
    if status == 200 and isinstance(data, dict):
        ob = data.get("orderbook") or data.get("orderbook_fp") or data
    bid, bid_size = best_level(kalshi_levels(ob, "yes"))
    no_bid, ask_size = best_level(kalshi_levels(ob, "no"))
    time.sleep(QUOTE_PAUSE)
    if status == 200 and bid is None and no_bid is None and data and not os.path.exists(DEBUG_BOOK_FILE):
        try:                                     # save one example so the format can be checked
            with open(DEBUG_BOOK_FILE, "w", encoding="utf-8") as fh:
                json.dump({"ticker": ticker, "response": data}, fh, indent=1)
        except OSError:
            pass
    return status, {"yes_bid": bid, "yes_ask": None if no_bid is None else round(1 - no_bid, 4),
                    "bid_size": bid_size, "ask_size": ask_size, "fee_rate": rc.KALSHI_FEE_RATE}


def poly_book(slug):
    """Polymarket US YES bid/ask and sizes from its order book (falls back to best bid/offer)."""
    status, data = get_page(f"{rc.POLY_US_API}/v1/markets/{slug}/book", None)
    time.sleep(QUOTE_PAUSE)
    md = (data.get("marketData") or {}) if status == 200 and isinstance(data, dict) else {}
    if status == 200:
        lv = lambda xs: [(rc.amount(x.get("px")), num(x.get("qty"))) for x in xs or []
                         if rc.amount(x.get("px")) is not None and num(x.get("qty"))]
        bid, bid_size = best_level(lv(md.get("bids")))
        ask, ask_size = best_level(lv(md.get("offers")), highest=False)
        return status, {"yes_bid": bid, "yes_ask": ask, "bid_size": bid_size, "ask_size": ask_size,
                        "fee_rate": rc.POLY_FEE_RATE, "closed": md.get("state") == "MARKET_STATE_CLOSED"}
    status, data = get_page(f"{rc.POLY_US_API}/v1/markets/{slug}/bbo", None)
    time.sleep(QUOTE_PAUSE)
    md = (data.get("marketData") or {}) if status == 200 and isinstance(data, dict) else {}
    return status, {"yes_bid": rc.amount(md.get("bestBid")), "yes_ask": rc.amount(md.get("bestAsk")),
                    "bid_size": None, "ask_size": None, "fee_rate": rc.POLY_FEE_RATE, "closed": False}


def poly_quote(slug):
    """Kept for older code: prices only."""
    return poly_book(slug)


def liquidity(pa, pb):
    """'thin' if either side has no bid or ask, or a spread wider than THIN_SPREAD."""
    for q in (pa, pb):
        if q.get("yes_bid") is None or q.get("yes_ask") is None:
            return "thin"
        if q["yes_ask"] - q["yes_bid"] > THIN_SPREAD:
            return "thin"
    return "ok"


def hedge_size(h, pa, pb):
    """Contracts available for a hedge at the quoted prices: hedge 1 buys YES on Kalshi (its
    ask) and NO on Polymarket (= selling into its YES bid); hedge 2 is the reverse."""
    a, b = (pa.get("ask_size"), pb.get("bid_size")) if h == 1 else (pa.get("bid_size"), pb.get("ask_size"))
    return None if a is None or b is None else min(a, b)


def load_verdicts():
    """Latest rules-check verdict per pair from the log. Your own my_verdict beats the tool's."""
    out = {}
    try:
        with open(rc.LOG_FILE, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                v = (r.get("my_verdict") or "").strip() or (r.get("tool_verdict") or "").strip()
                if v:
                    out[(r.get("kalshi_id", ""), r.get("polymarket_id", ""))] = v
    except OSError:
        pass
    return out


def price_pairs(pairs, kalshi_events):
    """Every known pair with a status: priced, no quotes, or closed. Best first:
    liquid pairs by net edge, then thin ones, then unpriced."""
    raw = {m["id"]: m["raw"] for e in kalshi_events for m in e["markets"]}
    verdicts = load_verdicts()
    rows = []
    for i, p in enumerate(pairs, 1):
        if i % 10 == 0 or i == len(pairs):
            print(f"  priced {i} of {len(pairs)}...")
        row = {**p, "status": "", "liquidity": "", "kalshi_yes_bid": None, "kalshi_yes_ask": None,
               "poly_yes_bid": None, "poly_yes_ask": None, "best_hedge": "", "best_hedge_size": None,
               "kalshi_bid_size": None, "kalshi_ask_size": None, "poly_bid_size": None, "poly_ask_size": None,
               "best_gross_cents": None, "best_net_cents": None,
               "verdict": verdicts.get((p["kalshi_ticker"], p["poly_slug"]), "")}
        m = kalshi_market(p["kalshi_ticker"], raw)
        if not m or m.get("status", "active") not in ("active", "open", ""):
            row["status"] = "closed on Kalshi"
            rows.append(row)
            continue
        k_status, pa = kalshi_book(p["kalshi_ticker"])
        if k_status != 200 or (pa["yes_bid"] is None and pa["yes_ask"] is None):
            # no usable book: fall back to the market's own quotes (sizes unknown)
            pa = {"yes_bid": rc.kalshi_price(m, "yes_bid"), "yes_ask": rc.kalshi_price(m, "yes_ask"),
                  "bid_size": None, "ask_size": None, "fee_rate": rc.KALSHI_FEE_RATE}
        poly_status, pb = poly_book(p["poly_slug"])
        if poly_status != 200:
            row["status"] = f"Polymarket US price lookup failed (HTTP {poly_status})"
            rows.append(row)
            continue
        if pb.get("closed"):
            row["status"] = "closed on Polymarket US"
            rows.append(row)
            continue
        row.update({"kalshi_yes_bid": pa["yes_bid"], "kalshi_yes_ask": pa["yes_ask"],
                    "poly_yes_bid": pb["yes_bid"], "poly_yes_ask": pb["yes_ask"],
                    "kalshi_bid_size": pa.get("bid_size"), "kalshi_ask_size": pa.get("ask_size"),
                    "poly_bid_size": pb.get("bid_size"), "poly_ask_size": pb.get("ask_size")})
        costs, fees = rc.hedge_costs(pa, pb), rc.hedge_fees(pa, pb)
        nets = rc.net_edges_cents(costs, fees)
        best = max((h for h in (1, 2) if costs[h] is not None), key=lambda h: nets[h], default=None)
        if best is None:
            side = "Polymarket US" if pb.get("yes_bid") is None and pb.get("yes_ask") is None else (
                   "Kalshi" if pa.get("yes_bid") is None and pa.get("yes_ask") is None else "one side")
            row["status"] = f"no orders on {side}"
        else:
            row.update({"status": "priced", "liquidity": liquidity(pa, pb),
                        "best_hedge": "YES Kalshi + NO Polymarket" if best == 1 else "NO Kalshi + YES Polymarket",
                        "best_hedge_size": hedge_size(best, pa, pb),
                        "best_gross_cents": round((1 - costs[best]) * 100, 2),
                        "best_net_cents": nets[best]})
        rows.append(row)
    rank = lambda r: (0 if r["status"] == "priced" and r["liquidity"] == "ok" else
                      1 if r["status"] == "priced" else 2,
                      -(r["best_net_cents"] if r["best_net_cents"] is not None else -999))
    return sorted(rows, key=rank)


# ---------- settlements ----------

def load_settlements():
    try:
        with open(SETTLEMENTS_CSV, newline="", encoding="utf-8") as f:
            return {(r["kalshi_ticker"], r["poly_slug"]): r for r in csv.DictReader(f)}
    except OSError:
        return {}


def kalshi_result(ticker):
    """'1' (YES), '0' (NO), 'void', or '' if not settled yet."""
    status, data = get_page(f"{rc.KALSHI_API}/markets/{ticker}", None)
    m = (data.get("market") or {}) if status == 200 else {}
    res = str(m.get("result") or "").lower()
    if m.get("status") in ("settled", "finalized", "determined") or res in ("yes", "no"):
        return {"yes": "1", "no": "0"}.get(res, "void" if res else "")
    return ""


def poly_result(slug):
    """Settlement value as text ('1', '0', '0.5'), or '' if not settled yet."""
    status, data = get_page(f"{rc.POLY_US_API}/v1/markets/{slug}/settlement", None)
    if status != 200 or not isinstance(data, dict):
        return ""
    v = num(data.get("settlement", (data.get("market") or {}).get("settlement")))
    return "" if v is None else (str(int(v)) if v in (0, 1) else str(v))


def record_settlements(pairs, now=None):
    """For pairs whose event date has passed, record how each side settled. Returns the
    pairs newly settled on both sides."""
    now = now or datetime.now(timezone.utc)
    book = load_settlements()
    done_now = []
    for p in pairs:
        key = (p["kalshi_ticker"], p["poly_slug"])
        rec = book.get(key, {c: "" for c in SETTLEMENT_COLUMNS})
        if rec.get("kalshi_result") and rec.get("poly_result"):
            continue
        d = parse_date(p.get("event_date"))
        if d and d > now:
            continue
        k = rec.get("kalshi_result") or kalshi_result(p["kalshi_ticker"])
        pm = rec.get("poly_result") or poly_result(p["poly_slug"])
        time.sleep(QUOTE_PAUSE)
        if not (k or pm):
            continue
        rec.update({"kalshi_ticker": key[0], "poly_slug": key[1], "event": p.get("event", ""),
                    "kalshi_result": k, "poly_result": pm,
                    "same": "" if not (k and pm) else ("yes" if k == pm else "NO"),
                    "recorded_utc": now.isoformat(timespec="seconds")})
        book[key] = rec
        if k and pm:
            done_now.append(rec)
    if book:
        with open(SETTLEMENTS_CSV, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=SETTLEMENT_COLUMNS, extrasaction="ignore")
            w.writeheader()
            for r in book.values():
                w.writerow(r)
    return done_now


def upgrade_history_header():
    """Older history files had fewer columns: rewrite them with the current ones, keeping data."""
    if not os.path.exists(HISTORY_CSV):
        return
    with open(HISTORY_CSV, newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), [])
        if header == HISTORY_COLUMNS:
            return
        f.seek(0)
        old = list(csv.DictReader(f))
    with open(HISTORY_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in old:
            w.writerow({k: r.get(k, "") for k in HISTORY_COLUMNS})


def write_outputs(rows, when):
    with open(MATCHES_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=MATCH_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in MATCH_COLUMNS})
    with open(PAIRS_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["kalshi", "polymarket", "kalshi_pick", "poly_pick"])
        # only pairs not rules-checked yet, so a batch run never pays to check a pair twice
        for r in (r for r in rows if r["status"] == "priced" and not r.get("verdict")):
            w.writerow([r["kalshi_ticker"], f"https://polymarket.us/event/{r['poly_event']}", "",
                        r["poly_outcome"].split(" (team on contract")[0]])
    os.makedirs(os.path.dirname(HISTORY_CSV), exist_ok=True)
    upgrade_history_header()
    new = not os.path.exists(HISTORY_CSV)
    with open(HISTORY_CSV, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=HISTORY_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        for r in (r for r in rows if r["status"] == "priced"):
            w.writerow({"timestamp_utc": when.isoformat(timespec="seconds"),
                        **{k: ("" if r.get(k) is None else r.get(k)) for k in HISTORY_COLUMNS[1:]}})


def show_table(rows, top=20):
    priced = [r for r in rows if r["status"] == "priced"]
    thin = sum(1 for r in priced if r["liquidity"] == "thin")
    from collections import Counter
    other = Counter(r["status"] for r in rows if r["status"] != "priced")
    print(f"\n{len(rows)} matched pair(s): {len(priced)} priced ({len(priced) - thin} liquid, {thin} thin)"
          + "".join(f", {n} {why}" for why, n in other.items()))
    if not priced:
        return
    c = lambda x: "n/a" if x is None else f"{x * 100:.1f}"
    try:
        from rich.console import Console
        from rich.table import Table
        t = Table(title=f"Liquid pairs first, best net edge first (top {min(top, len(priced))} of {len(priced)})",
                  title_justify="left")
        for col, j in [("Event", "left"), ("Outcome", "left"), ("Kalshi bid/ask", "right"),
                       ("Poly bid/ask", "right"), ("Net ¢", "right"), ("Size", "right"),
                       ("Liquidity", "left"), ("Same bet?", "left")]:
            t.add_column(col, justify=j)
        for r in priced[:top]:
            net = r["best_net_cents"]
            style = ("dim" if r["liquidity"] == "thin" else
                     "bold green" if net is not None and net >= rc.MIN_EDGE_CENTS else "")
            v = r.get("verdict", "")
            same = ("yes" if v == "LIKELY_EQUIVALENT" else "mostly" if v == "EQUIVALENT_EXCEPT_EDGE_CASES"
                    else "NO" if v else "unchecked")
            size = r.get("best_hedge_size")
            t.add_row(r["event"][:34], r["kalshi_outcome"][:22],
                      f"{c(r['kalshi_yes_bid'])} / {c(r['kalshi_yes_ask'])}",
                      f"{c(r['poly_yes_bid'])} / {c(r['poly_yes_ask'])}",
                      f"{net:.1f}", "?" if size is None else f"{size:g}",
                      "thin" if r["liquidity"] == "thin" else "ok", same, style=style)
        Console().print(t)
    except ImportError:
        for r in priced[:top]:
            print(f"{r['event'][:40]:40} {r['kalshi_outcome'][:25]:25} net {r['best_net_cents']} {r['liquidity']}")
    print("Size = contracts available on both legs at those prices. Same bet? comes from the rules check "
          "(your my_verdict wins); 'unchecked' pairs haven't been rules-checked yet.")
    print("Net = edge after estimated Kalshi fees. Thin means a spread over 10¢ or a missing bid/ask, "
          "so the edge there means little. A positive net edge on a liquid pair is usually a rule "
          "difference or a stale quote: run the rules check before trusting it.")


# =====================================================================
# main
# =====================================================================

def main():
    ap = argparse.ArgumentParser(description="Find and price markets listed on both Kalshi and Polymarket US.")
    ap.add_argument("--prices-only", action="store_true", help="re-price known matches; no AI calls")
    ap.add_argument("--max-ai", type=int, default=25, help="most new event pairs Claude checks this run")
    ap.add_argument("--check", type=int, default=0, help="run the full rules check on the top N pairs")
    ap.add_argument("--days", type=int, default=DEFAULT_DAYS,
                    help=f"only match events settling within this many days (default {DEFAULT_DAYS}; 0 = any)")
    ap.add_argument("--pages", type=int, default=MAX_PAGES, help="most pages to read from each platform")
    args = ap.parse_args()

    needs_key = not args.prices_only or args.check
    if needs_key and not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        sys.exit('No API key found. Run:  $env:ANTHROPIC_API_KEY="your-key"')

    cache = load_cache()
    kalshi = []
    if not args.prices_only:
        print("Listing open Kalshi events...")
        kalshi = fetch_kalshi_events(args.pages)
        print(f"  {len(kalshi)} events")
        print("Listing open Polymarket US events...")
        poly = fetch_poly_events(args.pages)
        print(f"  {len(poly)} events")
        print("Finding events listed on both...")
        asked = find_new_matches(kalshi, poly, cache, args.max_ai, days=args.days)
        save_cache(cache)
        print(f"  Asked Claude about {asked} new event pair(s). {len(cache['pairs'])} matched market pair(s) known.")

    print("Pricing matched pairs...")
    when = datetime.now(timezone.utc)
    rows = price_pairs(cache["pairs"], kalshi)
    write_outputs(rows, when)
    show_table(rows)
    unchecked = sum(1 for r in rows if r["status"] == "priced" and not r.get("verdict"))
    print(f"\nSaved {MATCHES_CSV}, {PAIRS_CSV} and a snapshot in {HISTORY_CSV}")
    if unchecked:
        print(f"{unchecked} priced pair(s) haven't been rules-checked. To check them (about 3.5¢ each):\n"
              f"  python rules_checker.py --batch pairs_found.csv")

    settled = record_settlements(cache["pairs"], when)
    if settled:
        print(f"\n{len(settled)} pair(s) settled on both platforms since last run (see settlements.csv):")
        for r in settled:
            flag = "same" if r["same"] == "yes" else "SETTLED DIFFERENTLY"
            print(f"  {r['event'][:40]} / {r['kalshi_ticker']}: Kalshi {r['kalshi_result']}, "
                  f"Polymarket US {r['poly_result']}  -> {flag}")

    for r in [r for r in rows if r["status"] == "priced"][:args.check]:
        print(f"\n########## Rules check: {r['event']} / {r['kalshi_outcome']} ##########")
        try:
            rc.run_one(r["kalshi_ticker"], f"https://polymarket.us/event/{r['poly_event']}",
                       None, r["poly_outcome"].split(" (team on contract")[0], open_report=False)
        except (ValueError, requests.RequestException, anthropic.APIError) as e:
            print(f"Rules check failed: {e}")


if __name__ == "__main__":
    main()
