"""
Weather logger: collects what a weather-market model needs, so it can be tested later.

For each city's settlement station it records, every time it runs:
  - forecast highs for today and the next two days
      NWS (the National Weather Service's own forecast) and several weather models (Open-Meteo)
  - ensemble forecasts: 30 to 50 slightly different runs of a model, which show how uncertain
    the forecast is (Open-Meteo ensemble API)
  - the highest temperature observed so far today at the airport (the high can't end lower)
  - actual highs from the NWS Daily Climate Report, once published (what Polymarket US settles on)
  - Kalshi's prices for every open daily-high range in each city, to score the model against

Everything goes into CSV files in the weather/ folder. Each source can fail on its own without
stopping the rest. Free data, no API key needed.

Usage
  python weather_logger.py

Run it every few hours (see README). Check each city's station against the market rules you
trade: Kalshi settles on The Weather Company's figure, Polymarket US on the NWS climate report.
Open-Meteo's free service is for non-commercial use.
"""

import csv
import math
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "weather")
TIMEOUT = 20
USER_AGENT = os.environ.get("WEATHER_USER_AGENT", "rules-checker-weather-logger (personal research)")
NWS = "https://api.weather.gov"
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
ENSEMBLE = "https://ensemble-api.open-meteo.com/v1/ensemble"
KALSHI = "https://api.elections.kalshi.com/trade-api/v2"

# Settlement stations. std_offset is the station's offset from UTC in STANDARD time: the
# climate day used by the NWS report runs midnight to midnight local standard time, all year.
# cli = the NWS Daily Climate Report location code. Check these against each market's rules.
CITIES = {
    "NYC":          {"station": "KNYC", "kalshi": "KXHIGHNY", "cli": "NYC", "lat": 40.7789, "lon": -73.9692, "tz": "America/New_York", "std_offset": -5},
    "Chicago":      {"station": "KMDW", "kalshi": "KXHIGHCHI", "cli": "MDW", "lat": 41.7860, "lon": -87.7524, "tz": "America/Chicago",  "std_offset": -6},
    "Miami":        {"station": "KMIA", "kalshi": "KXHIGHMIA", "cli": "MIA", "lat": 25.7881, "lon": -80.3169, "tz": "America/New_York", "std_offset": -5},
    "Austin":       {"station": "KAUS", "kalshi": "KXHIGHAUS", "cli": "AUS", "lat": 30.1945, "lon": -97.6699, "tz": "America/Chicago",  "std_offset": -6},
    "Philadelphia": {"station": "KPHL", "kalshi": "KXHIGHPHIL", "cli": "PHL", "lat": 39.8721, "lon": -75.2411, "tz": "America/New_York", "std_offset": -5},
    "Atlanta":      {"station": "KATL", "kalshi": "KXHIGHTATL", "cli": "ATL", "lat": 33.6407, "lon": -84.4277, "tz": "America/New_York", "std_offset": -5},
}
DETERMINISTIC_MODELS = ["gfs_seamless", "ecmwf_ifs025", "icon_seamless", "gem_seamless"]
ENSEMBLE_MODELS = ["gfs025", "ecmwf_ifs025"]

FILES = {
    "forecasts": ["logged_utc", "city", "station", "target_date", "source", "forecast_high_f"],
    "ensembles": ["logged_utc", "city", "station", "target_date", "model", "members", "mean_f", "sd_f",
                  "min_f", "max_f", "values_f"],
    "observations": ["logged_utc", "city", "station", "climate_date", "max_so_far_f", "obs_count", "last_obs_utc"],
    "actuals": ["city", "station", "date", "high_f", "issued", "preliminary", "logged_utc"],
    "markets": ["logged_utc", "city", "series", "date", "ticker", "label", "range_lo", "range_hi",
                "yes_bid", "yes_ask", "volume"],
}


# =====================================================================
# small helpers
# =====================================================================

def c_to_f(c):
    return None if c is None else round(c * 9 / 5 + 32, 1)


def get(url, params=None, tries=3):
    """JSON from a URL, retrying briefly on rate limits and server errors. Returns (status, data)."""
    wait = 1.0
    status, data = 0, {}
    for attempt in range(tries):
        try:
            r = requests.get(url, params=params, timeout=TIMEOUT,
                             headers={"User-Agent": USER_AGENT, "Accept": "application/geo+json, application/json"})
            status = r.status_code
            data = r.json() if r.content else {}
        except (requests.RequestException, ValueError):
            status, data = 0, {}
        if status == 200 or (status and status < 500 and status != 429):
            return status, data
        if attempt < tries - 1:
            time.sleep(wait)
            wait *= 2
    return status, data


def append(name, rows):
    if not rows:
        return
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{name}.csv")
    new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FILES[name], extrasaction="ignore")
        if new:
            w.writeheader()
        w.writerows(rows)


def climate_day_window(std_offset, now):
    """(climate date, start in UTC) of today's climate day: local STANDARD-time midnight."""
    local_std = now + timedelta(hours=std_offset)
    day = local_std.date()
    start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc) - timedelta(hours=std_offset)
    return day, start


# =====================================================================
# sources
# =====================================================================

def nws_forecast(city, c, now):
    """Daytime highs from the NWS 7-day forecast for the station's location."""
    status, pts = get(f"{NWS}/points/{c['lat']},{c['lon']}")
    url = ((pts.get("properties") or {}).get("forecast")) if status == 200 else None
    if not url:
        raise RuntimeError(f"NWS points lookup failed (HTTP {status})")
    status, fc = get(url)
    if status != 200:
        raise RuntimeError(f"NWS forecast failed (HTTP {status})")
    rows = []
    for p in (fc.get("properties") or {}).get("periods", []):
        if not p.get("isDaytime") or p.get("temperature") is None:
            continue
        t = float(p["temperature"])
        if str(p.get("temperatureUnit", "F")).upper() == "C":
            t = c_to_f(t)
        rows.append({"city": city, "station": c["station"], "target_date": str(p.get("startTime", ""))[:10],
                     "source": "nws", "forecast_high_f": t})
    return rows[:3]


def open_meteo_forecasts(city, c, now):
    """Forecast daily highs from several weather models in one call."""
    status, d = get(OPEN_METEO, {"latitude": c["lat"], "longitude": c["lon"], "daily": "temperature_2m_max",
                                 "temperature_unit": "fahrenheit", "timezone": c["tz"], "forecast_days": 3,
                                 "models": ",".join(DETERMINISTIC_MODELS)})
    if status != 200:
        raise RuntimeError(f"Open-Meteo forecast failed (HTTP {status})")
    daily = d.get("daily") or {}
    days = daily.get("time", [])
    rows = []
    for key, values in daily.items():
        if not key.startswith("temperature_2m_max"):
            continue
        model = key[len("temperature_2m_max"):].lstrip("_") or DETERMINISTIC_MODELS[0]
        for day, v in zip(days, values or []):
            if v is not None:
                rows.append({"city": city, "station": c["station"], "target_date": day,
                             "source": f"openmeteo_{model}", "forecast_high_f": round(float(v), 1)})
    return rows


def ensemble_members(daily, prefix="temperature_2m_max"):
    """{date: [member values]} from an Open-Meteo ensemble response (member01, member02, ...)."""
    days = daily.get("time", [])
    out = {d: [] for d in days}
    for key, values in daily.items():
        if not key.startswith(prefix):
            continue
        for day, v in zip(days, values or []):
            if v is not None:
                out[day].append(float(v))
    return out


def open_meteo_ensembles(city, c, now):
    rows = []
    for model in ENSEMBLE_MODELS:
        status, d = get(ENSEMBLE, {"latitude": c["lat"], "longitude": c["lon"], "daily": "temperature_2m_max",
                                   "temperature_unit": "fahrenheit", "timezone": c["tz"], "forecast_days": 3,
                                   "models": model})
        if status != 200:
            raise RuntimeError(f"Open-Meteo ensemble {model} failed (HTTP {status})")
        for day, vals in ensemble_members(d.get("daily") or {}).items():
            if not vals:
                continue
            mean = sum(vals) / len(vals)
            sd = math.sqrt(sum((v - mean) ** 2 for v in vals) / max(len(vals) - 1, 1))
            rows.append({"city": city, "station": c["station"], "target_date": day, "model": model,
                         "members": len(vals), "mean_f": round(mean, 2), "sd_f": round(sd, 2),
                         "min_f": round(min(vals), 1), "max_f": round(max(vals), 1),
                         "values_f": ";".join(f"{v:.1f}" for v in vals)})
    return rows


def observations(city, c, now):
    """Highest temperature observed so far in today's climate day at the station."""
    day, start = climate_day_window(c["std_offset"], now)
    status, d = get(f"{NWS}/stations/{c['station']}/observations",
                    {"start": start.isoformat().replace("+00:00", "Z")})
    if status != 200:
        raise RuntimeError(f"NWS observations failed (HTTP {status})")
    temps, last = [], ""
    for feat in d.get("features", []):
        p = feat.get("properties") or {}
        t = (p.get("temperature") or {}).get("value")
        if t is not None:
            temps.append(float(t))
            last = max(last, str(p.get("timestamp", "")))
    if not temps:
        return []
    return [{"city": city, "station": c["station"], "climate_date": day.isoformat(),
             "max_so_far_f": c_to_f(max(temps)), "obs_count": len(temps), "last_obs_utc": last}]


MONTHS = {m: i for i, m in enumerate(["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
                                       "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"], 1)}


def parse_cli(text):
    """(date, high °F) from an NWS Daily Climate Report, or None."""
    m = re.search(r"CLIMATE SUMMARY FOR\s+([A-Z]+)\s+(\d{1,2})\s+(\d{4})", text.upper())
    hi = re.search(r"TEMPERATURE \(F\).*?MAXIMUM\s+(-?\d+)", text.upper(), re.S)
    if not m or not hi or m.group(1) not in MONTHS:
        return None
    date = datetime(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2))).date()
    return date, int(hi.group(1))


def climate_reports(city, c, now, keep=4):
    """Actual highs from the latest NWS Daily Climate Reports for the station."""
    status, d = get(f"{NWS}/products/types/CLI/locations/{c['cli']}")
    if status != 200:
        raise RuntimeError(f"NWS climate report list failed (HTTP {status})")
    rows = []
    for item in (d.get("@graph") or [])[:keep]:
        status, prod = get(f"{NWS}/products/{item.get('id')}")
        parsed = parse_cli(prod.get("productText", "")) if status == 200 else None
        if not parsed:
            continue
        date, high = parsed
        issued = str(item.get("issuanceTime", ""))
        issued_dt = datetime.fromisoformat(issued.replace("Z", "+00:00")) if issued else now
        day_end = datetime(date.year, date.month, date.day, tzinfo=timezone.utc) + timedelta(days=1, hours=-c["std_offset"])
        rows.append({"city": city, "station": c["station"], "date": date.isoformat(), "high_f": high,
                     "issued": issued, "preliminary": "yes" if issued_dt < day_end else ""})
    return rows


def kalshi_price(m, field):
    """Dollars from a Kalshi market's cents (yes_bid) or dollar (yes_bid_dollars) field."""
    v = m.get(f"{field}_dollars")
    if v not in (None, ""):
        v = float(v)
    elif m.get(field) is not None:
        v = float(m[field]) / 100
    else:
        return None
    if (field.endswith("bid") and v <= 0) or (field.endswith("ask") and v >= 1):
        return None
    return round(v, 4)


def kalshi_markets(city, c, now):
    """Every open Kalshi daily-high range for the city, with its current bid and ask."""
    from weather_backtest import market_date, market_range
    status, d = get(f"{KALSHI}/events", {"series_ticker": c["kalshi"], "status": "open",
                                          "with_nested_markets": "true", "limit": 50})
    if status != 200:
        raise RuntimeError(f"Kalshi weather markets failed (HTTP {status})")
    rows = []
    for e in d.get("events", []):
        day = market_date(e.get("event_ticker", ""))
        for m in e.get("markets", []):
            rng = market_range(m)
            rows.append({"city": city, "series": c["kalshi"], "date": day.isoformat() if day else "",
                         "ticker": m.get("ticker", ""), "label": m.get("yes_sub_title", ""),
                         "range_lo": "" if not rng or rng[0] is None else rng[0],
                         "range_hi": "" if not rng or rng[1] is None else rng[1],
                         "yes_bid": kalshi_price(m, "yes_bid"), "yes_ask": kalshi_price(m, "yes_ask"),
                         "volume": m.get("volume", "")})
    if not rows:
        raise RuntimeError(f"no open Kalshi markets in series {c['kalshi']} (check the series name)")
    return rows


def new_actuals(rows):
    """Skip reports already logged (same city, date and issue time)."""
    path = os.path.join(OUT, "actuals.csv")
    seen = set()
    try:
        with open(path, newline="", encoding="utf-8") as f:
            seen = {(r["city"], r["date"], r["issued"]) for r in csv.DictReader(f)}
    except OSError:
        pass
    return [r for r in rows if (r["city"], r["date"], r["issued"]) not in seen]


# =====================================================================
# main
# =====================================================================

SOURCES = [("forecasts", nws_forecast), ("forecasts", open_meteo_forecasts),
           ("ensembles", open_meteo_ensembles), ("observations", observations),
           ("actuals", climate_reports), ("markets", kalshi_markets)]


def run(cities=CITIES, now=None):
    now = now or datetime.now(timezone.utc)
    stamp = now.isoformat(timespec="seconds")
    counts, problems = {}, []
    for city, c in cities.items():
        for name, fn in SOURCES:
            try:
                rows = fn(city, c, now)
            except Exception as e:                     # one bad source never stops the rest
                problems.append(f"{city} {fn.__name__}: {e}")
                continue
            for r in rows:
                r["logged_utc"] = stamp
            if name == "actuals":
                rows = new_actuals(rows)
            append(name, rows)
            counts[name] = counts.get(name, 0) + len(rows)
    print(f"Weather log {stamp}: " + ", ".join(f"{n} {k}" for k, n in counts.items()))
    for p in problems:
        print(f"  problem: {p}")
    return counts, problems


if __name__ == "__main__":
    counts, problems = run()
    sys.exit(1 if not counts else 0)
