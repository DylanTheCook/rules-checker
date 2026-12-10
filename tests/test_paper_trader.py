"""Tests for order books, verdict tagging, settlements and the paper trader. Offline."""
import csv
import os
import sys
from datetime import datetime, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import rules_checker as rc  # noqa: E402
import scanner as sc  # noqa: E402
import paper_trader as pt  # noqa: E402


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(sc, "QUOTE_PAUSE", 0)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)


# ---------- order books ----------

def test_kalshi_book_both_formats(monkeypatch):
    old = {"orderbook": {"yes": [[20, 5], [23, 40]], "no": [[70, 10], [75, 15]]}}
    new = {"orderbook": {"yes_dollars": [["0.20", 5], ["0.23", 40]], "no_dollars": [["0.75", 15]]}}
    for data in (old, new):
        monkeypatch.setattr(rc, "get_json", lambda url, params=None, d=data: (200, d))
        status, q = sc.kalshi_book("T")
        assert q["yes_bid"] == 0.23 and q["bid_size"] == 40
        assert q["yes_ask"] == pytest.approx(0.25) and q["ask_size"] == 15     # 1 - best NO bid 0.75


def test_poly_book_sizes_and_closed(monkeypatch):
    book = {"marketData": {"bids": [{"px": {"value": "0.40"}, "qty": "12"}, {"px": {"value": "0.38"}, "qty": "90"}],
                           "offers": [{"px": {"value": "0.45"}, "qty": "30"}], "state": "MARKET_STATE_OPEN"}}
    monkeypatch.setattr(rc, "get_json", lambda url, params=None: (200, book))
    status, q = sc.poly_book("s")
    assert (q["yes_bid"], q["bid_size"], q["yes_ask"], q["ask_size"], q["closed"]) == (0.40, 12, 0.45, 30, False)


def test_hedge_size_uses_the_right_sides():
    pa = {"bid_size": 40, "ask_size": 15}
    pb = {"bid_size": 12, "ask_size": 30}
    assert sc.hedge_size(1, pa, pb) == 12      # Kalshi ask 15, Polymarket bid 12
    assert sc.hedge_size(2, pa, pb) == 30      # Kalshi bid 40, Polymarket ask 30


# ---------- verdicts ----------

def test_your_verdict_beats_the_tools(tmp_path, monkeypatch):
    log = tmp_path / "log.csv"
    with open(log, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=rc.LOG_COLUMNS)
        w.writeheader()
        w.writerow({"kalshi_id": "K1", "polymarket_id": "p1", "tool_verdict": "RISKY", "my_verdict": ""})
        w.writerow({"kalshi_id": "K1", "polymarket_id": "p1", "tool_verdict": "EQUIVALENT_EXCEPT_EDGE_CASES",
                    "my_verdict": "RISKY"})
        w.writerow({"kalshi_id": "K2", "polymarket_id": "p2", "tool_verdict": "LIKELY_EQUIVALENT", "my_verdict": ""})
    monkeypatch.setattr(rc, "LOG_FILE", str(log))
    v = sc.load_verdicts()
    assert v[("K1", "p1")] == "RISKY" and v[("K2", "p2")] == "LIKELY_EQUIVALENT"


# ---------- settlements ----------

def test_record_settlements_flags_different_results(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "SETTLEMENTS_CSV", str(tmp_path / "settlements.csv"))
    results = {"KATL": ("settled", "no"), "KMIA": ("settled", "yes"), "KFUT": ("active", "")}
    poly = {"patl": 1.0, "pmia": 1.0}
    def gj(url, params=None):
        for t, (st, res) in results.items():
            if url.endswith(f"/markets/{t}"):
                return 200, {"market": {"status": st, "result": res}}
        for s, v in poly.items():
            if url.endswith(f"/markets/{s}/settlement"):
                return 200, {"slug": s, "settlement": v}
        return 404, {}
    monkeypatch.setattr(rc, "get_json", gj)
    pairs = [{"kalshi_ticker": "KATL", "poly_slug": "patl", "event": "Atlanta high", "event_date": "2026-12-11T00:00:00+00:00"},
             {"kalshi_ticker": "KMIA", "poly_slug": "pmia", "event": "Miami high", "event_date": "2026-12-11T00:00:00+00:00"},
             {"kalshi_ticker": "KFUT", "poly_slug": "pfut", "event": "Later", "event_date": "2027-01-01T00:00:00+00:00"}]
    now = datetime(2026, 12, 11, 12, tzinfo=timezone.utc)
    done = sc.record_settlements(pairs, now)
    got = {r["kalshi_ticker"]: r["same"] for r in done}
    assert got == {"KATL": "NO", "KMIA": "yes"}                   # Atlanta settled differently
    rows = list(csv.DictReader(open(tmp_path / "settlements.csv", encoding="utf-8")))
    assert len(rows) == 2                                          # the future event wasn't checked
    assert sc.record_settlements(pairs, now) == []                 # nothing new the second time


def test_history_file_upgraded_to_new_columns(tmp_path, monkeypatch):
    path = tmp_path / "history" / "prices.csv"
    path.parent.mkdir()
    path.write_text("timestamp_utc,kalshi_ticker,poly_slug,best_net_cents\n2026-12-10T16:00:00+00:00,K,p,1.5\n",
                    encoding="utf-8")
    monkeypatch.setattr(sc, "HISTORY_CSV", str(path))
    sc.upgrade_history_header()
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    assert list(rows[0].keys()) == sc.HISTORY_COLUMNS and rows[0]["best_net_cents"] == "1.5"


# ---------- paper trader ----------

def snap(ts, k, p, kb, ka, pb, pa, net, hedge, size, verdict):
    return {"timestamp_utc": ts, "kalshi_ticker": k, "poly_slug": p, "kalshi_yes_bid": kb, "kalshi_yes_ask": ka,
            "poly_yes_bid": pb, "poly_yes_ask": pa, "best_net_cents": net, "best_hedge": hedge,
            "best_hedge_size": size, "verdict": verdict}


def test_payout_rules():
    assert pt.payout(1, "1", "0") == 2       # YES Kalshi wins, NO Poly wins
    assert pt.payout(1, "1", "1") == 1       # same result: exactly one leg pays
    assert pt.payout(2, "1", "0") == 0       # both legs lost
    assert pt.payout(2, "0", "0.5") == 1.5


def test_simulation_end_to_end():
    H1, H2 = "YES Kalshi + NO Polymarket", "NO Kalshi + YES Polymarket"
    history = [
        # trusted, enough size, settles the same: hedge 1 at 24c + (1 - 0.30) = 94c
        snap("2026-12-10T16:00:00+00:00", "KA", "pa", "0.22", "0.24", "0.30", "0.31", "4.7", H1, "50", "LIKELY_EQUIVALENT"),
        snap("2026-12-10T16:15:00+00:00", "KA", "pa", "0.22", "0.24", "0.30", "0.31", "4.7", H1, "50", "LIKELY_EQUIVALENT"),
        # trusted 'mostly', settles differently the wrong way: both legs lost
        snap("2026-12-10T16:00:00+00:00", "KB", "pb", "0.12", "0.13", "0.08", "0.09", "2.5", H2, "200", "EQUIVALENT_EXCEPT_EDGE_CASES"),
        # flagged risky: skipped
        snap("2026-12-10T16:00:00+00:00", "KC", "pc", "0.10", "0.12", "0.40", "0.45", "27", H1, "30", "RISKY"),
        # too small
        snap("2026-12-10T16:00:00+00:00", "KD", "pd", "0.10", "0.12", "0.20", "0.21", "6", H1, "3", "LIKELY_EQUIVALENT"),
        # still open
        snap("2026-12-10T16:00:00+00:00", "KE", "pe", "0.50", "0.51", "0.54", "0.55", "2.2", H1, "40", "LIKELY_EQUIVALENT"),
    ]
    settlements = [
        {"kalshi_ticker": "KA", "poly_slug": "pa", "kalshi_result": "1", "poly_result": "1", "recorded_utc": "2026-12-11T16:00:00+00:00"},
        {"kalshi_ticker": "KB", "poly_slug": "pb", "kalshi_result": "1", "poly_result": "0", "recorded_utc": "2026-12-11T16:00:00+00:00"},
    ]
    now = datetime(2026, 12, 12, tzinfo=timezone.utc)
    trades = pt.simulate(history, settlements, min_net=2, min_size=20, max_contracts=100, verdicts="loose", now=now)
    by = {t["kalshi_ticker"]: t for t in trades}
    assert set(by) == {"KA", "KB", "KE"}                          # KC risky, KD too small; KA only once
    a = by["KA"]
    fee = rc.leg_fee(0.24, rc.KALSHI_FEE_RATE) + rc.leg_fee(1 - 0.30, rc.POLY_FEE_RATE)
    assert a["contracts"] == 50 and a["status"] == "settled"
    assert a["pnl_dollars"] == pytest.approx(50 * (1 - 0.94 - fee), abs=0.01)
    assert by["KB"]["both_legs_lost"] == "yes" and by["KB"]["pnl_dollars"] < 0
    assert by["KB"]["contracts"] == 100                           # capped at --max-contracts
    assert by["KE"]["status"] == "open"
    s = pt.summarize(trades)
    assert (s["trades"], s["settled"], s["open"], s["both_legs_lost"]) == (3, 2, 1, 1)
    assert s["pnl"] == pytest.approx(a["pnl_dollars"] + by["KB"]["pnl_dollars"], abs=0.01)
    strict = pt.simulate(history, settlements, verdicts="strict", now=now)
    assert {t["kalshi_ticker"] for t in strict} == {"KA", "KE"}


def test_unreadable_kalshi_book_falls_back_to_market_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "DEBUG_BOOK_FILE", str(tmp_path / "debug.json"))
    pairs = [{"kalshi_ticker": "KA", "poly_slug": "pa", "kalshi_outcome": "x", "poly_outcome": "x",
              "poly_event": "e", "event": "E", "event_date": ""}]
    def gj(url, params=None):
        if url.endswith("/markets/KA/orderbook"):
            return 200, {"something_new": {"levels": [1, 2]}}          # a format we don't know
        if url.endswith("/markets/KA"):
            return 200, {"market": {"status": "active", "yes_bid": 23, "yes_ask": 24}}
        if url.endswith("/markets/pa/book"):
            return 200, {"marketData": {"bids": [{"px": {"value": "0.27"}, "qty": "50"}],
                                        "offers": [{"px": {"value": "0.28"}, "qty": "50"}]}}
        return 404, {}
    monkeypatch.setattr(rc, "get_json", gj)
    monkeypatch.setattr(sc, "load_verdicts", lambda: {})
    rows = sc.price_pairs(pairs, [])
    assert rows[0]["status"] == "priced" and rows[0]["kalshi_yes_ask"] == 0.24
    assert rows[0]["kalshi_ask_size"] is None                             # sizes unknown, not made up
    assert (tmp_path / "debug.json").exists()                             # example saved for checking
