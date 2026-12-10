"""Alerts: tells you (and optionally a Discord channel) when something changes in the
markets that are on both Kalshi and Polymarket US.

Alert types:
  new market       a market newly found on both platforms
  closing soon     a matched market settles within the next 24 hours
  price gap        one platform is at least 3 cents cheaper for YES or NO, with 10+ contracts
  rules differ     a rules check found the two markets' rules differ in a way that matters
  settled apart    the two platforms settled the same market differently

    python alerts.py              check now, print and save new alerts
    python alerts.py --show-all   print every alert that applies right now, without saving
    python alerts.py --reset      forget what was already sent (next run is a fresh baseline)

The first run only records what already exists (so you aren't flooded with 275 "new
market" alerts); after that, each alert is sent once. Price-gap alerts can repeat once a day.

To post alerts to Discord: in your server, Channel settings > Integrations > Webhooks >
New webhook > Copy URL, then set it like your API key (never put it in code or GitHub):
    $env:DISCORD_WEBHOOK_URL="https://discord.com/api/webhooks/..."
"""
import argparse
import csv
import json
import os
from datetime import datetime, timedelta, timezone

import requests

import best_price as bp
import feed as fd
import scanner as sc

ALERT_DIR = os.path.join(sc.HERE, "alerts")
STATE_FILE = os.path.join(ALERT_DIR, "state.json")
LOG_FILE = os.path.join(ALERT_DIR, "alerts_log.csv")
LATEST_FILE = os.path.join(ALERT_DIR, "latest.md")
LOG_COLUMNS = ["sent_utc", "type", "event", "outcome", "message", "kalshi_url", "poly_url"]

CLOSING_HOURS = 24
GAP_CENTS = 3.0
GAP_MIN_SIZE = 10
FLAGGED = {"RISKY", "NOT_COMPARABLE"}
DISCORD_LIMIT = 1900           # Discord rejects messages over 2,000 characters
ORDER = ["settled apart", "rules differ", "price gap", "closing soon", "new market"]


def load_state(path=STATE_FILE):
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        return {"baseline_done": bool(s.get("baseline_done")), "sent": dict(s.get("sent") or {})}
    except (OSError, ValueError):
        return {"baseline_done": False, "sent": {}}


def save_state(state, path=STATE_FILE):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=1)


def outcome_name(r):
    k, p = r.get("kalshi_outcome", ""), r.get("poly_outcome", "")
    return k if not p or k == p else f"{k} / {p}"


def alert(kind, key, r, message):
    return {"id": f"{kind}|{key}", "type": kind, "event": r.get("event", ""), "outcome": outcome_name(r),
            "message": message, "kalshi_url": r.get("kalshi_url", ""), "poly_url": r.get("poly_url", "")}


def find_alerts(feed, now, closing_hours=CLOSING_HOURS, gap_cents=GAP_CENTS, min_size=GAP_MIN_SIZE):
    """Every alert that applies to the current feed (before removing ones already sent)."""
    out, closing = [], {}
    for r in feed:
        key = f"{r.get('kalshi_ticker', '')}|{r.get('poly_slug', '')}"
        out.append(alert("new market", key, r, "Now listed on both Kalshi and Polymarket US."))
        if r.get("settled_same") == "NO":
            out.append(alert("settled apart", key, r,
                             f"Settled differently: Kalshi {r.get('kalshi_settled')}, "
                             f"Polymarket US {r.get('poly_settled')} (1 = YES, 0 = NO)."))
        if r.get("rules_verdict") in FLAGGED:
            note = f" {r['rules_note']}" if r.get("rules_note") else ""
            out.append(alert("rules differ", key, r,
                             f"Rules check: {r['rules_verdict'].replace('_', ' ').lower()}.{note}"))
        if r.get("status") != "priced":
            continue
        when = sc.parse_date(r.get("event_date"))
        if when and now < when <= now + timedelta(hours=closing_hours):
            closing.setdefault((r.get("event", ""), r.get("event_date", "")), []).append(r)
        for side in ("yes", "no"):
            best, saving = r.get(f"cheaper_{side}"), r.get(f"{side}_saving_cents")
            if not best or saving in ("", None) or float(saving) < gap_cents:
                continue
            size = size_at_best(r, side, best)
            if size is None or size < min_size:
                continue
            out.append(alert("price gap", f"{key}|{side}|{now:%Y-%m-%d}", r,
                             f"{side.upper()} is {float(saving):.1f}¢ cheaper on {best} after estimated fees "
                             f"({size:g} contracts at that price)."))
    for (event, date), rows in closing.items():      # one alert per event, not per outcome
        hours = max(1, round((sc.parse_date(date) - now).total_seconds() / 3600))
        r = {**rows[0], "kalshi_outcome": f"{len(rows)} matched outcome(s)", "poly_outcome": ""}
        out.append(alert("closing soon", f"{event}|{date}", r, f"Settles in about {hours} hour(s)."))
    return out


def size_at_best(r, side, platform):
    """Contracts available at the best price: buying YES takes the ask, buying NO takes the bid."""
    prefix = "kalshi" if platform == "Kalshi" else "poly"
    return bp.num(r.get(f"{prefix}_{'ask' if side == 'yes' else 'bid'}_size"))


def new_alerts(found, state, now):
    """Alerts not sent before. On the very first run, everything found becomes the
    baseline and nothing is returned. Updates state in place."""
    stamp = now.isoformat(timespec="seconds")
    fresh = [a for a in found if a["id"] not in state["sent"]]
    for a in fresh:
        state["sent"][a["id"]] = stamp
    if not state["baseline_done"]:
        state["baseline_done"] = True
        return []
    # forget daily price-gap ids after a week so the state file stays small
    cutoff = (now - timedelta(days=7)).isoformat()
    state["sent"] = {k: v for k, v in state["sent"].items() if not k.startswith("price gap|") or v >= cutoff}
    return sorted(fresh, key=lambda a: ORDER.index(a["type"]))


def as_text(a):
    links = " | ".join(x for x in (a["kalshi_url"], a["poly_url"]) if x)
    return f"**{a['type'].upper()}**: {a['event']} ({a['outcome']})\n{a['message']}" + (f"\n{links}" if links else "")


def chunks(alerts, limit=DISCORD_LIMIT):
    """Group alert texts into messages under Discord's length limit."""
    msgs, cur = [], ""
    for a in alerts:
        t = as_text(a)[:limit]
        if cur and len(cur) + len(t) + 2 > limit:
            msgs.append(cur)
            cur = ""
        cur = f"{cur}\n\n{t}" if cur else t
    return msgs + ([cur] if cur else [])


def send_discord(url, alerts, post=requests.post):
    """Post alerts to a Discord webhook. Returns how many messages were accepted."""
    sent = 0
    for msg in chunks(alerts):
        try:
            r = post(url, json={"content": msg, "allowed_mentions": {"parse": []}}, timeout=20)
            sent += 1 if r.status_code in (200, 204) else 0
            if r.status_code not in (200, 204):
                print(f"  Discord refused a message (HTTP {r.status_code}).")
        except requests.RequestException as e:
            print(f"  Couldn't reach Discord: {str(e)[:100]}")
    return sent


def save_alerts(alerts, now):
    os.makedirs(ALERT_DIR, exist_ok=True)
    new = not os.path.exists(LOG_FILE)
    with open(LOG_FILE, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LOG_COLUMNS, extrasaction="ignore")
        if new:
            w.writeheader()
        for a in alerts:
            w.writerow({"sent_utc": now.isoformat(timespec="seconds"), **a})
    with open(LATEST_FILE, "w", encoding="utf-8") as f:
        f.write(f"# Alerts, {now:%b %d %Y %H:%M} UTC\n\n")
        f.write("\n\n".join(as_text(a) for a in alerts) if alerts else "Nothing new.")
        f.write("\n")


def current_feed():
    rows = bp.load_rows()
    if not rows:
        return None
    return fd.build_feed(rows, fd.load_rule_checks(), sc.load_settlements(), fd.snapshot_time())


def main():
    ap = argparse.ArgumentParser(description="Alerts for markets listed on both Kalshi and Polymarket US.")
    ap.add_argument("--show-all", action="store_true", help="print every alert that applies now; save nothing")
    ap.add_argument("--reset", action="store_true", help="forget sent alerts; the next run is a fresh baseline")
    a = ap.parse_args()
    if a.reset:
        if os.path.exists(STATE_FILE):
            os.remove(STATE_FILE)
        print("Forgot sent alerts. The next run records a fresh baseline.")
        return
    feed = current_feed()
    if feed is None:
        print("No matched markets yet. Run: python scanner.py --prices-only")
        return
    now = datetime.now(timezone.utc)
    found = find_alerts(feed, now)
    if a.show_all:
        shown = [x for x in found if x["type"] != "new market"]
        for x in sorted(shown, key=lambda x: ORDER.index(x["type"])):
            print(as_text(x).replace("**", "") + "\n")
        print(f"{len(shown)} alert(s) apply right now (plus {len(found) - len(shown)} matched markets).")
        return
    state = load_state()
    first = not state["baseline_done"]
    alerts = new_alerts(found, state, now)
    save_state(state)
    if first:
        print(f"First run: recorded {len(found)} current item(s) as the baseline. "
              "From the next run on, only new alerts are shown.")
        return
    save_alerts(alerts, now)
    if not alerts:
        print("No new alerts.")
        return
    for x in alerts:
        print(as_text(x).replace("**", "") + "\n")
    url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if url:
        n = send_discord(url, alerts)
        print(f"Posted {n} message(s) to Discord.")
    print(f"{len(alerts)} new alert(s). Saved to {os.path.relpath(LATEST_FILE, sc.HERE)}.")


if __name__ == "__main__":
    main()
