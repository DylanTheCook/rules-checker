"""Best price finder: for each market listed on both Kalshi and Polymarket US, which
platform is cheaper for buying YES, and which for buying NO, after estimated fees.

It reads the prices the scanner saved last time (matches.csv), so it costs nothing and
needs no API key. Run the scanner (python scanner.py --prices-only) first for fresh prices.

    python best_price.py                 the biggest price differences right now
    python best_price.py bitcoin         only markets whose names contain all these words
    python best_price.py nfl --side no   compare buying NO
"""
import argparse
import csv
import json
import os

import rules_checker as rc
import scanner as sc

PLATFORMS = ("Kalshi", "Polymarket US")
SMALL_SIZE = 10        # fewer contracts than this at the best price is flagged as "small"


def num(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


def load_rows(matches_csv=None, matches_json=None):
    """The scanner's last price snapshot, one dict per matched pair, with the Polymarket
    event id (for links) filled in from the match cache."""
    matches_csv = matches_csv or sc.MATCHES_CSV
    matches_json = matches_json or sc.MATCHES_FILE
    try:
        with open(matches_csv, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except OSError:
        return []
    events = {}
    try:
        with open(matches_json, encoding="utf-8") as f:
            for p in json.load(f).get("pairs", []):
                events[(p.get("kalshi_ticker"), p.get("poly_slug"))] = p.get("poly_event", "")
    except (OSError, ValueError):
        pass
    for r in rows:
        r.setdefault("poly_event", "")
        r["poly_event"] = r["poly_event"] or events.get((r.get("kalshi_ticker"), r.get("poly_slug")), "")
    return rows


def kalshi_url(ticker):
    """Kalshi opens a market's series page from its first ticker segment."""
    return f"https://kalshi.com/markets/{ticker.split('-')[0].lower()}" if ticker else ""


def poly_url(event):
    return f"https://polymarket.us/event/{event}" if event else ""


def offers(r):
    """What it costs to buy each side on each platform, and how many contracts are there.
    Buying NO costs 1 - the YES bid (you take the other side of a YES buyer)."""
    def no_price(bid):
        return None if bid is None else round(1 - bid, 4)
    def spread(bid, ask):
        return None if bid is None or ask is None else round(ask - bid, 4)
    k_bid, k_ask = num(r.get("kalshi_yes_bid")), num(r.get("kalshi_yes_ask"))
    p_bid, p_ask = num(r.get("poly_yes_bid")), num(r.get("poly_yes_ask"))
    ks, ps = spread(k_bid, k_ask), spread(p_bid, p_ask)
    return {
        "YES": {"Kalshi": (k_ask, num(r.get("kalshi_ask_size")), ks),
                "Polymarket US": (p_ask, num(r.get("poly_ask_size")), ps)},
        "NO": {"Kalshi": (no_price(k_bid), num(r.get("kalshi_bid_size")), ks),
               "Polymarket US": (no_price(p_bid), num(r.get("poly_bid_size")), ps)},
    }


def compare_side(quotes, rates):
    """Pick the cheaper platform for one side, counting estimated fees.
    quotes: {platform: (price, size, spread)}; rates: {platform: fee rate}.

    A platform whose bid/ask spread is wider than the scanner's THIN_SPREAD (or that has
    only one side quoted) isn't a real market: its offer is often a placeholder like 99c.
    A saving is only claimed when both platforms are real markets."""
    legs = {}
    for plat, (price, size, spread) in quotes.items():
        if price is None or not 0 < price < 1:
            continue
        fee = rc.leg_fee(price, rates.get(plat, 0))
        legs[plat] = {"price": price, "fee": round(fee, 4), "all_in": round(price + fee, 4), "size": size,
                      "wide": spread is None or spread > sc.THIN_SPREAD}
    if not legs:
        return None
    real = [p for p in legs if not legs[p]["wide"]] or list(legs)
    best = min(real, key=lambda p: legs[p]["all_in"])
    other = next((p for p in legs if p != best), None)
    comparable = other is not None and not legs[best]["wide"] and not legs[other]["wide"]
    saving = round((legs[other]["all_in"] - legs[best]["all_in"]) * 100, 2) if comparable else None
    size = legs[best]["size"]
    return {"best": best, "other": other, "legs": legs, "saving_cents": saving, "comparable": comparable,
            "small": size is not None and size < SMALL_SIZE}


def best_prices(rows, kalshi_rate=None, poly_rate=None):
    """One entry per priced pair, with the cheaper platform for YES and for NO."""
    rates = {"Kalshi": rc.KALSHI_FEE_RATE if kalshi_rate is None else kalshi_rate,
             "Polymarket US": rc.POLY_FEE_RATE if poly_rate is None else poly_rate}
    out = []
    for r in rows:
        if r.get("status") != "priced":
            continue
        q = offers(r)
        yes, no = compare_side(q["YES"], rates), compare_side(q["NO"], rates)
        if not (yes or no):
            continue
        out.append({
            "event": r.get("event", ""), "event_date": r.get("event_date", ""),
            "kalshi_ticker": r.get("kalshi_ticker", ""), "kalshi_outcome": r.get("kalshi_outcome", ""),
            "poly_slug": r.get("poly_slug", ""), "poly_outcome": r.get("poly_outcome", ""),
            "kalshi_url": kalshi_url(r.get("kalshi_ticker", "")), "poly_url": poly_url(r.get("poly_event", "")),
            "verdict": r.get("verdict", ""), "liquidity": r.get("liquidity", ""),
            "YES": yes, "NO": no,
        })
    return out


def search(items, query):
    """Items whose event or outcome names contain every word in the query (any order)."""
    words = [w for w in (query or "").lower().split() if w]
    if not words:
        return list(items)
    def text(i):
        return " ".join([i["event"], i["kalshi_outcome"], i["poly_outcome"], i["kalshi_ticker"]]).lower()
    return [i for i in items if all(w in text(i) for w in words)]


def rank(s):
    """0 = real saving with enough contracts, 1 = real saving but small size,
    2 = only one platform is a real market, 3 = only one platform quotes at all."""
    if s["other"] is None:
        return 3
    if not s["comparable"]:
        return 2
    return 1 if s["small"] else 0


def by_saving(items, side):
    """Real savings with enough contracts first, largest first; then small sizes; then the rest."""
    def key(i):
        s = i[side]
        return (rank(s), -(s["saving_cents"] if s["saving_cents"] is not None else -1))
    return sorted((i for i in items if i.get(side)), key=key)


def cents(x):
    return "-" if x is None else f"{x * 100:.1f}¢"


def describe(i, side):
    s = i[side]
    best = s["legs"][s["best"]]
    size = "" if best["size"] is None else f", {best['size']:g} available" + (" (small)" if s["small"] else "")
    if s["other"] is None:
        return f"only {s['best']} has an offer: {cents(best['all_in'])}{size}"
    other = s["legs"][s["other"]]
    if not s["comparable"]:
        thin = [p for p in (s["best"], s["other"]) if s["legs"][p]["wide"]]
        return (f"not comparable: {' and '.join(thin)} has no real market (wide spread); "
                f"{s['best']} {cents(best['all_in'])}, {s['other']} {cents(other['all_in'])}")
    if s["saving_cents"] < 0.05:
        return f"same price on both: {cents(best['all_in'])}"
    return (f"{s['best']} {cents(best['all_in'])} vs {s['other']} {cents(other['all_in'])} "
            f"(save {s['saving_cents']:.1f}¢{size})")


def main():
    ap = argparse.ArgumentParser(description="Which platform is cheaper for YES or NO on matched markets.")
    ap.add_argument("words", nargs="*", help="only markets whose names contain these words")
    ap.add_argument("--side", choices=["yes", "no"], default="yes")
    ap.add_argument("--top", type=int, default=20)
    a = ap.parse_args()
    side = a.side.upper()
    rows = load_rows()
    if not rows:
        print("No price snapshot yet. Run: python scanner.py --prices-only")
        return
    items = by_saving(search(best_prices(rows), " ".join(a.words)), side)
    if not items:
        print("No priced market matches those words.")
        return
    print(f"Buying {side}: cheaper platform after estimated fees (prices from your last scan)\n")
    for i in items[:a.top]:
        outcome = i["kalshi_outcome"] if i["kalshi_outcome"] == i["poly_outcome"] else \
            f"{i['kalshi_outcome']} / {i['poly_outcome']}"
        flag = "  [rules differ: check before trading]" if i["verdict"] in ("RISKY", "NOT_COMPARABLE") else ""
        print(f"{i['event']} - {outcome}{flag}\n    {describe(i, side)}")
    print(f"\n{len(items)} market(s). Fees are estimates; prices move, so confirm on the platform.")


if __name__ == "__main__":
    main()
