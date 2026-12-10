"""Tests for the weather logger and bucket probabilities. Offline, with sample API responses."""
import csv
import math
import os
import sys
from datetime import date, datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import weather_logger as wl  # noqa: E402
import weather_model as wm  # noqa: E402


# ---------- probabilities ----------

def test_bucket_is_whole_degrees():
    # 56-57 means a true high in [55.5, 57.5): one sd either side of 56.5 when sd = 1
    assert wm.bucket_prob_normal(56.5, 1.0, 56, 57) == pytest.approx(math.erf(1 / math.sqrt(2)), abs=1e-9)


def test_buckets_add_up_to_one():
    edges = [(None, 49)] + [(lo, lo + 1) for lo in range(50, 70, 2)] + [(70, None)]
    total = sum(wm.bucket_prob_normal(58.3, 2.7, lo, hi) for lo, hi in edges)
    assert total == pytest.approx(1.0, abs=1e-9)


def test_observed_max_so_far_rules_out_lower_buckets():
    assert wm.bucket_prob_normal(56, 2, 54, 55, floor=57) == 0.0           # already hit 57
    p = wm.bucket_prob_normal(56, 2, 56, 57, floor=57)
    expect = (wm.normal_cdf(57.5, 56, 2) - wm.normal_cdf(56.5, 56, 2)) / (1 - wm.normal_cdf(56.5, 56, 2))
    assert p == pytest.approx(expect)
    edges = [(lo, lo + 1) for lo in range(40, 80, 2)]
    assert sum(wm.bucket_prob_normal(56, 2, lo, hi, floor=57) for lo, hi in edges) == pytest.approx(1.0, abs=1e-6)


def test_ensemble_matches_normal_when_members_agree():
    assert wm.bucket_prob_ensemble([56.5] * 30, 56, 57, smooth_sd=2) == pytest.approx(
        wm.bucket_prob_normal(56.5, 2, 56, 57))
    vals = [52, 54, 55, 56, 57, 58, 60]
    edges = [(lo, lo + 1) for lo in range(30, 90, 2)]
    assert sum(wm.bucket_prob_ensemble(vals, lo, hi, floor=55) for lo, hi in edges) == pytest.approx(1.0, abs=1e-6)


def test_brier():
    assert wm.brier([0.9, 0.2], [1, 0]) == pytest.approx((0.01 + 0.04) / 2)


# ---------- logger pieces ----------

CLI_TEXT = """
CLIMATE REPORT
NATIONAL WEATHER SERVICE PEACHTREE CITY GA
...THE ATLANTA CLIMATE SUMMARY FOR DECEMBER 10 2026...
WEATHER ITEM   OBSERVED TIME   RECORD YEAR NORMAL DEPARTURE LAST
TEMPERATURE (F)
 YESTERDAY
  MAXIMUM         57    305 PM  75    1971  57      0       60
  MINIMUM         41    705 AM  14    1962  38      3       39
"""


def test_parse_climate_report():
    assert wl.parse_cli(CLI_TEXT) == (date(2026, 12, 10), 57)
    assert wl.parse_cli("nothing useful here") is None


def test_climate_day_uses_standard_time():
    # 04:30 UTC on Dec 10 is 23:30 EST on Dec 9: still Dec 9's climate day, which began 05:00 UTC
    day, start = wl.climate_day_window(-5, datetime(2026, 12, 10, 4, 30, tzinfo=timezone.utc))
    assert day == date(2026, 12, 9) and start == datetime(2026, 12, 9, 5, 0, tzinfo=timezone.utc)


def test_ensemble_member_parsing():
    daily = {"time": ["2026-12-10", "2026-12-11"], "temperature_2m_max": [56.0, 60.0],
             "temperature_2m_max_member01": [55.0, 61.0], "temperature_2m_max_member02": [57.5, None]}
    assert wl.ensemble_members(daily) == {"2026-12-10": [56.0, 55.0, 57.5], "2026-12-11": [60.0, 61.0]}


def test_full_run_with_one_source_down(tmp_path, monkeypatch):
    monkeypatch.setattr(wl, "OUT", str(tmp_path))
    monkeypatch.setattr(wl.time, "sleep", lambda s: None)
    now = datetime(2026, 12, 10, 17, 0, tzinfo=timezone.utc)

    def fake_get(url, params=None, tries=3):
        if url.endswith("/points/33.6407,-84.4277"):
            return 200, {"properties": {"forecast": "https://api.weather.gov/gridpoints/FFC/50,86/forecast"}}
        if url.endswith("/forecast") and url != wl.OPEN_METEO:
            return 200, {"properties": {"periods": [
                {"isDaytime": True, "startTime": "2026-12-10T06:00:00-05:00", "temperature": 57, "temperatureUnit": "F"},
                {"isDaytime": False, "startTime": "2026-12-10T18:00:00-05:00", "temperature": 41, "temperatureUnit": "F"},
                {"isDaytime": True, "startTime": "2026-12-11T06:00:00-05:00", "temperature": 61, "temperatureUnit": "F"}]}}
        if url == wl.OPEN_METEO:
            return 200, {"daily": {"time": ["2026-12-10", "2026-12-11"],
                                   "temperature_2m_max_gfs_seamless": [56.8, 60.1],
                                   "temperature_2m_max_ecmwf_ifs025": [57.4, 61.0]}}
        if url == wl.ENSEMBLE:
            return 503, {}                                   # ensemble service down
        if url.endswith("/stations/KATL/observations"):
            assert params["start"] == "2026-12-10T05:00:00Z"   # climate day starts at EST midnight
            return 200, {"features": [{"properties": {"temperature": {"value": 12.2}, "timestamp": "2026-12-10T15:52:00+00:00"}},
                                      {"properties": {"temperature": {"value": 13.9}, "timestamp": "2026-12-10T16:52:00+00:00"}},
                                      {"properties": {"temperature": {"value": None}, "timestamp": "2026-12-10T16:00:00+00:00"}}]}
        if url.endswith("/products/types/CLI/locations/ATL"):
            return 200, {"@graph": [{"id": "abc", "issuanceTime": "2026-12-11T06:30:00+00:00"}]}
        if url.endswith("/products/abc"):
            return 200, {"productText": CLI_TEXT}
        if url == wl.KALSHI + "/events":
            return 200, {"events": [{"event_ticker": "KXHIGHTATL-26DEC10", "markets": [
                {"ticker": "KXHIGHTATL-26DEC10-B56.5", "yes_sub_title": "56° to 57°", "yes_bid": 10, "yes_ask": 12}]}]}
        return 404, {}
    monkeypatch.setattr(wl, "get", fake_get)

    counts, problems = wl.run({"Atlanta": wl.CITIES["Atlanta"]}, now)
    assert counts == {"forecasts": 6, "observations": 1, "actuals": 1, "markets": 1}
    assert len(problems) == 1 and "ensemble" in problems[0]
    obs = list(csv.DictReader(open(tmp_path / "observations.csv", encoding="utf-8")))
    assert obs[0]["max_so_far_f"] == "57.0" and obs[0]["climate_date"] == "2026-12-10"
    fc = list(csv.DictReader(open(tmp_path / "forecasts.csv", encoding="utf-8")))
    assert {r["source"] for r in fc} == {"nws", "openmeteo_gfs_seamless", "openmeteo_ecmwf_ifs025"}
    act = list(csv.DictReader(open(tmp_path / "actuals.csv", encoding="utf-8")))
    assert act[0]["high_f"] == "57" and act[0]["preliminary"] == ""      # issued after the day ended

    counts, _ = wl.run({"Atlanta": wl.CITIES["Atlanta"]}, now)
    assert counts["actuals"] == 0                                          # same report not logged twice
