"""Tests for the weather backtest, live weather market logging and the gap report. Offline."""
import os
import sys
from datetime import date, datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import weather_backtest as wb  # noqa: E402
import weather_logger as wl  # noqa: E402
import price_history_report as ph  # noqa: E402


def test_market_date_and_range():
    assert wb.market_date("KXHIGHMIA-26DEC10") == date(2026, 12, 10)
    assert wb.market_range({"yes_sub_title": "56° to 57°"}) == (56, 57)
    assert wb.market_range({"yes_sub_title": "39° or below"}) == (None, 39)
    assert wb.market_range({"yes_sub_title": "62° or above"}) == (62, None)
    assert wb.market_range({"strike_type": "between", "floor_strike": 50, "cap_strike": 51}) == (50, 51)


def test_candle_quotes_both_formats():
    assert wb.candle_quote({"yes_bid": {"close": 23}, "yes_ask": {"close": 25}}) == (0.23, 0.25)
    assert wb.candle_quote({"yes_bid": {"close_dollars": "0.23"}, "yes_ask": {"close_dollars": "0.25"}}) == (0.23, 0.25)
    cs = [{"end_period_ts": 100, "yes_bid": {"close": 10}, "yes_ask": {"close": 12}},
          {"end_period_ts": 200, "yes_bid": {"close": 20}, "yes_ask": {"close": 22}},
          {"end_period_ts": 300, "yes_bid": {"close": 30}, "yes_ask": {"close": 32}}]
    assert wb.quote_at(cs, 250) == (0.20, 0.22)          # latest candle before the decision, never after
    assert wb.quote_at(cs, 50) is None


def test_realized_high_from_winning_range():
    assert wb.realized_high([((54, 55), False), ((56, 57), True)]) == 56.5
    assert wb.realized_high([((None, 39), True)]) == 39


def test_daily_max_by_lead_averages_models():
    hourly = {"time": ["2026-12-10T13:00", "2026-12-10T15:00", "2026-12-11T15:00"],
              "temperature_2m_previous_day1_gfs_seamless": [55, 57, 60],
              "temperature_2m_previous_day1_ecmwf_ifs025": [56, 59, 62],
              "temperature_2m_previous_day2_gfs_seamless": [50, 52, None]}
    out = wb.daily_max_by_lead(hourly)
    assert out[("2026-12-10", 1)] == 58 and out[("2026-12-11", 1)] == 61 and out[("2026-12-10", 2)] == 52


def test_decision_time_is_local_standard_time():
    assert wb.decision_time(date(2026, 12, 10), 1, 16, -5) == datetime(2026, 12, 9, 21, tzinfo=timezone.utc)


def test_backtest_walk_forward_with_known_bias(monkeypatch, tmp_path):
    """Forecasts always run 2° too cold. The model should learn that from earlier days only,
    start once 10 past days exist, and beat a market that ignores it."""
    monkeypatch.setattr(wb, "CACHE", str(tmp_path))
    days = [date(2026, 11, 1) + timedelta(days=i) for i in range(16)]
    true_high = {d: 60 + (i % 5) * 2 for i, d in enumerate(days)}           # 60, 62, 64, 66, 68, ...
    markets, candles = [], {}
    for d in days:
        for lo in range(54, 76, 2):
            t = f"KXHIGHMIA-{d:%y}{d.strftime('%b').upper()}{d:%d}-B{lo + 0.5}"
            won = lo <= true_high[d] <= lo + 1
            markets.append({"ticker": t, "event_ticker": f"KXHIGHMIA-{d:%y}{d.strftime('%b').upper()}{d:%d}",
                            "yes_sub_title": f"{lo}° to {lo + 1}°", "result": "yes" if won else "no"})
            # a naive market: centred on the cold forecast, so it under-prices the real range
            fc = true_high[d] - 2
            p = 0.6 if lo <= fc <= lo + 1 else 0.05
            ts = int(wb.decision_time(d, 0, 10, -5).timestamp())
            candles[t] = [{"end_period_ts": ts - 3600, "yes_bid": {"close": round(p * 100) - 1},
                           "yes_ask": {"close": round(p * 100) + 1}},
                          {"end_period_ts": ts + 3600, "yes_bid": {"close": 99}, "yes_ask": {"close": 100}}]
    hourly = {"time": [], "temperature_2m_previous_day1_gfs_seamless": [], "temperature_2m_previous_day2_gfs_seamless": []}
    for d in [days[0] - timedelta(days=i) for i in range(1, 14)] + days:
        hourly["time"].append(f"{d.isoformat()}T15:00")
        cold = true_high.get(d, 60) - 2
        hourly["temperature_2m_previous_day1_gfs_seamless"].append(cold)
        hourly["temperature_2m_previous_day2_gfs_seamless"].append(None)        # no day-ahead forecasts here

    def fake(url, params, key, refresh=False):
        if url.endswith("/markets"):
            return {"markets": markets, "cursor": ""}
        if "candlesticks" in url:
            return {"candlesticks": candles[url.split("/markets/")[1].split("/")[0]]}
        if url == wb.PREVIOUS_RUNS:
            return {"hourly": hourly}
        raise AssertionError(url)
    monkeypatch.setattr(wb, "cached_get", fake)
    rows, trades, problem = wb.backtest_city("Miami", wb.CITIES["Miami"], days=30, edge_cents=5, contracts=10,
                                             now=datetime(2026, 11, 20, tzinfo=timezone.utc))
    assert problem is None
    tested_days = sorted({r["date"] for r in rows})
    assert tested_days[0] == days[10].isoformat()                         # needs 10 earlier days first
    assert {r["decision"] for r in rows} == {"same-day"}
    # learned the cold bias: 2° plus 0.5° because these highs always sit at the bottom of their range
    assert all(r["bias_f"] == 2.5 for r in rows)
    assert all(r["market_ask"] < 1 for r in rows)                         # never used the post-decision candle
    s = wb.summarize(rows, trades)["same-day"]
    assert s["brier_model"] < s["brier_market"]
    assert s["trades"] > 0 and s["pnl"] > 0


def test_logger_records_kalshi_weather_ranges(monkeypatch):
    def fake_get(url, params=None, tries=3):
        assert params["series_ticker"] == "KXHIGHMIA"
        return 200, {"events": [{"event_ticker": "KXHIGHMIA-26DEC11", "markets": [
            {"ticker": "KXHIGHMIA-26DEC11-B84.5", "yes_sub_title": "84° to 85°", "yes_bid": 30, "yes_ask": 33, "volume": 900},
            {"ticker": "KXHIGHMIA-26DEC11-T88", "yes_sub_title": "88° or above", "yes_bid_dollars": "0.0500",
             "yes_ask_dollars": "0.0700"}]}]}
    monkeypatch.setattr(wl, "get", fake_get)
    rows = wl.kalshi_markets("Miami", wl.CITIES["Miami"], datetime(2026, 12, 10, tzinfo=timezone.utc))
    assert [(r["date"], r["range_lo"], r["range_hi"], r["yes_bid"], r["yes_ask"]) for r in rows] == [
        ("2026-12-11", 84, 85, 0.30, 0.33), ("2026-12-11", 88, "", 0.05, 0.07)]


def test_gap_report():
    rows = []
    for i, (net, size) in enumerate([(-1, 50), (2.5, 40), (3.0, 40), (1.0, 2), (-0.5, 60)]):
        rows.append({"timestamp_utc": f"2026-12-10T16:{i:02d}:00+00:00", "kalshi_ticker": "KXHIGHMIA-26DEC10-B85.5",
                     "poly_slug": "p", "best_net_cents": net, "best_hedge_size": size,
                     "kalshi_yes_bid": 0.10, "kalshi_yes_ask": 0.12, "poly_yes_bid": 0.09, "poly_yes_ask": 0.13})
    c = ph.analyze(rows, min_net=0, min_size=20)["temperature"]
    assert (c["pairs"], c["snapshots"], c["positive"], c["positive_sized"], c["longest_gap"]) == (1, 5, 3, 2, 2)
    assert c["max_net"] == 3.0 and ph.median(c["k_spreads"]) == pytest.approx(2.0)
