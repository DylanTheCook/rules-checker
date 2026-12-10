# Rules Checker

Two prediction markets can look identical and still pay out differently. This tool takes a
Kalshi market and the matching Polymarket market, reads the resolution rules on both sides
(including linked rule PDFs), and reports:

- every difference that could make them resolve differently, rated HIGH / MEDIUM / LOW
- a concrete scenario for each, and how each market would resolve in it
- which cross-platform hedge (YES on one, NO on the other) would **lose both legs**
- current prices, the cost of each hedge, and which rule risks could break it

Example finding: Kalshi's and Polymarket US's "Bitcoin $45,000 to $49,999.99 at year end"
markets use the same price index, range and timestamp, but Kalshi takes a **simple average**
of the final 60 seconds while Polymarket US takes a **20% trimmed mean**. Near a range edge,
one can resolve YES while the other resolves NO.

## How it works

1. Pulls the market, its rules, settlement sources and linked rule PDFs from each platform's
   public API (Kalshi, polymarket.com, polymarket.us).
2. Sends both rule sets to Claude, which must quote the exact rule text behind every
   difference. The script then checks that each quote really appears in the fetched rules.
3. The AI only says how each market resolves in a scenario (YES / NO / UNCLEAR). Which hedge
   breaks, and the pricing, are computed in plain Python so the logic is always consistent.
4. Every run is shown in the terminal and as an HTML report in `reports/`, logged to `comparison_log_v2.csv` and saved in full to `runs/`, so results
   can be re-checked later even if a platform edits its rules.

## Setup (Windows PowerShell)

```
pip install -r requirements.txt
$env:ANTHROPIC_API_KEY="your-key"     # lasts until you close the terminal
```

Use `setx ANTHROPIC_API_KEY "your-key"` once (then reopen the terminal) to keep it.
Never put the key in the code or commit it.

## Usage

```
python rules_checker.py                                   # asks for both links
python rules_checker.py <kalshi link> <polymarket link>
python rules_checker.py <kalshi link> <polymarket link> --kalshi-pick "Fed maintains rate" --poly-pick "No Change"
python rules_checker.py --batch pairs.csv                 # run many pairs at once
python rules_checker.py --no-docs ...                     # skip downloading rule PDFs
python rules_checker.py --plain ...                       # plain text instead of colors
python rules_checker.py --no-open ...                     # don't open the HTML report
```

Each run prints a colored summary in the terminal and saves an HTML report in `reports/`
that opens in your browser (batch runs save reports without opening them). The report
shows each difference with both rule quotes side by side, how each market would resolve,
and the price and hedge table. It works offline and is easy to screenshot or share.

When a link holds many markets (a game can have 700+), type a word to filter the list,
press Enter to see all, or type `0` at the number prompt to start over.

**Batch file** (`pairs_example.csv`): columns `kalshi, polymarket, kalshi_pick, poly_pick`.
A pick is text that matches exactly one market's name, e.g. `45,000 to 49,999.99`.
Markets disappear once they settle, so update the pairs as events pass.

## Reading the price section

Prices are for the YES side, per $1 payout. NO is assumed to cost (1 − YES bid).

- **Hedge 1** = YES on Kalshi + NO on Polymarket. **Hedge 2** = NO on Kalshi + YES on Polymarket.
- "Gross edge" = $1 minus the cost of the hedge. "Net" subtracts estimated fees: Kalshi's
  standard fee of about 7% x P x (1 - P) per contract (zero if the series is fee-free).
  Polymarket US fees aren't built in; set `POLY_FEE_RATE` if you know the rate. Edges under
  2¢ after fees are labeled too small to matter. Slippage and the time value of money until
  payout are not included.
- "Can lose both legs if" lists the rule differences under which that hedge loses on both
  platforms. A price gap that exists because of a rule difference is not free money.

## Tracking accuracy

After each run, read the real rules yourself and fill in `my_verdict` (and `notes`) in the
log. Comparing `tool_verdict` with `my_verdict` over 20 to 30 pairs gives the tool's accuracy.
Note that AI output can vary between runs, so judge each pair from one run.

## Tests

```
python -m pytest tests
```

The tests cover link parsing, quote checking, market picking, the hedge logic (including a
check that the hedge named as losing really loses both legs), pricing, PDF link handling and
upgrading older log files. They don't need the internet or an API key.

## Limitations

- It can only read rules the APIs return plus PDFs they link to. Rules kept elsewhere on a
  website are not seen; the tool says "not stated in the provided text" rather than
  assuming no rule exists.
- Prices are a snapshot of the best bid and offer, not depth.
- Reading aid only, not financial or betting advice. Always read the rules on each platform.
