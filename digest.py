"""
Daily digest: turns the data you're collecting into posts, so findings reach people.

Reads what the other tools have saved (nothing is downloaded, no AI calls):
  matches.csv, history/prices.csv     price gaps and how many had real size
  runs/*.json, comparison_log_v2.csv  rule differences found by the rules checker
  settlements.csv                     pairs that settled differently on the two platforms
  weather/backtest_results.csv        weather model vs market, if you've run the backtest

Writes digest/<date>.md with:
  - an X post (280 characters or less), built around the most interesting finding
  - a longer post for Reddit or Discord
  - the day's numbers

Usage
  python digest.py              last 24 hours (rule differences: last 7 days)
  python digest.py --days 3

Read it before posting: you decide what goes out under your name.
"""

import argparse
import csv
import glob
import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from price_history_report import category

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "digest")
X_LIMIT = 280
SEVERITY_RANK = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}


def read_csv(path):
    try:
        with open(path, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    except OSError:
        return []


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def when(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except ValueError:
        return None


def clip(text, limit):
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip(" ,;:") + "…"


def name_sides(text, a, b):
    """Swap the rules checker's 'Market A' / 'B' wording for the platform names."""
    text = re.sub(r"\b[Mm]arket A\b", a, text)
    text = re.sub(r"\b[Mm]arket B\b", b, text)
    verbs = r"(?=(?:'s| resolves| pays| reads| needs| settles| would| uses| follows| says| is| has| gives))"
    text = re.sub(r"\bA" + verbs, a, text)
    text = re.sub(r"\bB" + verbs, b, text)
    text = re.sub(r"\bA(?= [a-z]+s\b)", a, text)            # 'A lumps ...', 'B treats ...'
    return re.sub(r"\bB(?= [a-z]+s\b)", b, text)


def first_clause(text, limit):
    """The first sentence, or its first clause, ending with a period, within `limit` characters.
    Returns '' if even the first clause is too long."""
    first = re.split(r"(?<=[.!?])\s+", " ".join(str(text).split()))[0].rstrip(".")
    if len(first) + 1 <= limit:
        return first + "."
    for m in re.finditer(r",|;| which | while | but | regardless", first):
        cut = first[:m.start()].rstrip(" ,;")
        if len(cut) + 1 <= limit and len(cut) > 20:
            best = cut
    try:
        return best + "."
    except NameError:
        return ""


def clip_sentences(text, limit):
    """As many whole sentences as fit in `limit` characters (at least a clipped first one)."""
    sentences = re.split(r"(?<=[.!?])\s+", " ".join(str(text).split()))
    out = ""
    for sent in sentences:
        if len(out) + len(sent) + (1 if out else 0) > limit:
            break
        out = f"{out} {sent}".strip()
    return out or clip(sentences[0], limit)


def short_market(title):
    """'BTC price on Jan 1, 2027? (outcome label: "45,000 to 49,999.99")' -> shorter form."""
    t = str(title).split(" (outcome label:")[0].split(" (team on contract")[0]
    return clip(t.rstrip("?"), 70)


# =====================================================================
# gathering findings
# =====================================================================

def gap_stats(history, since, min_size=20):
    rows = [r for r in history if (when(r.get("timestamp_utc")) or since) >= since]
    pairs = {(r["kalshi_ticker"], r["poly_slug"]) for r in rows}
    positive = [r for r in rows if (num(r.get("best_net_cents")) or -1) > 0]
    sized = [r for r in positive if (num(r.get("best_hedge_size")) or 0) >= min_size]
    best = max(sized, key=lambda r: num(r["best_net_cents"]), default=None)
    return {"snapshots": len(rows), "pairs": len(pairs), "positive": len(positive), "sized": len(sized),
            "best": best, "categories": Counter(category(k) for k, _ in pairs)}


def rule_differences(runs_dir, since):
    """Notable differences from recent rules checks: one per kind of market, most severe first."""
    found = []
    for path in glob.glob(os.path.join(runs_dir, "*.json")):
        try:
            with open(path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if (when(d.get("timestamp_utc")) or since) < since:
            continue
        a, b = d.get("market_a", {}), d.get("market_b", {})
        pa, pb = a.get("platform", "Kalshi"), b.get("platform", "Polymarket")
        for diff in (d.get("result") or {}).get("differences", []):
            sev = str(diff.get("severity", "")).upper()
            topic = diff.get("topic", "")
            if sev not in ("HIGH", "MEDIUM") or "which side" in topic.lower():
                continue                       # 'which side' notes came from a since-fixed data gap
            found.append({"severity": sev, "topic": topic,
                          "scenario": name_sides(diff.get("scenario", ""), pa, pb),
                          "a": name_sides(diff.get("a", ""), pa, pb), "b": name_sides(diff.get("b", ""), pa, pb),
                          "market": short_market(a.get("title", "")), "platform_a": a.get("platform", "Kalshi"),
                          "platform_b": b.get("platform", "Polymarket"), "category": category(a.get("id", "")),
                          "verdict": (d.get("result") or {}).get("verdict", "")})
    found.sort(key=lambda x: (SEVERITY_RANK[x["severity"]], x["category"]))
    seen, picked = set(), []
    for f in found:
        if f["category"] not in seen:
            seen.add(f["category"])
            picked.append(f)
    return picked, len(found)


def settled_differently(settlements, since):
    recent = [r for r in settlements if (when(r.get("recorded_utc")) or since) >= since
              and r.get("kalshi_result") and r.get("poly_result")]
    return [r for r in recent if r.get("same") == "NO"], len(recent)


def weather_model(rows):
    """Brier scores per decision time from the weather backtest, if it has been run."""
    out = {}
    for name in sorted({r["decision"] for r in rows}):
        rs = [r for r in rows if r["decision"] == name]
        won = [num(r["won"]) for r in rs]
        bm = sum((num(r["model_prob"]) - w) ** 2 for r, w in zip(rs, won)) / len(rs)
        bk = sum((num(r["market_prob"]) - w) ** 2 for r, w in zip(rs, won)) / len(rs)
        out[name] = {"ranges": len(rs), "model": bm, "market": bk}
    return out


def gather(base, now, days=1, rule_days=7):
    since, rule_since = now - timedelta(days=days), now - timedelta(days=rule_days)
    diffs, n_diffs = rule_differences(os.path.join(base, "runs"), rule_since)
    mismatched, n_settled = settled_differently(read_csv(os.path.join(base, "settlements.csv")), since)
    return {
        "now": now, "days": days, "rule_days": rule_days,
        "gaps": gap_stats(read_csv(os.path.join(base, "history", "prices.csv")), since),
        "matched": len(read_csv(os.path.join(base, "matches.csv"))),
        "diffs": diffs, "n_diffs": n_diffs,
        "mismatched": mismatched, "n_settled": n_settled,
        "weather": weather_model(read_csv(os.path.join(base, "weather", "backtest_results.csv"))),
    }


# =====================================================================
# writing
# =====================================================================

def x_post(f):
    """The single most interesting finding, in 280 characters or less."""
    if f["mismatched"]:
        r = f["mismatched"][0]
        res = lambda v: {"1": "YES", "0": "NO"}.get(str(v), str(v))
        text = (f"Same market, different payout: \"{clip(r.get('event', ''), 80)}\" settled "
                f"{res(r['kalshi_result'])} on Kalshi and {res(r['poly_result'])} on Polymarket US. "
                "Hold YES on one and NO on the other, and you lose both. Always read the fine print.")
        return clip(text, X_LIMIT)
    if f["diffs"]:
        d = f["diffs"][0]
        # What each rulebook actually says. The checker's scenarios are hypothetical examples,
        # so they're never stated as fact in a post.
        topic = d["topic"].rstrip(".").lower()
        tail = " Read the fine print before you hedge."
        name = d["market"] if len(d["market"]) <= 60 else ""   # long names are left out, not cut
        heads = ([f"Same market, different rules. \"{name}\": Kalshi and Polymarket US differ on {topic}. "]
                 if name else []) + [f"Same market, different rules: Kalshi and Polymarket US differ on {topic}. ",
                                     f"Kalshi and Polymarket US differ on {topic}. "]
        for head in heads:                       # longest opening that still fits both sides
            room = X_LIMIT - len(head) - len(tail) - len("Kalshi:  Polymarket US: ")
            b_text = first_clause(d["b"], room // 2) or first_clause(d["b"], room - 40)
            a_text = first_clause(d["a"], room - len(b_text)) if b_text else ""
            if a_text and b_text:
                return f"{head}Kalshi: {a_text} Polymarket US: {b_text}{tail}"
        return heads[-1] + tail.strip()
    g = f["gaps"]
    if g["snapshots"]:
        share = g["sized"] / g["snapshots"]
        return clip(f"Tracked {g['pairs']} markets listed on both Kalshi and Polymarket US. After fees, "
                    f"{share:.0%} of price checks showed a gap you could trade with real size. "
                    "These markets are priced tightly against each other.", X_LIMIT)
    return "No findings yet. Run the scanner and the rules checker first."


def long_post(f):
    g, lines = f["gaps"], []
    lines.append("**What I'm tracking:** markets listed on both Kalshi and Polymarket US, matched "
                 "automatically, with their rulebooks compared and prices recorded every 15 minutes.")
    if g["snapshots"]:
        cats = ", ".join(f"{n} {c}" for c, n in g["categories"].most_common(5))
        lines.append(f"\n**Prices (last {f['days']} day{'s' if f['days'] != 1 else ''}):** {g['snapshots']} price "
                     f"checks across {g['pairs']} pairs ({cats}). {g['positive']} showed a positive edge after "
                     f"estimated fees, and {g['sized']} of those had at least 20 contracts on both sides.")
        if g["best"]:
            b = g["best"]
            lines.append(f"Best one: {b['kalshi_ticker']} at {num(b['best_net_cents']):.1f}¢ net "
                         f"with {num(b['best_hedge_size']):g} contracts.")
        else:
            lines.append("In other words: where there's real size, the two platforms agree within fees.")
    if f["diffs"]:
        lines.append(f"\n**Rule differences found (last {f['rule_days']} days):**")
        for d in f["diffs"][:5]:
            lines.append(f"- {d['market']} ({d['severity'].lower()} risk): {d['topic'].rstrip('.')}. "
                         f"Kalshi: {clip_sentences(d['a'], 200)} Polymarket US: {clip_sentences(d['b'], 200)} "
                         f"Hypothetical example: {clip_sentences(d['scenario'], 220)}")
    if f["n_settled"]:
        if f["mismatched"]:
            lines.append(f"\n**Settled differently:** {len(f['mismatched'])} of {f['n_settled']} pairs that "
                         "settled recently paid out differently on the two platforms:")
            for r in f["mismatched"][:5]:
                lines.append(f"- {r.get('event', '')}: Kalshi {r['kalshi_result']}, Polymarket US {r['poly_result']}")
        else:
            lines.append(f"\n**Settlements:** all {f['n_settled']} pairs that settled recently paid out the same "
                         "on both platforms.")
    if f["weather"]:
        lines.append("\n**Weather model vs the market** (backtest on settled Kalshi markets, Brier score, lower is better):")
        for name, w in f["weather"].items():
            verdict = "model ahead" if w["model"] < w["market"] else "market ahead"
            lines.append(f"- {name}: model {w['model']:.4f} vs market {w['market']:.4f} over {w['ranges']} ranges ({verdict})")
    lines.append("\nNot financial advice. Happy to share how it works.")
    return "\n".join(lines)


def write_digest(f, out_dir=OUT):
    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, f"{f['now']:%Y-%m-%d}.md")
    xp = x_post(f)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(f"# Digest {f['now']:%Y-%m-%d}\n\n## X post ({len(xp)}/{X_LIMIT} characters)\n\n{xp}\n\n"
                 f"## Longer post (Reddit / Discord)\n\n{long_post(f)}\n")
    return path, xp


def main():
    ap = argparse.ArgumentParser(description="Write a post-ready digest of the latest findings.")
    ap.add_argument("--days", type=int, default=1, help="price and settlement window in days (default 1)")
    ap.add_argument("--rule-days", type=int, default=7, help="rule-difference window in days (default 7)")
    args = ap.parse_args()
    f = gather(HERE, datetime.now(timezone.utc), args.days, args.rule_days)
    path, xp = write_digest(f)
    print(f"X post ({len(xp)} characters):\n\n{xp}\n\nFull digest with the longer post: {path}")
    print("Read it before posting; edit anything that isn't how you'd say it.")


if __name__ == "__main__":
    main()
