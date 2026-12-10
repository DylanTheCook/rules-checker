"""Tests for the daily digest. Offline."""
import csv
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import digest as dg  # noqa: E402

NOW = datetime(2026, 12, 11, 15, tzinfo=timezone.utc)


def write(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def setup(tmp_path, mismatch=True):
    write(str(tmp_path / "history" / "prices.csv"), [
        {"timestamp_utc": "2026-12-11T14:00:00+00:00", "kalshi_ticker": "KXHIGHTATL-26DEC10-B56.5", "poly_slug": "p1",
         "best_net_cents": "19.9", "best_hedge_size": "0.5"},
        {"timestamp_utc": "2026-12-11T14:00:00+00:00", "kalshi_ticker": "KXRAIN-26DEC10-NYC", "poly_slug": "p2",
         "best_net_cents": "-0.1", "best_hedge_size": "50"},
        {"timestamp_utc": "2026-12-01T14:00:00+00:00", "kalshi_ticker": "KXOLD", "poly_slug": "p3",
         "best_net_cents": "5", "best_hedge_size": "500"}])                      # too old: ignored
    write(str(tmp_path / "matches.csv"), [{"kalshi_ticker": "a"}, {"kalshi_ticker": "b"}])
    write(str(tmp_path / "settlements.csv"), [
        {"kalshi_ticker": "KXHIGHTATL-26DEC10-B56.5", "poly_slug": "p1", "event": "Highest temperature in Atlanta on December 10?",
         "kalshi_result": "0", "poly_result": "1", "same": "NO" if mismatch else "yes", "recorded_utc": "2026-12-11T12:00:00+00:00"},
        {"kalshi_ticker": "KXRAIN-26DEC10-NYC", "poly_slug": "p2", "event": "Rain in NYC", "kalshi_result": "0",
         "poly_result": "0", "same": "yes", "recorded_utc": "2026-12-11T12:00:00+00:00"}])
    os.makedirs(tmp_path / "runs")
    run = {"timestamp_utc": "2026-12-10T16:42:30+00:00",
           "market_a": {"platform": "Kalshi", "id": "KXHIGHTATL-26DEC10-B56.5",
                        "title": 'Will the maximum temperature be 56-57° on Dec 10, 2026? (outcome label: "56° to 57°")'},
           "market_b": {"platform": "Polymarket US", "id": "p1", "title": "56 to 57"},
           "result": {"verdict": "EQUIVALENT_EXCEPT_EDGE_CASES", "differences": [
               {"severity": "LOW", "topic": "Wording", "scenario": "x"},
               {"severity": "MEDIUM", "topic": "Settlement data source",
                "a": "Settles on the maximum temperature reported by The Weather Company.",
                "b": "Settles on the NWS Daily Climatological Report for the airport.",
                "scenario": "The Weather Company shows 58° and the NWS report shows 57°F, so Kalshi says NO and Polymarket US says YES."}]}}
    (tmp_path / "runs" / "r1.json").write_text(json.dumps(run), encoding="utf-8")


def test_x_post_leads_with_a_settlement_mismatch(tmp_path):
    setup(tmp_path)
    f = dg.gather(str(tmp_path), NOW)
    assert f["gaps"]["snapshots"] == 2 and f["gaps"]["sized"] == 0       # the 19.9c gap had half a contract
    assert len(f["mismatched"]) == 1 and f["n_settled"] == 2
    xp = dg.x_post(f)
    assert len(xp) <= 280 and "Atlanta" in xp and "NO on Kalshi" in xp and "YES on Polymarket US" in xp


def test_x_post_falls_back_to_a_rule_difference(tmp_path):
    setup(tmp_path, mismatch=False)
    f = dg.gather(str(tmp_path), NOW)
    xp = dg.x_post(f)
    assert len(xp) <= 280 and "settlement data source" in xp
    assert "The Weather Company" in xp and "NWS Daily Climatological Report" in xp
    assert "58°" not in xp                                     # hypothetical numbers never posted as fact
    assert xp.endswith("Read the fine print before you hedge.")
    assert [d["topic"] for d in f["diffs"]] == ["Settlement data source"]   # LOW differences left out


def test_written_digest_has_both_posts(tmp_path):
    setup(tmp_path)
    path, xp = dg.write_digest(dg.gather(str(tmp_path), NOW), out_dir=str(tmp_path / "digest"))
    text = open(path, encoding="utf-8").read()
    assert path.endswith("2026-12-11.md") and "## X post" in text and "## Longer post" in text
    assert "Settled differently" in text and "agree within fees" in text and "Not financial advice" in text


def test_empty_folder_gives_a_helpful_message(tmp_path):
    f = dg.gather(str(tmp_path), NOW)
    assert "No findings yet" in dg.x_post(f)


def test_platform_names_replace_market_a_and_b():
    s = dg.name_sides("Market A resolves NO and Market B resolves YES. B's text is silent; A needs a vote.",
                      "Kalshi", "Polymarket US")
    assert s == "Kalshi resolves NO and Polymarket US resolves YES. Polymarket US's text is silent; Kalshi needs a vote."


def test_clip_sentences_keeps_whole_sentences():
    assert dg.clip_sentences("One two. Three four five. Six.", 20) == "One two."


def test_long_market_names_are_left_out_not_cut(tmp_path):
    setup(tmp_path, mismatch=False)
    f = dg.gather(str(tmp_path), NOW)
    f["diffs"][0]["market"] = "Will the minimum temperature be 29-30° on Dec 10, 2026 at Chicago Midway Airport"
    xp = dg.x_post(f)
    assert len(xp) <= 280 and "…" not in xp and "Chicago Midway" not in xp and "Polymarket US:" in xp


def test_long_post_labels_scenarios_as_hypothetical(tmp_path):
    setup(tmp_path, mismatch=False)
    text = dg.long_post(dg.gather(str(tmp_path), NOW))
    assert "Hypothetical example: The Weather Company shows 58°" in text


def test_real_long_descriptions_fit_as_first_clauses(tmp_path):
    setup(tmp_path, mismatch=False)
    f = dg.gather(str(tmp_path), NOW)
    d = f["diffs"][0]
    d["market"] = "Will the minimum temperature be 29-30° on Dec 10, 2026"
    d["a"] = ("Resolves on the minimum temperature as reported by The Weather Company, which the rules say is the "
              "official and final value, regardless of other sources. The linked general document names the National "
              "Weather Service as Source Agency, but the market's specific rules govern and may differ.")
    d["b"] = "Resolves on the NWS Climatological Report (Daily)."
    xp = dg.x_post(f)
    assert len(xp) <= 280 and "…" not in xp
    assert "Kalshi: Resolves on the minimum temperature as reported by The Weather Company." in xp
    assert "Polymarket US: Resolves on the NWS Climatological Report (Daily)." in xp


def test_first_clause():
    assert dg.first_clause("Short one. Second.", 50) == "Short one."
    assert dg.first_clause("Resolves on X as reported by Y, which is final, regardless.", 35) == "Resolves on X as reported by Y."
    assert dg.first_clause("Averylongwordwithoutanybreaksatallthatgoesonandon", 10) == ""
