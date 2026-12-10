"""
Price-gap report: what the recorded history says about cross-platform gaps, for the write-up.

Reads history/prices.csv (the scanner's snapshots) and, for each kind of market, reports:
  - how many pairs and snapshots were recorded
  - how often a hedge showed any positive edge after estimated fees
  - how often that edge came with at least --min-size contracts on both legs
  - the biggest edges seen, and how long gaps lasted (consecutive snapshots)
  - typical spreads on each platform

Usage
  python price_history_report.py
  python price_history_report.py --min-size 20 --min-net 1
"""

import argparse
import csv
import os
import re
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
HISTORY_CSV = os.path.join(HERE, "history", "prices.csv")

CATEGORIES = [("KXHIGH", "temperature"), ("KXLOWT", "temperature"), ("KXRAIN", "rain"), ("KXBTC", "crypto"),
              ("KXETH", "crypto"), ("KXSOL", "crypto"), ("KXXRP", "crypto"), ("KXFED", "Fed / rates"),
              ("KXSENATE", "elections"), ("KXSCOURT", "Supreme Court"), ("KXNFL", "NFL"), ("KXNBA", "NBA"),
              ("KXITF", "tennis"), ("KXATP", "tennis"), ("KXWTA", "tennis"), ("KXPGA", "golf"),
              ("KXGOLF", "golf"), ("KXDPWORLDTOUR", "golf"), ("KXAAAGAS", "gas prices"), ("KXCHESS", "chess"),
              ("KXWORLDCHESS", "chess"), ("KXUECL", "soccer"), ("KXUEL", "soccer"), ("KXUCL", "soccer"),
              ("KXEPL", "soccer"), ("KXSAUDIPL", "soccer"), ("KXLALIGA", "soccer"), ("KXSERIEA", "soccer"),
              ("KXBUNDESLIGA", "soccer"), ("KXMLS", "soccer"), ("KXNHL", "NHL"), ("KXMLB", "MLB"),
              ("KXNCAA", "college sports")]


def category(ticker):
    for prefix, name in CATEGORIES:
        if ticker.startswith(prefix):
            return name
    m = re.match(r"KX([A-Z]+)", ticker)
    return m.group(1).lower() if m else "other"


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def median(xs):
    xs = sorted(xs)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2


def longest_run(flags):
    best = cur = 0
    for f in flags:
        cur = cur + 1 if f else 0
        best = max(best, cur)
    return best


def analyze(rows, min_net=0.0, min_size=20):
    by_pair = defaultdict(list)
    for r in rows:
        by_pair[(r["kalshi_ticker"], r["poly_slug"])].append(r)
    cats = defaultdict(lambda: {"pairs": 0, "snapshots": 0, "positive": 0, "positive_sized": 0,
                                "max_net": None, "max_net_pair": "", "longest_gap": 0,
                                "k_spreads": [], "p_spreads": []})
    for (k, p), snaps in by_pair.items():
        snaps.sort(key=lambda r: r["timestamp_utc"])
        c = cats[category(k)]
        c["pairs"] += 1
        flags = []
        for r in snaps:
            net, size = num(r.get("best_net_cents")), num(r.get("best_hedge_size"))
            c["snapshots"] += 1
            pos = net is not None and net > min_net
            sized = pos and size is not None and size >= min_size
            c["positive"] += pos
            c["positive_sized"] += sized
            flags.append(sized)
            if net is not None and (c["max_net"] is None or net > c["max_net"]):
                c["max_net"], c["max_net_pair"] = net, k
            for side, key in (("kalshi", "k_spreads"), ("poly", "p_spreads")):
                b, a = num(r.get(f"{side}_yes_bid")), num(r.get(f"{side}_yes_ask"))
                if b is not None and a is not None:
                    c[key].append((a - b) * 100)
        c["longest_gap"] = max(c["longest_gap"], longest_run(flags))
    return dict(cats)


def main():
    ap = argparse.ArgumentParser(description="Summarize recorded cross-platform price gaps.")
    ap.add_argument("--min-net", type=float, default=0.0, help="count edges above this many cents (default 0)")
    ap.add_argument("--min-size", type=float, default=20, help="contracts needed on both legs (default 20)")
    args = ap.parse_args()
    try:
        with open(HISTORY_CSV, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        raise SystemExit("No history yet. Run scanner.py first.")
    cats = analyze(rows, args.min_net, args.min_size)
    stamps = sorted({r["timestamp_utc"] for r in rows})
    print(f"{len(rows)} snapshots of {sum(c['pairs'] for c in cats.values())} pairs, "
          f"{stamps[0][:16]} to {stamps[-1][:16]} UTC ({len(stamps)} runs)\n")
    pct = lambda a, b: f"{a / b:.1%}" if b else "n/a"
    print(f"{'Category':16}{'Pairs':>6}{'Snaps':>7}{'Edge>' + format(args.min_net, 'g') + '¢':>10}"
          f"{'& size':>9}{'Best ¢':>8}{'Longest':>9}{'K spread':>10}{'P spread':>10}")
    for name, c in sorted(cats.items(), key=lambda kv: -kv[1]["snapshots"]):
        ks, ps = median(c["k_spreads"]), median(c["p_spreads"])
        print(f"{name[:15]:16}{c['pairs']:>6}{c['snapshots']:>7}{pct(c['positive'], c['snapshots']):>10}"
              f"{pct(c['positive_sized'], c['snapshots']):>9}"
              f"{'' if c['max_net'] is None else format(c['max_net'], '.1f'):>8}{c['longest_gap']:>9}"
              f"{'' if ks is None else format(ks, '.1f'):>10}{'' if ps is None else format(ps, '.1f'):>10}")
    print(f"\nEdge = net after estimated fees. '& size' also needs {args.min_size:g}+ contracts on both legs. "
          "Longest = most snapshots in a row with a sized edge (one snapshot is about 15 minutes). "
          "Spreads are medians, in cents.")


if __name__ == "__main__":
    main()
