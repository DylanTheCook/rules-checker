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

## Scanner: find matching markets automatically

`scanner.py` finds markets listed on both Kalshi and Polymarket US, so you don't paste links.

```
python scanner.py                 # find new matches, then price everything
python scanner.py --prices-only   # re-price known matches only (no AI calls; run it often)
python scanner.py --check 3       # also run the full rules check on the top 3 pairs
python scanner.py --max-ai 20     # cap how many new event pairs Claude checks this run
python scanner.py --days 30       # only match events settling within 30 days (default 60, 0 = any)
```

It reads every page on both platforms and checks events settling soonest first. Pairs with
a bid/ask spread over 10¢ or a missing quote are marked thin, since their edge means little;
pairs with no orders at all, or closed on Kalshi, are listed in `matches.csv` with that status.

1. Lists every open event on both platforms (parlays skipped).
2. Finds likely pairs from text and date similarity. Team names, abbreviations and common
   synonyms (BTC / Bitcoin, FOMC / Fed, month names) are understood.
3. A quick Claude model confirms each likely pair and matches outcomes whose YES means the
   same thing. Confirmed matches are cached in `matches.json`, so each event pair is only
   checked once.
4. Prices every pair and ranks them by edge after estimated fees.

Outputs: `matches.csv` (latest prices and edges), `pairs_found.csv` (ready for
`python rules_checker.py --batch pairs_found.csv`) and `history/prices.csv` (one row per pair
per run). Running `--prices-only` on a schedule builds a price history to study and test
strategies on. A positive edge is usually a rule difference, a stale quote or smaller than
the real fees, so run the rules check before believing one.

## Testing whether it makes money: paper trading

The scanner records more than prices on each run:

- **Order sizes:** how many contracts are available at the best price on each side, read
  from both platforms' order books, so a gap on 3 contracts isn't mistaken for a strategy.
- **Same-bet verdicts:** each pair is tagged with its latest rules-check verdict from
  `comparison_log_v2.csv`. Your own `my_verdict` overrides the tool's.
- **Settlements:** once an event's date passes, how each side settled goes into
  `settlements.csv`. Pairs that settled differently are printed, since that is a rule
  difference actually costing money.

`paper_trader.py` replays that history:

```
python paper_trader.py
python paper_trader.py --min-net 1 --min-size 10 --verdicts strict
```

The first time a pair passed the rules check (`--verdicts`: strict = same bet only, loose =
also "except edge cases"), showed at least `--min-net` cents of edge after estimated fees, and
had at least `--min-size` contracts on both legs, it "buys" the hedge at the quoted prices, up
to `--max-contracts`, and holds it to settlement. The report gives profit after fees, profit
per trade, win rate, how often both legs lost, and the annualized return on the money tied
up. Every trade is in `paper_trades.csv`. Aim for 30 to 50 settled trades before trusting it;
real fills can be worse than quoted prices.

To record automatically every 15 minutes on Windows (runs while the computer is awake; no
API key or AI calls needed):

```
schtasks /Create /SC MINUTE /MO 15 /TN "RulesCheckerPrices" /TR "cmd /c cd /d <this folder> && <python> scanner.py --prices-only >> scanner_log.txt 2>&1" /F
```

## Weather model data

`weather_logger.py` collects the data for a weather-market forecasting model, for six cities'
settlement airports (NYC Central Park, Chicago Midway, Miami, Austin, Philadelphia, Atlanta):

- forecast highs for today and the next two days: the National Weather Service's forecast and
  several weather models (Open-Meteo)
- ensemble forecasts: 30 to 50 runs of a model, showing how uncertain the forecast is
- the highest temperature observed so far today (the day's high can't end lower)
- actual highs from the NWS Daily Climate Report, once published

```
python weather_logger.py
```

Everything goes into CSV files in `weather/`. Run it every 3 hours to build a history of
forecasts versus actual highs. Check each station against the market rules: Kalshi settles on
The Weather Company's figure, Polymarket US on the NWS report. The climate day runs midnight
to midnight local standard time.

`weather_model.py` turns a forecast into the chance a market's range is hit, the number to
compare with the market's price. It treats whole-degree reporting correctly (56° to 57° means
55.5 to 57.5), can use ensemble members, and accounts for the high already observed. `brier()`
scores probability forecasts; a model only has an edge if it scores better than the market's
own prices on the same questions.

## Backtesting the weather model on past markets

`weather_backtest.py` tests the model on settled Kalshi daily-high markets, so there's no need
to wait weeks for new data:

```
python weather_backtest.py                  # last 45 days, six cities
python weather_backtest.py --days 90 --edge 5 --contracts 10
```

For each past day it uses Kalshi's hourly price history, the forecasts weather models had made
at the time (Open-Meteo's archive of previous runs) and which range won. Two decision times:
the day before at 4 PM ("day-ahead") and the morning of at 10 AM ("same-day"). To avoid
peeking at the future, each uses only forecasts issued before that moment, and each city's
forecast error is measured only from earlier days (walk-forward). It reports the model's
Brier score against the market's, a calibration table, and paper trades after Kalshi fees.
Downloads are cached in `weather/backtest_cache/`, so reruns are quick. Historical prices are
hourly best bid/ask only; how much could have traded isn't known.

`weather_logger.py` also records Kalshi's live prices for every daily-high range in each city
(`weather/markets.csv`), so the model can be scored against the market going forward.

## Best price, data feed, alerts and website

These use the prices the scanner saved last time, so they need no API key. Run
`python scanner.py --prices-only` first for fresh prices.

```powershell
python best_price.py                 # biggest real price differences for buying YES
python best_price.py bitcoin --side no
python feed.py --sample              # feed/latest.csv, feed/latest.json, feed/sample.csv
python alerts.py                     # new markets, closing soon, price gaps, rule flags, settled apart
python alerts.py --show-all          # everything that applies now, without saving
python build_site.py                 # site/prices.html and site/data.html
```

- **Best price** compares the all-in cost (price plus estimated taker fee) of buying YES or NO
  on each platform. A side whose spread is over 10 cents is treated as having no real market,
  so placeholder 99-cent orders never show up as "savings". Small sizes (under 10 contracts)
  are flagged and ranked lower.
- **Fees**: Kalshi about 0.07 x P x (1 - P), Polymarket US about 0.06 x P x (1 - P), both
  estimates. Override with `KALSHI_FEE_RATE` / `POLY_FEE_RATE`.
- **Alerts**: the first run only records a baseline. To post to Discord, create a channel
  webhook and set `$env:DISCORD_WEBHOOK_URL="..."` (keep it out of code and GitHub, like your
  API key).
- **Website**: upload `site/index.html`, `site/prices.html` and `site/data.html` to the
  GitHub Pages repo. The pages are a snapshot from the last scan.

## Price-gap report

```
python price_history_report.py
```

Summarizes the scanner's recorded history by kind of market: how often a hedge showed a
positive edge after fees, how often with real size on both legs, the biggest edges, how long
gaps lasted and typical spreads on each platform. Useful for writing up the results.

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

The tests cover the weather backtest (including a check that it only learns from earlier days and never uses prices after a decision), the gap report, the weather probabilities (whole degrees, buckets adding to 100%, the observed-high floor), the climate report parser, a simulated weather logging run, order books, verdict tagging, settlement recording, the paper trader's profit math (including both legs losing), the scanner's matching (team names, numbers, dates, made-up ids), a full simulated scan, and link parsing, quote checking, market picking, the hedge logic (including a
check that the hedge named as losing really loses both legs), pricing, PDF link handling and
upgrading older log files. They don't need the internet or an API key.

## Limitations

- It can only read rules the APIs return plus PDFs they link to. Rules kept elsewhere on a
  website are not seen; the tool says "not stated in the provided text" rather than
  assuming no rule exists.
- Prices are a snapshot of the best bid and offer, not depth.
- Reading aid only, not financial or betting advice. Always read the rules on each platform.
