"""Tests for the scanner. No internet or API key needed."""
import csv
import json
import os
import sys
import types
from datetime import datetime, timezone

import pytest
import requests

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import scanner as sc  # noqa: E402
import rules_checker as rc  # noqa: E402


def ev(id_, title, date, markets):
    e = {"id": id_, "title": title, "date": sc.parse_date(date),
         "markets": [{"id": i, "label": l, "raw": {}} for i, l in markets]}
    e["tokens"], e["grams"] = sc.tokens(title), sc.trigrams(title)
    return e


def test_team_names_line_up():
    assert {"nfl_min", "nfl_ne"} <= sc.tokens("Minnesota vs New England")
    assert {"nfl_min", "nfl_ne"} <= sc.tokens("MIN Vikings vs NE Patriots")
    assert "nfl_min" not in sc.tokens("min temperature in NYC")      # lowercase 'min' isn't a team


def test_numbers_and_synonyms():
    assert "45000" in sc.tokens("BTC above $45k") and "bitcoin" in sc.tokens("BTC above $45k")
    assert "45000" in sc.tokens("45,000 to 49,999.99")
    assert "jan" in sc.tokens("January 2027") and "fed" in sc.tokens("Federal Reserve decision")


def test_same_game_scores_high_and_dates_gate():
    k = ev("KXNFLGAME-26DEC10MINNE", "Minnesota vs New England", "2026-12-11T01:15:00Z", [])
    p = ev("nfl-min-ne-2026-12-10", "MIN Vikings vs NE Patriots", "2026-12-11T04:30:00Z", [])
    assert sc.similarity(k, p) > 0.5
    later = ev("x", "Minnesota vs New England", "2027-01-20T01:15:00Z", [])
    assert sc.similarity(later, p) == -1.0                        # weeks apart: different game


def test_candidate_pairs_picks_the_right_event():
    kal = [ev("K1", "Minnesota vs New England", "2026-12-11T01:00:00Z", []),
           ev("K2", "Buffalo vs Green Bay", "2026-12-14T01:00:00Z", []),
           ev("K3", "Bitcoin price at the end of 2026", "2027-01-01T05:00:00Z", [])]
    pol = [ev("P1", "MIN Vikings vs NE Patriots", "2026-12-11T01:00:00Z", []),
           ev("P2", "Bitcoin price at the end of 2026?", "2027-01-01T05:00:00Z", []),
           ev("P3", "Who will win the Oscar for best picture", "2027-03-01T00:00:00Z", [])]
    got = {p["id"]: k["id"] for k, p, _ in sc.candidate_pairs(kal, pol)}
    assert got == {"P1": "K1", "P2": "K3"}


def test_validate_pairs_drops_made_up_ids_and_duplicates():
    k = ev("K", "Bitcoin", None, [("KB1", "45,000 to 49,999.99"), ("KB2", "50,000 to 54,999.99")])
    p = ev("P", "Bitcoin", None, [("pb1", "45,000 to 49,999.99"), ("pb2", "50,000 to 54,999.99")])
    ans = {"same_event": True, "pairs": [{"kalshi": "KB1", "poly": "pb1"}, {"kalshi": "KB1", "poly": "pb2"},
                                          {"kalshi": "FAKE", "poly": "pb2"}, {"kalshi": "KB2", "poly": "pb2"}]}
    out = sc.validate_pairs(ans, k, p)
    assert [(x["kalshi_ticker"], x["poly_slug"]) for x in out] == [("KB1", "pb1"), ("KB2", "pb2")]
    assert sc.validate_pairs({"same_event": False, "pairs": ans["pairs"]}, k, p) == []


def test_full_scan_simulated(tmp_path, monkeypatch):
    K, P = rc.KALSHI_API, rc.POLY_US_API
    kal_events = {"events": [{"event_ticker": "KXBTCY-27JAN0100", "title": "Bitcoin price at the end of 2026",
        "markets": [{"ticker": "KXBTCY-B47500", "yes_sub_title": "45,000 to 49,999.99", "status": "active",
                     "close_time": "2027-01-01T05:00:00Z", "yes_bid": 23, "yes_ask": 24},
                    {"ticker": "KXBTCY-B52500", "yes_sub_title": "50,000 to 54,999.99", "status": "active",
                     "close_time": "2027-01-01T05:00:00Z", "yes_bid": 20, "yes_ask": 21}]},
        {"event_ticker": "KXMVE-PARLAY", "title": "Parlay", "markets": [{"ticker": "x"}]}], "cursor": ""}
    poly_events = {"events": [{"slug": "btc-pricerange-yr-12-31-2026", "title": "Bitcoin price at the end of 2026?",
        "endTime": "2027-01-01T05:00:00Z", "markets": [{"slug": "pm-47500", "title": "45,000 to 49,999.99"},
                                                       {"slug": "pm-52500", "title": "50,000 to 54,999.99"}]}]}
    bbo = {"pm-47500": ("0.27", "0.28"), "pm-52500": ("0.19", "0.20")}

    def gj(url, params=None):
        if url == f"{K}/events": return 200, kal_events
        if url == f"{P}/v1/events": return 200, poly_events if params["offset"] == 0 else {"events": []}
        for slug, (bid, ask) in bbo.items():
            if url == f"{P}/v1/markets/{slug}/bbo":
                return 200, {"marketData": {"bestBid": {"value": bid}, "bestAsk": {"value": ask}}}
        return 404, {}
    monkeypatch.setattr(rc, "get_json", gj)
    monkeypatch.setattr(sc, "QUOTE_PAUSE", 0)
    for name in ("MATCHES_FILE", "MATCHES_CSV", "PAIRS_CSV"):
        monkeypatch.setattr(sc, name, str(tmp_path / os.path.basename(getattr(sc, name))))
    monkeypatch.setattr(sc, "HISTORY_CSV", str(tmp_path / "history" / "prices.csv"))

    answer = {"same_event": True, "pairs": [{"kalshi": "KXBTCY-B47500", "poly": "pm-47500"},
                                            {"kalshi": "KXBTCY-B52500", "poly": "pm-52500"}]}
    calls = []
    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                calls.append(kw)
                return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=json.dumps(answer))])
    monkeypatch.setattr(sc.anthropic, "Anthropic", lambda api_key: Client())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")

    monkeypatch.setattr(sys, "argv", ["scanner.py"])
    sc.main()
    assert len(calls) == 1 and "KXMVE" not in calls[0]["messages"][0]["content"]
    rows = list(csv.DictReader(open(tmp_path / "matches.csv", encoding="utf-8")))
    assert [r["kalshi_ticker"] for r in rows][0] == "KXBTCY-B47500"     # bigger gap ranked first
    # 45k range: YES Kalshi 24c + NO Poly (1 - 0.27) = 97c -> 3c gross, minus Kalshi fee
    assert float(rows[0]["best_gross_cents"]) == pytest.approx(3.0)
    assert float(rows[0]["best_net_cents"]) < 3.0
    pairs = list(csv.DictReader(open(tmp_path / "pairs_found.csv", encoding="utf-8")))
    assert pairs[0]["polymarket"] == "https://polymarket.us/event/btc-pricerange-yr-12-31-2026"
    assert len(pairs) == 2                                  # neither pair has been rules-checked yet

    # second run: known matches, no new AI calls; history grows
    sc.main()
    assert len(calls) == 1
    hist = list(csv.DictReader(open(tmp_path / "history" / "prices.csv", encoding="utf-8")))
    assert len(hist) == 4

    # prices only: no AI and no full Kalshi listing (single-market lookups instead)
    def gj2(url, params=None):
        if url == f"{K}/markets/KXBTCY-B47500":
            return 200, {"market": {"ticker": "KXBTCY-B47500", "status": "active", "yes_bid": 25, "yes_ask": 26}}
        if url == f"{K}/events": raise AssertionError("prices-only shouldn't list every event")
        return gj(url, params)
    monkeypatch.setattr(rc, "get_json", gj2)
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setattr(sys, "argv", ["scanner.py", "--prices-only"])
    sc.main()
    hist = list(csv.DictReader(open(tmp_path / "history" / "prices.csv", encoding="utf-8")))
    assert len(hist) == 5          # the 50k Kalshi market wasn't returned (closed), so 1 new row


def test_prioritize_soonest_first_and_skips_far_away():
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    game = (ev("K1", "Minnesota vs New England", "2026-12-11T01:00:00Z", []),
            ev("P1", "MIN Vikings vs NE Patriots", "2026-12-11T01:00:00Z", []), 0.5)
    btc = (ev("K2", "Bitcoin end of 2026", "2027-01-01T05:00:00Z", []),
           ev("P2", "Bitcoin end of 2026", "2027-01-01T05:00:00Z", []), 0.9)
    senate = (ev("K3", "2028 Ohio Senate", "2028-11-07T00:00:00Z", []),
              ev("P3", "2028 Ohio Senate", "2028-11-07T00:00:00Z", []), 0.95)
    out = sc.prioritize([senate, btc, game], now=now, days=60)
    assert [k["id"] for k, _, _ in out] == ["K1", "K2"]            # 2028 race skipped, game first
    assert len(sc.prioritize([senate, btc, game], now=now, days=0)) == 3


def test_liquidity_flags_wide_or_missing_quotes():
    ok = {"yes_bid": 0.23, "yes_ask": 0.24}
    assert sc.liquidity(ok, {"yes_bid": 0.22, "yes_ask": 0.23}) == "ok"
    assert sc.liquidity(ok, {"yes_bid": 0.03, "yes_ask": 0.65}) == "thin"   # from the real 2028 run
    assert sc.liquidity(ok, {"yes_bid": None, "yes_ask": 0.30}) == "thin"


def test_unpriced_pairs_are_reported_not_dropped(monkeypatch):
    pairs = [{"kalshi_ticker": t, "poly_slug": s, "kalshi_outcome": t, "poly_outcome": s,
              "poly_event": "e", "event": "E", "event_date": ""} for t, s in
             [("KA", "pa"), ("KB", "pb"), ("KC", "pc")]]
    raw = {"KA": {"yes_bid": 23, "yes_ask": 24}, "KB": {"yes_bid": 10, "yes_ask": 12}}
    kal = [{"markets": [{"id": t, "raw": m} for t, m in raw.items()]}]
    def gj(url, params=None):
        if url.endswith("/pc/bbo"):
            return 404, {}
        if url.endswith("/pa/bbo"):
            return 200, {"marketData": {"bestBid": {"value": "0.27"}, "bestAsk": {"value": "0.28"}}}
        if url.endswith("/pb/bbo"):
            return 200, {"marketData": {}}                                    # no orders
        return 404, {}                                                        # KC: gone from Kalshi
    monkeypatch.setattr(rc, "get_json", gj)
    monkeypatch.setattr(sc, "QUOTE_PAUSE", 0)
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    rows = sc.price_pairs(pairs, kal)
    assert [(r["kalshi_ticker"], r["status"]) for r in rows] == [
        ("KA", "priced"), ("KB", "no orders on Polymarket US"), ("KC", "closed on Kalshi")]


def test_different_players_dont_match():
    a = ev("K", "Ashley Lahey vs. Chihiro Muramatsu", "2026-12-10T12:00:00Z", [])
    b = ev("P", "Ashley Kratzer vs. Chiara Muratori", "2026-12-10T12:00:00Z", [])
    same = ev("P2", "Ashley Lahey vs Chihiro Muramatsu", "2026-12-10T12:00:00Z", [])
    assert sc.similarity(a, b) < sc.MIN_SCORE
    assert sc.similarity(a, same) > 0.6


def test_prioritize_most_traded_first_skips_untraded_and_finished():
    now = datetime(2026, 12, 10, 16, tzinfo=timezone.utc)
    def pair(i, date, liq, vol):
        k = ev("K" + i, "x", date, [])
        p = ev("P" + i, "x", date, [])
        p["liquidity"], p["volume"] = liq, vol
        return (k, p, 0.5)
    tennis_done = pair("1", "2026-12-09T15:00:00Z", 50, 100)   # already over
    untraded = pair("2", "2026-12-12T00:00:00Z", 0, 0)        # no open orders
    fed = pair("3", "2027-01-27T19:00:00Z", 90000, 5e6)
    nfl = pair("4", "2026-12-11T04:00:00Z", 40000, 2e6)
    out = sc.prioritize([tennis_done, untraded, nfl, fed], now=now, days=60, field="liquidity")
    assert [k["id"] for k, _, _ in out] == ["K3", "K4"]


def test_activity_field_falls_back_when_api_reports_zero():
    events = [{"liquidity": 0, "volume": 0} for _ in range(400)]
    assert sc.activity_field(events) is None                       # nothing filtered out
    for e in events[:5]:
        e["volume"] = 10
    assert sc.activity_field(events) == "volume"
    for e in events[:5]:
        e["liquidity"] = 100
    assert sc.activity_field(events) == "liquidity"


def test_prioritize_without_activity_info_keeps_everything_in_window():
    now = datetime(2026, 12, 10, 16, tzinfo=timezone.utc)
    k, p = ev("K", "x", "2026-12-12T00:00:00Z", []), ev("P", "x", "2026-12-12T00:00:00Z", [])
    p["liquidity"] = 0
    assert len(sc.prioritize([(k, p, 0.5)], now=now, days=60, field=None)) == 1


def test_get_page_retries_when_rate_limited(monkeypatch):
    replies = iter([(429, {}), (429, {}), (200, {"events": []})])
    monkeypatch.setattr(rc, "get_json", lambda url, params=None: next(replies))
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    assert sc.get_page("u", {}) == (200, {"events": []})


def test_extract_json_handles_extra_words():
    assert sc.extract_json('Here you go:\n```json\n{"same_event": true, "pairs": []}\n```') == \
        {"same_event": True, "pairs": []}
    with pytest.raises(ValueError):
        sc.extract_json('{"same_event": true, "pairs": [{"kalshi": "KX')        # cut off


def test_pairing_retries_once_when_answer_is_cut_off():
    k = ev("K", "Bitcoin", None, [("KB1", "45,000 to 49,999.99")])
    p = ev("P", "Bitcoin", None, [("pb1", "45,000 to 49,999.99")])
    answers = iter(['{"same_event": true, "pairs": [{"kalshi": "KB',
                    '{"same_event": true, "pairs": [{"kalshi": "KB1", "poly": "pb1"}]}'])
    client = types.SimpleNamespace(messages=types.SimpleNamespace(create=lambda **kw: types.SimpleNamespace(
        content=[types.SimpleNamespace(type="text", text=next(answers))])))
    assert [x["kalshi_ticker"] for x in sc.ask_claude_to_pair(client, k, p)] == ["KB1"]


def test_rate_limited_price_lookup_is_retried_not_called_no_orders(monkeypatch):
    replies = iter([(429, {}), (200, {"marketData": {"bids": [{"px": {"value": "0.40"}, "qty": "25"}],
                                                      "offers": [{"px": {"value": "0.42"}, "qty": "10"}]}})])
    monkeypatch.setattr(rc, "get_json", lambda url, params=None: next(replies))
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    status, q = sc.poly_book("x")
    assert status == 200 and q["yes_bid"] == 0.40 and q["bid_size"] == 25


def test_scan_survives_internet_dropping_and_keeps_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(sc, "MATCHES_FILE", str(tmp_path / "matches.json"))
    monkeypatch.setattr(sc.time, "sleep", lambda s: None)
    def offline(url, params=None):
        raise requests.ConnectionError("getaddrinfo failed")
    monkeypatch.setattr(rc, "get_json", offline)
    good = {"same_event": True, "pairs": [{"kalshi": "KA1", "poly": "pa1"}]}
    calls = iter([json.dumps(good)] + ["boom"] * 50)
    class Client:
        class messages:
            @staticmethod
            def create(**kw):
                text = next(calls)
                if text == "boom":
                    raise sc.anthropic.APIConnectionError(request=None)
                return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text=text)])
    cands = [(ev(f"K{i}", f"Austin low {i}", None, [("KA1", "30 to 31")]),
              ev(f"P{i}", f"Austin low {i}", None, [("pa1", "30 to 31"), ("px", "Austin vs Dallas")]), 0.9)
             for i in range(20)]
    monkeypatch.setattr(sc, "candidate_pairs", lambda k, p: cands)
    cache = {"checked": {}, "pairs": []}
    asked = sc.find_new_matches([], [], cache, max_ai=100, client=Client(), days=0)
    assert asked == 1                                         # first check worked before the drop
    saved = json.load(open(tmp_path / "matches.json", encoding="utf-8"))
    assert len(saved["pairs"]) == 1                           # saved immediately, not lost


def test_pairs_found_skips_already_checked(tmp_path, monkeypatch):
    for name in ("MATCHES_CSV", "PAIRS_CSV"):
        monkeypatch.setattr(sc, name, str(tmp_path / os.path.basename(getattr(sc, name))))
    monkeypatch.setattr(sc, "HISTORY_CSV", str(tmp_path / "history" / "prices.csv"))
    base = {"status": "priced", "poly_event": "e", "poly_outcome": "x", "event": "E", "kalshi_outcome": "x"}
    rows = [{**base, "kalshi_ticker": "K1", "poly_slug": "p1", "verdict": "LIKELY_EQUIVALENT"},
            {**base, "kalshi_ticker": "K2", "poly_slug": "p2", "verdict": ""}]
    sc.write_outputs(rows, datetime(2026, 12, 10, tzinfo=timezone.utc))
    got = list(csv.DictReader(open(tmp_path / "pairs_found.csv", encoding="utf-8")))
    assert [r["kalshi"] for r in got] == ["K2"]
