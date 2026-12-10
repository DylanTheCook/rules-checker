"""
Paper trader: would taking the price gaps the scanner records have made money?

It replays history/prices.csv. The first time a pair meets the rules below, it "buys" the
hedge at the quoted prices (no real money), holds it to settlement, and scores it with the
results in settlements.csv.

Rules (change them with the options):
  - the pair passed the rules check as the same bet (--verdicts)
  - net edge after estimated fees is at least --min-net cents
  - at least --min-size contracts were available on both legs at those prices
  - one trade per pair, up to --max-contracts contracts

Usage
  python paper_trader.py
  python paper_trader.py --min-net 1 --min-size 10 --verdicts strict

Outputs paper_trades.csv and a summary. Simulation only: real fills can be worse (other
traders, partial fills, prices moving between the two legs). Not trading advice.
"""

import argparse
import csv
import os
from collections import defaultdict
from datetime import datetime, timezone

import rules_checker as rc
import scanner as sc

TRADES_CSV = os.path.join(sc.HERE, "paper_trades.csv")
TRADE_COLUMNS = ["pair", "kalshi_ticker", "poly_slug", "entered_utc", "hedge", "contracts",
                 "cost_cents", "fees_cents", "capital_dollars", "verdict", "status",
                 "kalshi_result", "poly_result", "payout_cents", "pnl_dollars", "days_held",
                 "both_legs_lost"]
VERDICT_SETS = {"strict": {"LIKELY_EQUIVALENT"},
                "loose": {"LIKELY_EQUIVALENT", "EQUIVALENT_EXCEPT_EDGE_CASES"}}


def f(x):
    return sc.num(x)


def hedge_number(text):
    return 1 if str(text).startswith("YES Kalshi") else 2 if str(text).startswith("NO Kalshi") else None


def entry_terms(row, h):
    """(cost, fees) per contract in dollars for hedge h at this snapshot's prices."""
    pa = {"yes_bid": f(row["kalshi_yes_bid"]), "yes_ask": f(row["kalshi_yes_ask"]), "fee_rate": rc.KALSHI_FEE_RATE}
    pb = {"yes_bid": f(row["poly_yes_bid"]), "yes_ask": f(row["poly_yes_ask"]), "fee_rate": rc.POLY_FEE_RATE}
    return rc.hedge_costs(pa, pb)[h], rc.hedge_fees(pa, pb)[h]


def payout(h, k_result, p_result):
    """Dollars paid per contract at settlement. Hedge 1 = YES Kalshi + NO Polymarket."""
    k, p = float(k_result), float(p_result)
    return k + (1 - p) if h == 1 else (1 - k) + p


def read_csv(path):
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            return list(csv.DictReader(fh))
    except OSError:
        return []


def simulate(history, settlements, min_net=2.0, min_size=20, max_contracts=100,
             verdicts="loose", now=None):
    """Return the list of paper trades (dicts)."""
    now = now or datetime.now(timezone.utc)
    allowed = VERDICT_SETS.get(verdicts)          # None = any verdict, even unchecked
    settled = {(r["kalshi_ticker"], r["poly_slug"]): r for r in settlements}
    trades, taken = [], set()
    for row in sorted(history, key=lambda r: r["timestamp_utc"]):
        key = (row["kalshi_ticker"], row["poly_slug"])
        if key in taken:
            continue
        if allowed is not None and row.get("verdict", "") not in allowed:
            continue
        net, size, h = f(row.get("best_net_cents")), f(row.get("best_hedge_size")), hedge_number(row.get("best_hedge"))
        if net is None or h is None or net < min_net:
            continue
        if min_size and (size is None or size < min_size):
            continue
        cost, fees = entry_terms(row, h)
        if cost is None:
            continue
        contracts = int(min(max_contracts, size if size is not None else max_contracts))
        if contracts <= 0:
            continue
        taken.add(key)
        entered = sc.parse_date(row["timestamp_utc"])
        t = {"pair": f"{key[0]} / {key[1]}", "kalshi_ticker": key[0], "poly_slug": key[1],
             "entered_utc": row["timestamp_utc"], "hedge": "YES Kalshi + NO Polymarket" if h == 1 else
             "NO Kalshi + YES Polymarket", "contracts": contracts, "cost_cents": round(cost * 100, 2),
             "fees_cents": round(fees * 100, 2), "capital_dollars": round(contracts * (cost + fees), 2),
             "verdict": row.get("verdict", ""), "status": "open", "kalshi_result": "", "poly_result": "",
             "payout_cents": "", "pnl_dollars": "", "days_held": "", "both_legs_lost": ""}
        s = settled.get(key)
        if s and s.get("kalshi_result") and s.get("poly_result"):
            t["kalshi_result"], t["poly_result"] = s["kalshi_result"], s["poly_result"]
            if "void" in (s["kalshi_result"], s["poly_result"]):
                t["status"] = "void (excluded)"
            else:
                pay = payout(h, s["kalshi_result"], s["poly_result"])
                done = sc.parse_date(s.get("recorded_utc")) or now
                t.update({"status": "settled", "payout_cents": round(pay * 100, 2),
                          "pnl_dollars": round(contracts * (pay - cost - fees), 2),
                          "days_held": round(max((done - entered).total_seconds() / 86400, 1 / 24), 2),
                          "both_legs_lost": "yes" if pay == 0 else ""})
        else:
            t["days_held"] = round(max((now - entered).total_seconds() / 86400, 0), 2)
        trades.append(t)
    return trades


def summarize(trades):
    done = [t for t in trades if t["status"] == "settled"]
    open_ = [t for t in trades if t["status"] == "open"]
    pnl = sum(t["pnl_dollars"] for t in done)
    capital = sum(t["capital_dollars"] for t in done)
    capital_days = sum(t["capital_dollars"] * t["days_held"] for t in done)
    wins = sum(1 for t in done if t["pnl_dollars"] > 0)
    return {
        "trades": len(trades), "settled": len(done), "open": len(open_),
        "open_capital": round(sum(t["capital_dollars"] for t in open_), 2),
        "pnl": round(pnl, 2), "capital": round(capital, 2),
        "per_trade": round(pnl / len(done), 2) if done else None,
        "win_rate": round(wins / len(done), 3) if done else None,
        "worst": min((t["pnl_dollars"] for t in done), default=None),
        "both_legs_lost": sum(1 for t in done if t["both_legs_lost"] == "yes"),
        "return_on_capital": round(pnl / capital, 4) if capital else None,
        "annualized": round(pnl / (capital_days / 365), 4) if capital_days else None,
    }


def report(s, args):
    pct = lambda x: "n/a" if x is None else f"{x * 100:.1f}%"
    money = lambda x: "n/a" if x is None else f"${x:,.2f}"
    print(f"\nPaper trading: net edge ≥ {args.min_net}¢, ≥ {args.min_size} contracts on both legs, "
          f"up to {args.max_contracts} per trade, verdicts: {args.verdicts}")
    print(f"  Trades taken:          {s['trades']}  ({s['settled']} settled, {s['open']} still open, "
          f"{money(s['open_capital'])} tied up)")
    if not s["settled"]:
        print("  No settled trades yet. Keep the scanner recording; results appear as markets settle.")
        return
    print(f"  Profit after fees:     {money(s['pnl'])} on {money(s['capital'])} of capital "
          f"({pct(s['return_on_capital'])})")
    print(f"  Per trade:             {money(s['per_trade'])}   win rate {pct(s['win_rate'])}   "
          f"worst {money(s['worst'])}")
    print(f"  Both legs lost:        {s['both_legs_lost']} trade(s)  (a rule difference bit)")
    print(f"  Annualized on capital: {pct(s['annualized'])}  (counts how long money was tied up)")
    if s["settled"] < 30:
        print(f"  Only {s['settled']} settled trade(s): too few to trust. Aim for 30 to 50.")


def main():
    ap = argparse.ArgumentParser(description="Simulate taking recorded price gaps and score them at settlement.")
    ap.add_argument("--min-net", type=float, default=2.0, help="minimum net edge in cents (default 2)")
    ap.add_argument("--min-size", type=float, default=20, help="minimum contracts on both legs (default 20)")
    ap.add_argument("--max-contracts", type=int, default=100, help="most contracts per trade (default 100)")
    ap.add_argument("--verdicts", choices=["strict", "loose", "any"], default="loose",
                    help="strict = same bet only; loose = also 'except edge cases' (default); any = even unchecked")
    args = ap.parse_args()

    history = read_csv(sc.HISTORY_CSV)
    if not history:
        raise SystemExit("No price history yet. Run scanner.py (or scanner.py --prices-only) first.")
    trades = simulate(history, read_csv(sc.SETTLEMENTS_CSV), args.min_net, args.min_size,
                      args.max_contracts, args.verdicts)
    with open(TRADES_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=TRADE_COLUMNS)
        w.writeheader()
        w.writerows(trades)
    report(summarize(trades), args)
    print(f"\nEvery trade is listed in {TRADES_CSV}. Simulation only: real fills can be worse.")


if __name__ == "__main__":
    main()
