"""Matched-market data feed: one file listing every market that's on both Kalshi and
Polymarket US, with current prices, the cheaper platform for YES and NO, the rules-check
result, and how each side settled. This is the file you'd sell or share as a sample.

    python feed.py            writes feed/matched_markets_<date>.csv, feed/latest.csv, feed/latest.json
    python feed.py --sample   also writes feed/sample.csv (first 15 liquid rows, for a free sample)

No API key or internet needed: it uses what the scanner and rules checker already saved.
"""
import argparse
import csv
import json
import os
from datetime import datetime, timezone

import best_price as bp
import rules_checker as rc
import scanner as sc

FEED_DIR = os.path.join(sc.HERE, "feed")
FEED_COLUMNS = [
    "event", "event_date", "kalshi_ticker", "kalshi_outcome", "kalshi_url",
    "poly_slug", "poly_outcome", "poly_url", "status", "liquidity",
    "kalshi_yes_bid", "kalshi_yes_ask", "kalshi_bid_size", "kalshi_ask_size",
    "poly_yes_bid", "poly_yes_ask", "poly_bid_size", "poly_ask_size",
    "cheaper_yes", "yes_saving_cents", "cheaper_no", "no_saving_cents",
    "rules_verdict", "rules_high", "rules_medium", "rules_note",
    "kalshi_settled", "poly_settled", "settled_same", "updated_utc",
]
# What each column means, shown on the data page and in feed/README.txt.
COLUMN_NOTES = {
    "event": "Event name (Polymarket US wording)",
    "event_date": "When the event settles (UTC)",
    "kalshi_ticker": "Kalshi market ticker",
    "kalshi_outcome": "The outcome as Kalshi names it",
    "kalshi_url": "Link to the market's series on Kalshi",
    "poly_slug": "Polymarket US market id",
    "poly_outcome": "The outcome as Polymarket US names it",
    "poly_url": "Link to the event on Polymarket US",
    "status": "priced, or why it isn't (closed, no orders on one side)",
    "liquidity": "ok, or thin if a side has a spread over 10 cents",
    "kalshi_yes_bid": "Best YES bid on Kalshi (dollars)",
    "kalshi_yes_ask": "Best YES ask on Kalshi (dollars)",
    "kalshi_bid_size": "Contracts at Kalshi's best YES bid",
    "kalshi_ask_size": "Contracts at Kalshi's best YES ask",
    "poly_yes_bid": "Best YES bid on Polymarket US (dollars)",
    "poly_yes_ask": "Best YES ask on Polymarket US (dollars)",
    "poly_bid_size": "Contracts at Polymarket US's best YES bid",
    "poly_ask_size": "Contracts at Polymarket US's best YES ask",
    "cheaper_yes": "Cheaper platform to buy YES after estimated fees (blank if not comparable)",
    "yes_saving_cents": "How much cheaper, in cents per contract",
    "cheaper_no": "Cheaper platform to buy NO after estimated fees (blank if not comparable)",
    "no_saving_cents": "How much cheaper, in cents per contract",
    "rules_verdict": "Rules check: LIKELY_EQUIVALENT, EQUIVALENT_EXCEPT_EDGE_CASES, RISKY or NOT_COMPARABLE",
    "rules_high": "Number of high-severity rule differences found",
    "rules_medium": "Number of medium-severity rule differences found",
    "rules_note": "Reviewer's note on the main difference, if any",
    "kalshi_settled": "How Kalshi settled: 1 (YES), 0 (NO), void, or blank if not yet",
    "poly_settled": "How Polymarket US settled: 1, 0, 0.5, or blank if not yet",
    "settled_same": "yes, NO (settled differently), or blank",
    "updated_utc": "When these prices were taken",
}
assert set(COLUMN_NOTES) == set(FEED_COLUMNS)


def load_rule_checks(log_file=None):
    """Latest rules check per pair: verdict (your own my_verdict wins), counts and note."""
    out = {}
    try:
        with open(log_file or rc.LOG_FILE, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                verdict = (r.get("my_verdict") or "").strip() or (r.get("tool_verdict") or "").strip()
                if not verdict:
                    continue
                out[(r.get("kalshi_id", ""), r.get("polymarket_id", ""))] = {
                    "rules_verdict": verdict, "rules_high": r.get("high", ""),
                    "rules_medium": r.get("medium", ""), "rules_note": public_note(r.get("notes", ""))}
    except OSError:
        pass
    return out


def public_note(note):
    """Your notes, minus bracketed tags like [Claude review], trimmed to one short paragraph."""
    note = (note or "").strip()
    while note.startswith("["):
        end = note.find("]")
        if end < 0:
            break
        note = note[end + 1:].strip()
    return note if len(note) <= 300 else note[:297].rsplit(" ", 1)[0] + "..."


def build_feed(rows, checks, settlements, when):
    """One feed row per matched pair, priced pairs first."""
    best = {(i["kalshi_ticker"], i["poly_slug"]): i for i in bp.best_prices(rows)}
    out = []
    for r in rows:
        key = (r.get("kalshi_ticker", ""), r.get("poly_slug", ""))
        b = best.get(key) or {}
        s = settlements.get(key) or {}
        row = {c: r.get(c, "") for c in FEED_COLUMNS}
        row.update({"kalshi_url": bp.kalshi_url(key[0]), "poly_url": bp.poly_url(r.get("poly_event", "")),
                    "updated_utc": when.isoformat(timespec="seconds")})
        for side in ("YES", "NO"):
            c = b.get(side)
            ok = c and c["comparable"]
            row[f"cheaper_{side.lower()}"] = c["best"] if ok else ""
            row[f"{side.lower()}_saving_cents"] = c["saving_cents"] if ok else ""
        check = checks.get(key) or {"rules_verdict": r.get("verdict", "")}
        row.update({k: check.get(k, "") for k in ("rules_verdict", "rules_high", "rules_medium", "rules_note")})
        row.update({"kalshi_settled": s.get("kalshi_result", ""), "poly_settled": s.get("poly_result", ""),
                    "settled_same": s.get("same", "")})
        out.append(row)
    order = {"priced": 0}
    return sorted(out, key=lambda x: (order.get(x["status"], 1), x["liquidity"] != "ok", x["event_date"]))


def write_feed(feed, when, folder=FEED_DIR, sample=False):
    os.makedirs(folder, exist_ok=True)
    dated = os.path.join(folder, f"matched_markets_{when:%Y-%m-%d}.csv")
    written = []
    for path in (dated, os.path.join(folder, "latest.csv")):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FEED_COLUMNS)
            w.writeheader()
            w.writerows(feed)
        written.append(path)
    with open(os.path.join(folder, "latest.json"), "w", encoding="utf-8") as f:
        json.dump({"updated_utc": when.isoformat(timespec="seconds"), "count": len(feed),
                   "columns": COLUMN_NOTES, "markets": feed}, f, indent=1, ensure_ascii=False)
    written.append(os.path.join(folder, "latest.json"))
    with open(os.path.join(folder, "README.txt"), "w", encoding="utf-8") as f:
        f.write("Matched markets: Kalshi and Polymarket US\n\nColumns:\n")
        f.writelines(f"  {c}: {COLUMN_NOTES[c]}\n" for c in FEED_COLUMNS)
        f.write("\nPrices are a snapshot and fees are estimates. Not financial advice. "
                "Not affiliated with Kalshi or Polymarket.\n")
    if sample:
        path = os.path.join(folder, "sample.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FEED_COLUMNS)
            w.writeheader()
            w.writerows(sample_rows(feed))
        written.append(path)
    return written


def sample_rows(feed, n=15):
    """A free sample: liquid priced rows, mixing categories so it isn't all one event."""
    liquid = [r for r in feed if r["status"] == "priced" and r["liquidity"] == "ok"]
    picked, seen = [], {}
    for r in liquid:                      # at most 3 rows per event first
        if seen.get(r["event"], 0) < 3:
            picked.append(r)
            seen[r["event"]] = seen.get(r["event"], 0) + 1
        if len(picked) == n:
            break
    return picked


def snapshot_time(path=None):
    """When matches.csv was last written: that's when the prices are from."""
    try:
        return datetime.fromtimestamp(os.path.getmtime(path or sc.MATCHES_CSV), timezone.utc)
    except OSError:
        return datetime.now(timezone.utc)


def main():
    ap = argparse.ArgumentParser(description="Write the matched-market data feed.")
    ap.add_argument("--sample", action="store_true", help="also write a free 15-row sample")
    a = ap.parse_args()
    rows = bp.load_rows()
    if not rows:
        print("No matched markets yet. Run: python scanner.py --prices-only")
        return
    when = snapshot_time()
    feed = build_feed(rows, load_rule_checks(), sc.load_settlements(), when)
    paths = write_feed(feed, when, sample=a.sample)
    priced = sum(1 for r in feed if r["status"] == "priced")
    checked = sum(1 for r in feed if r["rules_verdict"])
    print(f"{len(feed)} matched markets ({priced} priced, {checked} rules-checked), prices from "
          f"{when:%b %d %H:%M} UTC.\nSaved: " + ", ".join(os.path.relpath(p, sc.HERE) for p in paths))


if __name__ == "__main__":
    main()
