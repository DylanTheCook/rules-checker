"""Tests for the best-price finder, data feed and alerts. No internet or API key needed."""
import csv
import json
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import alerts as al  # noqa: E402
import best_price as bp  # noqa: E402
import feed as fd  # noqa: E402

NOW = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)


def row(k="KXTEST-26DEC10-A", p="pm-a", kb=0.40, ka=0.42, pb=0.44, pa=0.46, sizes=(100, 100, 100, 100),
        status="priced", liquidity="ok", verdict="", event="Test event", date="2026-12-11T00:00:00+00:00"):
    s = lambda x: "" if x is None else str(x)
    return {"status": status, "liquidity": liquidity, "verdict": verdict, "event": event,
            "kalshi_ticker": k, "kalshi_outcome": "A", "poly_slug": p, "poly_outcome": "A",
            "kalshi_yes_bid": s(kb), "kalshi_yes_ask": s(ka), "poly_yes_bid": s(pb), "poly_yes_ask": s(pa),
            "kalshi_bid_size": s(sizes[0]), "kalshi_ask_size": s(sizes[1]),
            "poly_bid_size": s(sizes[2]), "poly_ask_size": s(sizes[3]),
            "event_date": date, "poly_event": "pm-event"}


# ---------- best price ----------

def test_cheaper_side_with_fees():
    i = bp.best_prices([row()], kalshi_rate=0.07, poly_rate=0.06)[0]
    # YES: Kalshi 42c + fee vs Polymarket 46c + fee -> Kalshi
    assert i["YES"]["best"] == "Kalshi" and i["YES"]["comparable"]
    k_all = 0.42 + 0.07 * 0.42 * 0.58
    p_all = 0.46 + 0.06 * 0.46 * 0.54
    assert i["YES"]["saving_cents"] == pytest.approx((p_all - k_all) * 100, abs=0.01)
    # NO costs 1 - YES bid: Kalshi 60c, Polymarket 56c -> Polymarket
    assert i["NO"]["best"] == "Polymarket US"
    assert i["NO"]["legs"]["Polymarket US"]["price"] == pytest.approx(0.56)


def test_fees_can_flip_a_tie():
    i = bp.best_prices([row(kb=0.30, ka=0.31, pb=0.30, pa=0.31)], kalshi_rate=0.07, poly_rate=0.0)[0]
    assert i["YES"]["best"] == "Polymarket US" and i["YES"]["saving_cents"] > 0


def test_placeholder_offer_is_not_a_saving():
    # Polymarket has a 99c placeholder ask with a 1c bid: not a real market
    i = bp.best_prices([row(kb=0.01, ka=0.02, pb=0.01, pa=0.99)])[0]
    assert i["YES"]["best"] == "Kalshi"
    assert not i["YES"]["comparable"] and i["YES"]["saving_cents"] is None
    assert "not comparable" in bp.describe(i, "YES")


def test_small_size_flagged_and_ranked_below_real_sizes():
    small = row(k="K1", p="p1", kb=0.20, ka=0.21, pb=0.28, pa=0.30, sizes=(100, 2, 100, 100))
    big = row(k="K2", p="p2", kb=0.40, ka=0.41, pb=0.42, pa=0.44)
    items = bp.by_saving(bp.best_prices([small, big]), "YES")
    assert items[0]["YES"]["small"] is False and items[0]["kalshi_ticker"] == "K2"
    assert items[1]["YES"]["small"] is True


def test_one_platform_only_and_unpriced_rows():
    i = bp.best_prices([row(pb=None, pa=None), row(status="no orders on one side")])
    assert len(i) == 1 and i[0]["YES"]["other"] is None and "only Kalshi" in bp.describe(i[0], "YES")


def test_search_needs_every_word():
    items = bp.best_prices([row(event="Highest temperature in Miami"), row(event="Bitcoin price")])
    assert [i["event"] for i in bp.search(items, "miami temperature")] == ["Highest temperature in Miami"]
    assert len(bp.search(items, "")) == 2


def test_links():
    assert bp.kalshi_url("KXHIGHNY-26DEC10-B40") == "https://kalshi.com/markets/kxhighny"
    assert bp.poly_url("ev") == "https://polymarket.us/event/ev" and bp.poly_url("") == ""


def test_load_rows_fills_event_from_cache(tmp_path):
    r = row()
    r.pop("poly_event")
    with open(tmp_path / "m.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(r))
        w.writeheader()
        w.writerow(r)
    (tmp_path / "m.json").write_text(json.dumps({"pairs": [{"kalshi_ticker": r["kalshi_ticker"],
                                                           "poly_slug": r["poly_slug"], "poly_event": "evt"}]}))
    rows = bp.load_rows(str(tmp_path / "m.csv"), str(tmp_path / "m.json"))
    assert rows[0]["poly_event"] == "evt"
    assert bp.load_rows(str(tmp_path / "missing.csv")) == []


# ---------- feed ----------

def test_feed_rows_and_files(tmp_path):
    rows = [row(), row(k="K2", p="p2", status="closed on Kalshi")]
    checks = {("KXTEST-26DEC10-A", "pm-a"): {"rules_verdict": "RISKY", "rules_high": "1",
                                            "rules_medium": "0", "rules_note": "Different data source."}}
    settle = {("K2", "p2"): {"kalshi_result": "1", "poly_result": "0", "same": "NO"}}
    feed = fd.build_feed(rows, checks, settle, NOW)
    assert feed[0]["status"] == "priced" and feed[0]["cheaper_yes"] == "Kalshi"
    assert feed[0]["rules_verdict"] == "RISKY" and feed[0]["poly_url"].endswith("pm-event")
    assert feed[1]["settled_same"] == "NO" and feed[1]["cheaper_yes"] == ""
    paths = fd.write_feed(feed, NOW, folder=str(tmp_path), sample=True)
    assert (tmp_path / "matched_markets_2026-12-10.csv").exists() and (tmp_path / "README.txt").exists()
    data = json.loads((tmp_path / "latest.json").read_text())
    assert data["count"] == 2 and set(data["columns"]) == set(fd.FEED_COLUMNS)
    assert len(list(csv.DictReader(open(tmp_path / "sample.csv")))) == 1     # only the liquid priced row
    assert len(paths) == 4                    # dated csv, latest.csv, latest.json, sample.csv


def test_public_note_strips_tags_and_trims():
    assert fd.public_note("[Claude review, updated] Real gap: postponed meeting.") == "Real gap: postponed meeting."
    assert len(fd.public_note("word " * 200)) <= 300


def test_sample_caps_rows_per_event():
    feed = [{"status": "priced", "liquidity": "ok", "event": "E1"}] * 10 + \
           [{"status": "priced", "liquidity": "ok", "event": "E2"}] * 2
    assert len(fd.sample_rows(feed)) == 5


# ---------- alerts ----------

def feed_row(**kw):
    base = fd.build_feed([row()], {}, {}, NOW)[0]
    base.update(kw)
    return base


def test_alert_types():
    rows = [feed_row(event_date=(NOW + timedelta(hours=5)).isoformat()),
            feed_row(kalshi_ticker="K2", rules_verdict="RISKY", rules_note="Different source."),
            feed_row(kalshi_ticker="K3", status="closed on Kalshi", settled_same="NO",
                     kalshi_settled="1", poly_settled="0")]
    found = al.find_alerts(rows, NOW, gap_cents=0.5)
    kinds = [a["type"] for a in found]
    assert kinds.count("new market") == 3
    assert "closing soon" in kinds and "rules differ" in kinds and "settled apart" in kinds
    assert any(a["type"] == "price gap" and "YES" in a["message"] for a in found)
    gone = al.find_alerts([feed_row(event_date=(NOW - timedelta(hours=1)).isoformat())], NOW)
    assert "closing soon" not in [a["type"] for a in gone]


def test_closing_soon_is_one_alert_per_event():
    soon = (NOW + timedelta(hours=3)).isoformat()
    rows = [feed_row(kalshi_ticker=f"K{i}", event_date=soon) for i in range(5)]
    closing = [a for a in al.find_alerts(rows, NOW) if a["type"] == "closing soon"]
    assert len(closing) == 1 and "5 matched outcome(s)" in closing[0]["outcome"]


def test_price_gap_needs_size():
    r = feed_row(kalshi_ask_size="3")
    assert not [a for a in al.find_alerts([r], NOW, gap_cents=0.5) if a["type"] == "price gap" and "YES" in a["message"]]


def test_baseline_then_only_new():
    state = {"baseline_done": False, "sent": {}}
    first = al.find_alerts([feed_row()], NOW)
    assert al.new_alerts(first, state, NOW) == []                       # first run: baseline only
    again = al.find_alerts([feed_row(), feed_row(kalshi_ticker="K9", rules_verdict="RISKY")], NOW)
    fresh = al.new_alerts(again, state, NOW)
    kinds = [a["type"] for a in fresh]
    assert kinds[0] == "rules differ" and kinds[-1] == "new market"     # most important first
    assert all("K9" in a["id"] for a in fresh)                          # only the new pair's alerts
    assert al.new_alerts(again, state, NOW) == []                       # never sent twice


def test_price_gap_can_repeat_next_day():
    state = {"baseline_done": True, "sent": {}}
    r = feed_row()
    al.new_alerts(al.find_alerts([r], NOW, gap_cents=0.5), state, NOW)
    tomorrow = NOW + timedelta(days=1)
    fresh = al.new_alerts(al.find_alerts([r], tomorrow, gap_cents=0.5), state, tomorrow)
    assert fresh and all(a["type"] == "price gap" for a in fresh)


def test_discord_chunks_and_send():
    many = [al.alert("new market", str(i), {"event": "E" * 300}, "m") for i in range(20)]
    msgs = al.chunks(many)
    assert len(msgs) > 1 and all(len(m) <= al.DISCORD_LIMIT for m in msgs)
    calls = []

    class R:
        status_code = 204

    def fake_post(url, json, timeout):
        calls.append(json)
        return R()
    assert al.send_discord("https://discord.example/hook", many, post=fake_post) == len(msgs)
    assert calls[0]["allowed_mentions"] == {"parse": []}                # never pings @everyone


def test_state_round_trip(tmp_path):
    path = str(tmp_path / "s.json")
    assert al.load_state(path) == {"baseline_done": False, "sent": {}}
    al.save_state({"baseline_done": True, "sent": {"a": "t"}}, path)
    assert al.load_state(path)["sent"] == {"a": "t"}


# ---------- website pages ----------

def test_site_pages_escape_market_names():
    import build_site as bs
    evil = row(event='<script>alert(1)</script> </script>', k="KXHIGHNY-26DEC10-A")
    rows = [evil, row(k="KXBTC-26DEC10-B", p="p2")]
    prices = bs.prices_page(rows, NOW)
    assert "<script>alert(1)" not in prices                  # embedded JSON can't close the script tag
    assert prices.count("</script>") == 1
    feed = fd.build_feed(rows, {}, {}, NOW)
    data = bs.data_page(feed, NOW)
    assert "<script>alert" not in data and "&lt;script&gt;" in data
    assert bs.SIGNUP_URL in prices and bs.SIGNUP_URL in data


def test_price_items_shape():
    import build_site as bs
    items = bs.price_items([row(), row(status="closed on Kalshi")])
    assert len(items) == 1 and items[0]["YES"]["b"] == "Kalshi" and items[0]["YES"]["rk"] == 0
