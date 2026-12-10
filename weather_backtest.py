"""
Weather backtest: would the forecast model have beaten Kalshi's prices on past markets?

Uses only free, public history, so there's no waiting for new data:
  - settled Kalshi daily-high markets for each city (the ranges, and which one won)
  - Kalshi's hourly price history for each range
  - what weather models forecast at the time (Open-Meteo's archive of previous forecast runs)

For each past day and each decision time, it:
  1. takes the forecast that was available then (average of several models)
  2. corrects it with that city's typical forecast error, measured ONLY from earlier days
     (walk-forward, so the test never peeks at the future)
  3. turns it into a probability for every range (whole-degree reporting handled)
  4. compares with Kalshi's price at that moment: accuracy (Brier score) and paper trades
     after fees, held to settlement

Decision times: the day before at 4 PM local ("day-ahead") and the day itself at 10 AM local
("same-day"). To avoid peeking at the future, each uses only forecasts issued before that
moment: day-ahead uses forecasts made two days ahead, same-day uses forecasts made one day ahead.

Usage
  python weather_backtest.py                  last 45 days, all cities
  python weather_backtest.py --days 90 --edge 5 --contracts 10

Downloads are cached in weather/backtest_cache/, so reruns are fast. Simulation only:
historical prices show the best bid/ask each hour, not how much you could have traded.
"""

import argparse
import csv
import json
import os
import re
import time
from datetime import date, datetime, timedelta, timezone

import requests

import weather_model as wm

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "weather", "backtest_cache")
OUT_CSV = os.path.join(HERE, "weather", "backtest_results.csv")
TRADES_CSV = os.path.join(HERE, "weather", "backtest_trades.csv")
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
PREVIOUS_RUNS = "https://previous-runs-api.open-meteo.com/v1/forecast"
MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless"]
KALSHI_FEE_RATE = float(os.environ.get("KALSHI_FEE_RATE", "0.07"))
TIMEOUT = 30
PAUSE = 0.12

# Kalshi daily-high series per city, with each settlement airport's location.
# NYC's series name hasn't been seen in your data yet; the backtest reports it if it's wrong.
CITIES = {
    "NYC":          {"series": "KXHIGHNY",   "lat": 40.7789, "lon": -73.9692, "tz": "America/New_York", "std_offset": -5},
    "Chicago":      {"series": "KXHIGHCHI",  "lat": 41.7860, "lon": -87.7524, "tz": "America/Chicago",  "std_offset": -6},
    "Miami":        {"series": "KXHIGHMIA",  "lat": 25.7881, "lon": -80.3169, "tz": "America/New_York", "std_offset": -5},
    "Austin":       {"series": "KXHIGHAUS",  "lat": 30.1945, "lon": -97.6699, "tz": "America/Chicago",  "std_offset": -6},
    "Philadelphia": {"series": "KXHIGHPHIL", "lat": 39.8721, "lon": -75.2411, "tz": "America/New_York", "std_offset": -5},
    "Atlanta":      {"series": "KXHIGHTATL", "lat": 33.6407, "lon": -84.4277, "tz": "America/New_York", "std_offset": -5},
}
# (name, days before the market's date, local hour, archived forecast to use: issued N days before
# each hour). Every forecast hour used was issued before the decision time, so nothing leaks.
DECISIONS = [("day-ahead", 1, 16, 2), ("same-day", 0, 10, 1)]
MIN_HISTORY_DAYS = 10     # days of past errors needed before the model is trusted
MIN_SD = 1.0              # never assume forecasts are better than +/-1 degree
MONTHS = {m: i for i, m in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG",
                                       "SEP", "OCT", "NOV", "DEC"], 1)}


# =====================================================================
# downloading (cached)
# =====================================================================

def cached_get(url, params, key, refresh=False):
    """GET JSON, saved under weather/backtest_cache/<key>.json. Retries on 429/5xx."""
    path = os.path.join(CACHE, re.sub(r"[^A-Za-z0-9._-]+", "_", key) + ".json")
    if not refresh and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    wait, data, status = 1.0, None, 0
    for attempt in range(5):
        try:
            r = requests.get(url, params=params, timeout=TIMEOUT)
            status = r.status_code
            if status == 200:
                data = r.json()
                break
        except (requests.RequestException, ValueError):
            status = 0
        if status and status < 500 and status != 429:
            break
        time.sleep(wait)
        wait = min(wait * 2, 20)
    time.sleep(PAUSE)
    if data is None:
        raise RuntimeError(f"download failed (HTTP {status}): {url}")
    os.makedirs(CACHE, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def settled_markets(series, since):
    """Every settled market in a Kalshi series that closed after `since`."""
    out, cursor, page = [], None, 0
    while True:
        params = {"series_ticker": series, "status": "settled", "limit": 1000,
                  "min_close_ts": int(since.timestamp())}
        if cursor:
            params["cursor"] = cursor
        data = cached_get(f"{KALSHI}/markets", params, f"markets_{series}_{since:%Y%m%d}_{page}",
                          refresh=True)
        out.extend(data.get("markets", []))
        cursor, page = data.get("cursor"), page + 1
        if not cursor or page > 20:
            return out


def candles(series, ticker, start, end):
    data = cached_get(f"{KALSHI}/series/{series}/markets/{ticker}/candlesticks",
                      {"start_ts": int(start.timestamp()), "end_ts": int(end.timestamp()), "period_interval": 60},
                      f"candles_{ticker}")
    return data.get("candlesticks", [])


def archived_forecasts(c, start_day, end_day):
    """{(date, days_before): mean forecast high °F across models} from Open-Meteo's archive of
    previous runs. days_before=1 is the forecast as it stood the day before."""
    data = cached_get(PREVIOUS_RUNS, {
        "latitude": c["lat"], "longitude": c["lon"], "timezone": c["tz"], "temperature_unit": "fahrenheit",
        "hourly": "temperature_2m_previous_day1,temperature_2m_previous_day2", "models": ",".join(MODELS),
        "start_date": start_day.isoformat(), "end_date": end_day.isoformat()},
        f"forecast_{c['series']}_{start_day}_{end_day}", refresh=end_day >= date.today() - timedelta(days=1))
    return daily_max_by_lead(data.get("hourly") or {})


def daily_max_by_lead(hourly):
    """Daily highs per (date, lead) averaged over models, from Open-Meteo hourly keys such as
    temperature_2m_gfs_seamless (latest run) and temperature_2m_previous_day1_gfs_seamless."""
    times = hourly.get("time", [])
    per = {}                                   # (date, lead, model) -> max
    for key, vals in hourly.items():
        m = re.fullmatch(r"temperature_2m(?:_previous_day(\d))?(?:_(.+))?", key)
        if not m or not vals:
            continue
        lead, model = int(m.group(1) or 0), m.group(2) or "default"
        for t, v in zip(times, vals):
            if v is None:
                continue
            k = (t[:10], lead, model)
            per[k] = max(per.get(k, -1e9), float(v))
    out = {}
    for (d, lead, model), v in per.items():
        out.setdefault((d, lead), []).append(v)
    return {k: sum(v) / len(v) for k, v in out.items()}


# =====================================================================
# market details
# =====================================================================

def market_date(event_ticker):
    """'KXHIGHMIA-26DEC10' -> date(2026, 12, 10)."""
    m = re.search(r"-(\d{2})([A-Z]{3})(\d{2})", event_ticker or "")
    if not m or m.group(2) not in MONTHS:
        return None
    return date(2000 + int(m.group(1)), MONTHS[m.group(2)], int(m.group(3)))


def market_range(m):
    """(lo, hi) whole degrees from the market's label: '56° to 57°', '39° or below', '62° or above'."""
    text = (m.get("yes_sub_title") or m.get("subtitle") or "").replace("°", "")
    nums = [int(round(float(x))) for x in re.findall(r"-?\d+(?:\.\d+)?", text)]
    low = text.lower()
    if "or below" in low or "or less" in low or "under" in low:
        return (None, nums[0]) if nums else None
    if "or above" in low or "or more" in low or "over" in low:
        return (nums[0], None) if nums else None
    if len(nums) >= 2:
        return (nums[0], nums[1])
    st, fl, cp = m.get("strike_type"), m.get("floor_strike"), m.get("cap_strike")
    if st == "between" and fl is not None and cp is not None:
        return (int(fl), int(cp))
    return None


def candle_quote(candle):
    """(yes_bid, yes_ask) in dollars from one candlestick (cents or dollar fields)."""
    def close(field):
        x = candle.get(field) or {}
        if x.get("close_dollars") is not None:
            return float(x["close_dollars"])
        return None if x.get("close") is None else float(x["close"]) / 100
    return close("yes_bid"), close("yes_ask")


def quote_at(candle_list, ts):
    """Last candle that ended at or before `ts` with a usable quote."""
    best = None
    for c in candle_list:
        end = c.get("end_period_ts")
        if end is None or end > ts:
            continue
        bid, ask = candle_quote(c)
        if bid is None or ask is None or ask <= 0 or bid >= 1:
            continue
        if best is None or end > best[0]:
            best = (end, bid, ask)
    return None if best is None else (best[1], best[2])


def realized_high(ranges_with_results):
    """The day's high implied by which range won (its midpoint; edge value for open ranges)."""
    for (lo, hi), won in ranges_with_results:
        if won:
            if lo is not None and hi is not None:
                return (lo + hi) / 2
            return hi if lo is None else lo
    return None


# =====================================================================
# the backtest
# =====================================================================

def fee(price):
    return KALSHI_FEE_RATE * price * (1 - price)


def error_stats(errors):
    """(bias, sd) of past forecast errors (actual - forecast)."""
    n = len(errors)
    bias = sum(errors) / n
    sd = (sum((e - bias) ** 2 for e in errors) / max(n - 1, 1)) ** 0.5
    return bias, max(sd, MIN_SD)


def decision_time(day, days_before, hour, std_offset):
    d = day - timedelta(days=days_before)
    return datetime(d.year, d.month, d.day, hour, tzinfo=timezone.utc) - timedelta(hours=std_offset)


def backtest_city(city, c, days, edge_cents, contracts, now=None):
    """Rows (one per range per decision) and paper trades for one city."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days + 2)
    markets = [m for m in settled_markets(c["series"], since) if m.get("result") in ("yes", "no")]
    by_day = {}
    for m in markets:
        d, rng = market_date(m.get("event_ticker")), market_range(m)
        if d and rng:
            by_day.setdefault(d, []).append((m, rng))
    if not by_day:
        return [], [], f"no settled markets found for {c['series']}"
    days_sorted = sorted(by_day)
    fc = archived_forecasts(c, days_sorted[0] - timedelta(days=MIN_HISTORY_DAYS + 3), days_sorted[-1])
    actual = {d: realized_high([(rng, m["result"] == "yes") for m, rng in by_day[d]]) for d in days_sorted}

    rows, trades = [], []
    for d in days_sorted:
        # each decision's model inputs, worked out once per day
        setups = []
        for name, days_before, hour, lead in DECISIONS:
            f_today = fc.get((d.isoformat(), lead))
            past = [actual[x] - fc[(x.isoformat(), lead)] for x in days_sorted
                    if x < d - timedelta(days=days_before) and actual.get(x) is not None
                    and (x.isoformat(), lead) in fc]
            if f_today is None or len(past) < MIN_HISTORY_DAYS:
                continue
            bias, sd = error_stats(past)
            ts = int(decision_time(d, days_before, hour, c["std_offset"]).timestamp())
            setups.append((name, f_today, bias, sd, ts))
        if not setups:
            continue
        first, last = min(x[4] for x in setups), max(x[4] for x in setups)
        for m, (lo, hi) in by_day[d]:
            history = candles(c["series"], m["ticker"], datetime.fromtimestamp(first - 6 * 3600, timezone.utc),
                              datetime.fromtimestamp(last, timezone.utc))
            won = 1 if m["result"] == "yes" else 0
            for name, f_today, bias, sd, ts in setups:
                q = quote_at(history, ts)
                if not q:
                    continue
                bid, ask = q
                p = wm.bucket_prob_normal(f_today + bias, sd, lo, hi)
                row = {"city": city, "date": d.isoformat(), "decision": name, "ticker": m["ticker"],
                       "range": f"{'' if lo is None else lo}-{'' if hi is None else hi}",
                       "forecast_f": round(f_today, 1), "bias_f": round(bias, 2), "sd_f": round(sd, 2),
                       "model_prob": round(p, 4), "market_bid": bid, "market_ask": ask,
                       "market_prob": round((bid + ask) / 2, 4), "won": won}
                rows.append(row)
                yes_edge = p - ask - fee(ask)                    # buy YES at the ask
                no_edge = (1 - p) - (1 - bid) - fee(1 - bid)     # buy NO = sell YES at the bid
                side, e, price = max([("YES", yes_edge, ask), ("NO", no_edge, 1 - bid)], key=lambda x: x[1])
                if e * 100 >= edge_cents:
                    payout = won if side == "YES" else 1 - won
                    trades.append({**row, "side": side, "price": round(price, 4), "edge_cents": round(e * 100, 2),
                                   "contracts": contracts,
                                   "pnl": round(contracts * (payout - price - fee(price)), 2)})
    return rows, trades, None


def summarize(rows, trades):
    out = {}
    for name in sorted({r["decision"] for r in rows}):
        rs = [r for r in rows if r["decision"] == name]
        ts = [t for t in trades if t["decision"] == name]
        cost = sum(t["contracts"] * (t["price"] + fee(t["price"])) for t in ts)
        out[name] = {
            "ranges": len(rs), "days": len({(r["city"], r["date"]) for r in rs}),
            "brier_model": round(wm.brier([r["model_prob"] for r in rs], [r["won"] for r in rs]), 4) if rs else None,
            "brier_market": round(wm.brier([r["market_prob"] for r in rs], [r["won"] for r in rs]), 4) if rs else None,
            "trades": len(ts), "wins": sum(1 for t in ts if t["pnl"] > 0),
            "pnl": round(sum(t["pnl"] for t in ts), 2), "cost": round(cost, 2),
        }
    return out


def calibration(rows, bins=5):
    """How often ranges actually won, grouped by the model's probability."""
    table = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        sel = [r for r in rows if lo <= r["model_prob"] < hi or (i == bins - 1 and r["model_prob"] == 1)]
        if sel:
            table.append((f"{lo:.0%}-{hi:.0%}", len(sel), sum(r["model_prob"] for r in sel) / len(sel),
                          sum(r["won"] for r in sel) / len(sel)))
    return table


def write_csv(path, rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description="Backtest the weather model on past Kalshi daily-high markets.")
    ap.add_argument("--days", type=int, default=45, help="how many past days to test (default 45)")
    ap.add_argument("--edge", type=float, default=5.0, help="minimum edge in cents after fees to trade (default 5)")
    ap.add_argument("--contracts", type=int, default=10, help="contracts per paper trade (default 10)")
    args = ap.parse_args()

    all_rows, all_trades = [], []
    for city, c in CITIES.items():
        print(f"{city}: downloading history (cached after the first run)...")
        try:
            rows, trades, problem = backtest_city(city, c, args.days, args.edge, args.contracts)
        except RuntimeError as e:
            print(f"  skipped: {e}")
            continue
        if problem:
            print(f"  skipped: {problem}")
            continue
        print(f"  {len({r['date'] for r in rows})} day(s), {len(rows)} range prices, {len(trades)} paper trade(s)")
        all_rows += rows
        all_trades += trades
    write_csv(OUT_CSV, all_rows)
    write_csv(TRADES_CSV, all_trades)
    if not all_rows:
        print("\nNo results. Most likely too few days with both prices and forecasts; try --days 90.")
        return

    print(f"\nModel vs market (Brier score, lower is better; the model needs to beat the market):")
    for name, s in summarize(all_rows, all_trades).items():
        better = s["brier_model"] < s["brier_market"]
        print(f"  {name:10} {s['ranges']:5} ranges over {s['days']} city-days: model {s['brier_model']:.4f}, "
              f"market {s['brier_market']:.4f}  ({'model better' if better else 'market better'})")
        if s["trades"]:
            print(f"             paper trades at ≥{args.edge:g}¢ edge: {s['trades']}, won {s['wins']}, "
                  f"profit ${s['pnl']:,.2f} on ${s['cost']:,.2f} spent ({s['pnl'] / s['cost']:.1%})")
        else:
            print(f"             no trades met the {args.edge:g}¢ edge rule")
    print("\nCalibration (when the model said X%, how often did the range win?):")
    for label, n, said, happened in calibration(all_rows):
        print(f"  {label:9} {n:5} ranges: model said {said:.0%}, happened {happened:.0%}")
    print(f"\nDetails: {OUT_CSV} and {TRADES_CSV}. Simulation only: hourly quotes, sizes unknown.")


if __name__ == "__main__":
    main()
