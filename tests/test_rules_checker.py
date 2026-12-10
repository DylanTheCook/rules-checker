"""Tests for the parts of the rules checker that don't need the internet or an API key.
Run with:  python -m pytest tests
"""
import csv
import io
import itertools
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import rules_checker as rc  # noqa: E402

A, B = "Kalshi", "Polymarket US"


# ---------- parsing links ----------

def test_last_path_segment():
    assert rc.last_path_segment("https://kalshi.com/markets/kxfed/fed/kxfed-27jan") == "kxfed-27jan"
    assert rc.last_path_segment("polymarket.us/event/some-slug?tid=1") == "some-slug"
    assert rc.last_path_segment("KXFOO-26") == "KXFOO-26"


def test_is_polymarket_us():
    assert rc.is_polymarket_us("https://polymarket.us/event/x")
    assert not rc.is_polymarket_us("https://polymarket.com/event/x")
    assert not rc.is_polymarket_us("just-a-slug")


# ---------- quote checking ----------

def test_quote_verification_ignores_spacing_and_case():
    rules = "This market resolves  to YES if\nthe AP calls the race."
    assert rc.quote_is_verified("resolves to yes if the AP calls", rules)
    assert not rc.quote_is_verified("CNN calls the race", rules)
    assert not rc.quote_is_verified("", rules)


# ---------- picking a market without asking (batch mode) ----------

BTC = [(f"BTC price on Jan 1, 2027? ({lo:,} to {lo + 4999.99:,.2f})", lo)
       for lo in range(40_000, 150_000, 5_000)]


def test_choose_exact_and_unique():
    assert rc.pick(BTC, "Kalshi", "45,000 to 49,999.99") == 45_000
    assert rc.pick([("No Change", 1), ("25 bps Decrease", 2)], "Poly", "no change") == 1


def test_choose_does_not_confuse_45k_with_145k():
    assert rc.pick(BTC, "Kalshi", "45,000") == 45_000


def test_choose_ambiguous_raises():
    with pytest.raises(ValueError):
        rc.pick([("Vikings win", 1), ("Vikings win 1st half", 2)], "Poly", "vikings")
    with pytest.raises(ValueError):
        rc.pick(BTC, "Kalshi", "nothing like this")


def test_interactive_filter(monkeypatch):
    opts = [(f"Player {i} 1+ touchdowns", i) for i in range(700)] + [("MIN Vikings vs NE Patriots", "ML")]
    answers = iter(["zzz", "vs", "1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert rc.pick(opts, "Polymarket") == "ML"


def test_interactive_filter_matching_everything_shows_list(monkeypatch):
    opts = [(f"${90 + i},000 to ${90 + i},999", i) for i in range(28)]
    answers = iter(["0", "3"])          # '0' matches all 28 -> list is shown, pick #3
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert rc.pick(opts, "Kalshi") == 2


# ---------- hedge logic ----------

def settles(side, result):
    """Does a position on `side` win when the market resolves `result`?"""
    return side == result


@pytest.mark.parametrize("a_res,b_res", [("YES", "NO"), ("NO", "YES")])
def test_losing_hedge_really_loses_both_legs(a_res, b_res):
    hedges = {1: ("YES", "NO"), 2: ("NO", "YES")}   # (side on A, side on B)
    (loser,) = rc.losing_hedges(a_res, b_res)
    side_a, side_b = hedges[loser]
    assert not settles(side_a, a_res) and not settles(side_b, b_res)
    winner = 3 - loser
    side_a, side_b = hedges[winner]
    assert settles(side_a, a_res) and settles(side_b, b_res)


def test_unclear_cases():
    assert rc.losing_hedges("YES", "UNCLEAR") == {2}   # if B ends NO, hedge 2 loses both
    assert rc.losing_hedges("NO", "UNCLEAR") == {1}
    assert rc.losing_hedges("UNCLEAR", "YES") == {1}
    assert rc.losing_hedges("UNCLEAR", "NO") == {2}
    assert rc.losing_hedges("UNCLEAR", "UNCLEAR") == {1, 2}
    assert rc.losing_hedges("YES", "YES") == set()


@pytest.mark.parametrize("a_res,b_res", list(itertools.product(["YES", "NO", "UNCLEAR"], repeat=2)))
def test_text_matches_logic(a_res, b_res):
    """The sentence in the report must name the same losing hedge as losing_hedges()."""
    text = rc.hedge_impact(a_res, b_res, A, B)
    losers = rc.losing_hedges(a_res, b_res)
    h1, h2 = f"YES on {A} + NO on {B} LOSES", f"NO on {A} + YES on {B} LOSES"
    if losers == {1}:
        assert h1 in text and h2 not in text
    elif losers == {2}:
        assert h2 in text and h1 not in text
    elif losers == {1, 2}:
        assert "either hedge" in text
    else:
        assert "neither hedge" in text


# ---------- pricing ----------

def test_hedge_costs_and_edge():
    pa = {"yes_bid": 0.22, "yes_ask": 0.24}
    pb = {"yes_bid": 0.27, "yes_ask": 0.29}
    costs = rc.hedge_costs(pa, pb)
    assert costs[1] == pytest.approx(0.24 + 0.73)     # YES A at 24c + NO B at 73c
    assert costs[2] == pytest.approx(0.78 + 0.29)     # NO A at 78c + YES B at 29c
    assert rc.best_gross_edge_cents(costs) == pytest.approx(3.0)


def test_hedge_costs_missing_quotes():
    costs = rc.hedge_costs({"yes_bid": None, "yes_ask": 0.5}, {"yes_bid": 0.4, "yes_ask": None})
    assert costs[2] is None and costs[1] == pytest.approx(1.1)
    assert rc.best_gross_edge_cents({1: None, 2: None}) is None


def test_kalshi_price_formats():
    assert rc.kalshi_price({"yes_bid": 23}, "yes_bid") == 0.23
    assert rc.kalshi_price({"yes_ask_dollars": "0.2390"}, "yes_ask") == 0.239
    assert rc.kalshi_price({"yes_bid": 0}, "yes_bid") is None      # no bid
    assert rc.kalshi_price({"yes_ask": 100}, "yes_ask") is None    # no offer


def test_polymarket_us_amount():
    assert rc.amount({"value": "0.55", "currency": "USD"}) == 0.55
    assert rc.amount(None) is None


# ---------- linked documents ----------

def test_find_doc_links():
    text = ("Full rules: https://example.com/rules/Fed-Contract.pdf. "
            "Source: https://www.federalreserve.gov/ (not a pdf) "
            "and https://cdn.x.com/terms.PDF?v=2")
    assert rc.find_doc_links(text) == ["https://example.com/rules/Fed-Contract.pdf",
                                       "https://cdn.x.com/terms.PDF?v=2"]


def test_add_docs_skipped_when_off():
    rules, docs = rc.add_docs("see https://x.com/a.pdf", use_docs=False)
    assert docs == [] and "LINKED DOCUMENT" not in rules


def test_add_docs_appends_text(monkeypatch):
    monkeypatch.setattr(rc, "fetch_pdf_text", lambda url: "If the meeting is cancelled, resolves No.")
    rules, docs = rc.add_docs("Rules here. https://x.com/a.pdf")
    assert "LINKED DOCUMENT (https://x.com/a.pdf)" in rules
    assert docs == [{"url": "https://x.com/a.pdf", "chars": 41}]
    assert rc.quote_is_verified("If the meeting is cancelled", rules)


# ---------- log file ----------

def test_old_log_is_upgraded_without_losing_data(tmp_path, monkeypatch):
    log = tmp_path / "log.csv"
    log.write_text("timestamp_utc,kalshi_id,polymarket_id,tool_verdict,high,medium,low,"
                   "unverified_quotes,my_verdict,notes\n"
                   "2026-12-10T02:00:52+00:00,KX1,p1,RISKY,1,0,0,0,RISKY,my note\n",
                   encoding="utf-8")
    monkeypatch.setattr(rc, "LOG_FILE", str(log))
    rc.ensure_log_header()
    rows = list(csv.DictReader(io.StringIO(log.read_text(encoding="utf-8"))))
    assert list(rows[0].keys()) == rc.LOG_COLUMNS
    assert rows[0]["my_verdict"] == "RISKY" and rows[0]["notes"] == "my note"
    assert rows[0]["kalshi_yes_bid"] == ""


# ---------- fees ----------

def test_leg_fee_formula():
    assert rc.leg_fee(0.5, 0.07) == pytest.approx(0.0175)   # 1.75c at 50c
    assert rc.leg_fee(0.24, 0.0) == 0.0
    assert rc.leg_fee(None, 0.07) == 0.0


def test_net_edge_with_fees():
    pa = {"yes_bid": 0.22, "yes_ask": 0.24, "fee_rate": 0.07}
    pb = {"yes_bid": 0.27, "yes_ask": 0.29, "fee_rate": 0.0}
    costs, fees = rc.hedge_costs(pa, pb), rc.hedge_fees(pa, pb)
    # hedge 1: YES on A at 24c pays 0.07*0.24*0.76 = 1.2768c; NO on B is fee-free
    assert fees[1] == pytest.approx(0.07 * 0.24 * 0.76)
    nets = rc.net_edges_cents(costs, fees)
    assert nets[1] == pytest.approx(3.0 - 1.2768, abs=0.01)
    assert rc.best_net_edge_cents(costs, fees) == pytest.approx(nets[1])


def test_tiny_edge_is_flagged_not_called_free_money(capsys):
    # Real numbers from the Dec 9 Bitcoin run: hedge 2 showed a 0.1c gross edge.
    a = {"platform": A, "prices": {"yes_bid": 0.231, "yes_ask": 0.24, "fee_rate": 0.07}}
    b = {"platform": B, "prices": {"yes_bid": 0.22, "yes_ask": 0.23, "fee_rate": 0.0}}
    rc.print_prices(a, b, [])
    out = capsys.readouterr().out
    assert "too small to matter" in out
    assert "No rule difference found that breaks this hedge" not in out


def test_old_log_gets_net_edge_column(tmp_path, monkeypatch):
    log = tmp_path / "log.csv"
    old_cols = [c for c in rc.LOG_COLUMNS if c != "best_net_edge_cents"]
    log.write_text(",".join(old_cols) + "\n" + ",".join(["x"] * len(old_cols)) + "\n", encoding="utf-8")
    monkeypatch.setattr(rc, "LOG_FILE", str(log))
    rc.ensure_log_header()
    rows = list(csv.DictReader(io.StringIO(log.read_text(encoding="utf-8"))))
    assert rows[0]["best_net_edge_cents"] == "" and rows[0]["my_verdict"] == "x"


# ---------- presentation ----------

import presentation as pr  # noqa: E402


def sample_view():
    a = {"platform": A, "id": "KX1", "title": "BTC <b>45k</b>", "rules": "the average of these prices",
         "prices": {"yes_bid": 0.231, "yes_ask": 0.24, "fee_rate": 0.07}, "docs": []}
    b = {"platform": B, "id": "p1", "title": "45k", "rules": "trimmed mean",
         "prices": {"yes_bid": 0.22, "yes_ask": 0.23, "fee_rate": 0.0},
         "docs": [{"url": "javascript:alert(1)", "chars": 5}]}
    result = {"summary_a": "avg", "summary_b": "trim", "verdict": "EQUIVALENT_EXCEPT_EDGE_CASES",
              "verdict_reason": "edge only", "differences": [
                  {"topic": "Averaging <script>", "severity": "MEDIUM",
                   "a_quote": "the average of these prices", "b_quote": "made up",
                   "scenario": "spike", "a_resolves": "NO", "b_resolves": "YES"}]}
    return rc.build_view(a, b, result)


def test_build_view_counts_and_quotes():
    v = sample_view()
    assert v["counts"]["MEDIUM"] == 1 and v["unverified"] == 1
    d = v["diffs"][0]
    assert d["a_quote_status"] == "verified" and d["b_quote_status"] == "not_found"
    assert [h["status"] for h in v["pricing"]["hedges"]] == ["no_gap", "too_small"]


def test_html_escapes_market_text_and_bad_links():
    out = pr.render_html(sample_view())
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "<b>45k</b>" not in out
    assert 'href="javascript' not in out
    assert "Equivalent except edge cases" in out and "NOT found" in out


def test_rich_view_runs(monkeypatch):
    if not pr.HAVE_RICH:
        pytest.skip("rich not installed")
    from rich.console import Console
    con = Console(record=True, width=100)
    pr.render_rich(sample_view(), con)
    text = " ".join(con.export_text().split())   # ignore line wrapping
    assert "Averaging <script>" in text and "NOT found in rules" in text


def test_write_html(tmp_path):
    from datetime import datetime, timezone
    path = pr.write_html(sample_view(), tmp_path, datetime(2026, 12, 10, tzinfo=timezone.utc), "KX1")
    assert path.exists() and path.name == "20261210-000000_KX1.html"


# ---------- searching long market lists (from a real Vikings vs Patriots run) ----------

GAME = ([("Minnesota Vikings wins 1st half", "1h"), ("MIN 1H / MIN Game", "combo"),
         ("MIN Vikings vs NE Patriots", "ML"), ("Tie", "tie")]
        + [(f"Minnesota Vikings wins by over {x}.5 points", f"s{x}") for x in range(1, 40)]
        + [(f"Player {i} 1+ touchdowns", f"p{i}") for i in range(700)])


def test_words_match_any_order():
    assert rc.words_match("MIN Vikings vs. NE Patriots", "vikings vs patriots")
    assert rc.words_match("MIN Vikings vs NE Patriots", "patriots vikings")
    assert not rc.words_match("Minnesota Vikings wins 1st half", "vikings vs")


def test_filter_puts_shortest_first():
    hits = rc.filter_options(GAME, "vikings")
    assert hits[0][1] == "ML" and len(hits) == 41


def test_search_phrase_that_used_to_fail(monkeypatch):
    answers = iter(["vikings vs patriots", "1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert rc.pick(GAME, "Polymarket") == "ML"


def test_new_search_starts_from_full_list(monkeypatch):
    # 'win' leaves 40 markets; a second search must still find markets outside those 40
    answers = iter(["win", "vs", "1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert rc.pick(GAME, "Polymarket") == "ML"


def test_batch_pick_by_words():
    assert rc.pick(GAME, "Polymarket", "vikings vs patriots") == "ML"
