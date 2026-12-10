"""Builds the website's data pages from your latest scan:

    site/prices.html   Best price: which platform is cheaper for YES or NO, searchable
    site/data.html     Data feed: what the matched-market feed contains, with a free sample

    python build_site.py

Then upload both files (and index.html if it changed) to your GitHub repo. The pages show
a snapshot: they're as fresh as the last scan you ran before building them.
"""
import html
import json
import os
from collections import Counter

import best_price as bp
import feed as fd
import price_history_report as ph
import scanner as sc

SITE_DIR = os.path.join(sc.HERE, "site")
SIGNUP_URL = "https://docs.google.com/forms/d/e/1FAIpQLSdkem5dALY2sJn4FqrKgf5GaR_7Bx8M0o1pMX1_Jzmz-Gk-7A/viewform"

CSS = """
:root{color-scheme:light dark;
  --bg:light-dark(#e7e4df,#171513);--sheet:light-dark(#ffffff,#211e1b);--ink:light-dark(#141414,#ece8e2);
  --muted:light-dark(#5f5a54,#a79f96);--rule:light-dark(#d4cfc8,#3a3530);--brick:light-dark(#c8371e,#ff6a4d);
  --field:light-dark(#f6f4f1,#2a2622);--ok:light-dark(#2d5b3a,#8fc79d);--hi:light-dark(#fbece8,#3a211b)}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.55 "Schibsted Grotesk",system-ui,-apple-system,"Segoe UI",sans-serif;overflow-x:clip}
.band{padding:clamp(24px,4vw,52px) max(5vw,16px);max-width:1240px;margin:0 auto}
a{color:inherit}
:is(a,button,input):focus-visible{outline:3px solid var(--brick);outline-offset:3px}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:16px;flex-wrap:wrap}
.mark{font-weight:800;font-size:20px;letter-spacing:-.01em;text-decoration:none}
.mark span{color:var(--brick)}
nav{display:flex;gap:20px;flex-wrap:wrap;font-size:15px}
nav a{text-decoration:none;color:var(--muted)}
nav a[aria-current=page]{color:var(--ink);font-weight:700;text-decoration:underline;text-decoration-color:var(--brick);text-decoration-thickness:3px;text-underline-offset:6px}
h1{font-size:clamp(32px,4.6vw,50px);line-height:1.04;margin:clamp(24px,4vw,44px) 0 12px;font-weight:800;letter-spacing:-.02em;text-wrap:balance;max-width:22ch}
.lede{margin:0 0 8px;max-width:62ch;font-size:18px}
.meta{margin:0;color:var(--muted);font-size:14px;max-width:80ch}
.cta{display:inline-flex;align-items:center;min-height:48px;padding:0 22px;border-radius:3px;background:var(--brick);color:#fff;font-weight:700;font-size:17px;text-decoration:none}
.sheet{background:var(--sheet);border:1px solid var(--rule);border-radius:4px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:10px 12px;border-bottom:1px solid var(--rule);vertical-align:top;font-size:15px}
th{font-weight:500;color:var(--muted);font-size:13.5px;position:sticky;top:0;background:var(--sheet)}
td.num,th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.tablewrap{overflow-x:auto}
footer{color:var(--muted);font-size:14px}
footer p{margin:4px 0;max-width:80ch}
.end{display:flex;justify-content:space-between;align-items:center;gap:20px;flex-wrap:wrap;background:var(--ink);color:var(--bg);border-radius:4px;padding:24px 26px}
.end h2{margin:0;font-size:clamp(20px,2.6vw,28px);line-height:1.15}
@media(max-width:700px){th,td{padding:8px 8px;font-size:14px}}
"""

HEAD = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<meta name="description" content="{desc}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Schibsted+Grotesk:wght@400;500;700;800&display=swap" rel="stylesheet">
<style>{css}{extra}</style>
</head>
<body>
<main>
<div class="band" style="padding-bottom:0">
  <div class="top"><a class="mark" href="index.html">Rule<span>Watch</span></a>{nav}</div>
"""

FOOT = """<footer class="band">
  <p>Rule Watch is an independent project by a quantitative finance student. Not affiliated with Kalshi or Polymarket. Not financial advice.</p>
  <p>{note}</p>
</footer>
</main>
{script}
</body>
</html>
"""


def nav(current):
    links = [("index.html", "Rule differences"), ("prices.html", "Best price"), ("data.html", "Data feed"),
             (SIGNUP_URL, "Join the list")]
    out = []
    for href, label in links:
        cur = ' aria-current="page"' if href == current else ""
        rel = ' rel="noopener"' if href.startswith("https://") else ""
        out.append(f'<a href="{html.escape(href)}"{cur}{rel}>{label}</a>')
    return "<nav>" + "".join(out) + "</nav>"


def page(title, desc, current, body, note, extra_css="", script=""):
    e = html.escape
    return (HEAD.format(title=e(title), desc=e(desc), css=CSS, extra=extra_css, nav=nav(current))
            + "</div>\n" + body + FOOT.format(note=e(note), script=script))


def when_text(when):
    return f"{when:%B} {when.day}, {when:%Y} at {when:%H:%M} UTC"


# ---------- best price page ----------

def price_items(rows):
    """Compact data for the page: only what the table shows."""
    items = []
    for i in bp.best_prices(rows):
        entry = {"e": i["event"], "o": i["kalshi_outcome"] if i["kalshi_outcome"] == i["poly_outcome"]
                 else f"{i['kalshi_outcome']} / {i['poly_outcome']}",
                 "d": i["event_date"][:10], "ku": i["kalshi_url"], "pu": i["poly_url"],
                 "r": i["verdict"] in ("RISKY", "NOT_COMPARABLE")}
        for side in ("YES", "NO"):
            s = i[side]
            if not s:
                entry[side] = None
                continue
            legs = s["legs"]
            entry[side] = {
                "k": legs["Kalshi"]["all_in"] if "Kalshi" in legs else None,
                "p": legs["Polymarket US"]["all_in"] if "Polymarket US" in legs else None,
                "kw": legs.get("Kalshi", {}).get("wide", True), "pw": legs.get("Polymarket US", {}).get("wide", True),
                "b": s["best"], "s": s["saving_cents"], "c": s["comparable"],
                "n": legs[s["best"]]["size"], "rk": bp.rank(s)}
        items.append(entry)
    return items


PRICES_CSS = """
.controls{display:flex;gap:14px;flex-wrap:wrap;align-items:center;margin:22px 0 14px}
.seg{display:inline-flex;border:1px solid var(--ink);border-radius:3px;overflow:hidden}
.seg button{font:inherit;font-weight:700;border:0;background:transparent;color:var(--ink);padding:9px 20px;cursor:pointer;min-height:44px}
.seg button[aria-pressed=true]{background:var(--ink);color:var(--bg)}
.search{font:inherit;padding:10px 14px;min-height:44px;border:1px solid var(--rule);background:var(--sheet);color:var(--ink);border-radius:3px;flex:1 1 260px;max-width:420px}
.count{color:var(--muted);font-size:14px}
td.mkt b{display:block;font-weight:700}
td.mkt span{color:var(--muted);font-size:14px}
.flag{display:inline-block;margin-top:4px;font-size:12.5px;font-weight:700;color:var(--brick)}
td.win{font-weight:800}
td.win::after{content:" ✓";color:var(--ok)}
td.thin{color:var(--muted);text-decoration:line-through;text-decoration-color:var(--rule)}
.save{font-weight:800;color:var(--ok)}
tr.nc td{color:var(--muted)}
.links a{font-size:13.5px;color:var(--muted);margin-right:10px;white-space:nowrap}
.empty{padding:26px 14px;color:var(--muted)}
.key{display:flex;gap:22px;flex-wrap:wrap;margin:12px 0 0;font-size:14px;color:var(--muted)}
@media(max-width:700px){
  .pt thead{display:none}
  .pt tr{display:grid;grid-template-columns:1fr 1fr 1fr;gap:4px 12px;padding:12px 14px;border-bottom:1px solid var(--rule)}
  .pt td{border:0;padding:0;text-align:left}
  .pt td.mkt,.pt td.verdict{grid-column:1/-1}
  .pt td[data-label]::before{content:attr(data-label);display:block;font-size:12px;font-weight:500;color:var(--muted);text-decoration:none}
}
"""

PRICES_JS = """<script>
{
  const DATA = %s;
  let side = "YES";
  const tbody = document.getElementById("rows"), q = document.getElementById("q"), count = document.getElementById("count");
  const fmt = x => x == null ? "–" : (x * 100).toFixed(1) + "¢";
  const safe = u => /^https:\\/\\//.test(u || "") ? u : null;
  function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
  function render() {
    const words = q.value.toLowerCase().split(/\\s+/).filter(Boolean);
    const list = DATA.filter(i => i[side] && words.every(w => (i.e + " " + i.o).toLowerCase().includes(w)))
      .sort((a, b) => a[side].rk - b[side].rk || (b[side].s ?? -1) - (a[side].s ?? -1));
    tbody.replaceChildren();
    for (const i of list) {
      const s = i[side], tr = el("tr", s.c ? "" : "nc");
      const m = el("td", "mkt"); m.append(el("b", null, i.o), el("span", null, i.e));
      if (i.r) m.append(el("span", "flag", "Rules differ: read both before trading"));
      const links = el("div", "links");
      for (const [u, t] of [[i.ku, "Kalshi"], [i.pu, "Polymarket US"]]) {
        if (safe(u)) { const a = el("a", null, t + " ↗"); a.href = safe(u); a.target = "_blank"; a.rel = "noopener"; links.append(a); }
      }
      m.append(links);
      const k = el("td", "num", fmt(s.k)), p = el("td", "num", fmt(s.p));
      k.dataset.label = "Kalshi"; p.dataset.label = "Polymarket US";
      if (s.kw && s.k != null) k.classList.add("thin");
      if (s.pw && s.p != null) p.classList.add("thin");
      (s.b === "Kalshi" ? k : p).classList.toggle("win", s.c || s.k == null || s.p == null);
      let verdict;
      if (s.k == null || s.p == null) verdict = el("td", null, "Only " + s.b + " has an offer");
      else if (!s.c) verdict = el("td", null, "Not comparable: one side has no real market");
      else if (s.s < 0.05) verdict = el("td", null, "Same price");
      else { verdict = el("td"); verdict.append(el("span", "save", s.b + " is " + s.s.toFixed(1) + "¢ cheaper")); }
      verdict.classList.add("verdict");
      const n = el("td", "num", s.n == null ? "–" : (s.n >= 100 ? Math.round(s.n).toLocaleString() : (+s.n.toFixed(2)).toString()));
      n.dataset.label = "Contracts";
      tr.append(m, k, p, n, verdict);
      tbody.append(tr);
    }
    if (!list.length) { const tr = el("tr"), td = el("td", "empty", "No matched market has those words. Try fewer words, like bitcoin or miami."); td.colSpan = 5; tr.append(td); tbody.append(tr); }
    count.textContent = list.length + " market" + (list.length === 1 ? "" : "s");
    document.getElementById("buy").textContent = side;
  }
  for (const b of document.querySelectorAll(".seg button")) b.addEventListener("click", () => {
    side = b.dataset.side;
    for (const x of document.querySelectorAll(".seg button")) x.setAttribute("aria-pressed", x === b);
    render();
  });
  q.addEventListener("input", render);
  render();
}
</script>"""


def prices_page(rows, when):
    items = price_items(rows)
    data = json.dumps(items, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    real = sum(1 for i in items if i["YES"] and i["YES"]["c"])
    body = f"""<div class="band" style="padding-top:0">
  <h1>Buying a contract? Check which platform is cheaper.</h1>
  <p class="lede">The same market on Kalshi and Polymarket US, priced side by side after each platform's estimated taker fee. Pick YES or NO, search for a market, and see where your money goes further.</p>
  <p class="meta">Prices from a snapshot taken {html.escape(when_text(when))}. {real} of {len(items)} markets have real orders on both platforms. Prices move fast, so confirm on the platform before you trade.</p>
  <div class="controls">
    <div class="seg" role="group" aria-label="Side to buy">
      <button type="button" data-side="YES" aria-pressed="true">Buy YES</button>
      <button type="button" data-side="NO" aria-pressed="false">Buy NO</button>
    </div>
    <input class="search" id="q" type="search" placeholder="Search: bitcoin, miami, fed, a team" aria-label="Search markets">
    <span class="count" id="count"></span>
  </div>
  <div class="sheet tablewrap">
    <table class="pt">
      <thead><tr><th>Market</th><th class="num">Kalshi</th><th class="num">Polymarket US</th><th class="num">Contracts at best price</th><th>Buying <span id="buy">YES</span></th></tr></thead>
      <tbody id="rows"></tbody>
    </table>
  </div>
  <div class="key"><span>Prices include estimated fees, per $1 contract.</span><span>Struck-through prices come from a market with a spread over 10¢, often a placeholder order.</span></div>
</div>
<div class="band">
  <div class="end"><h2>Want alerts when one platform gets cheaper?</h2><a class="cta" href="{html.escape(SIGNUP_URL)}" rel="noopener">Join the early-access list</a></div>
</div>
"""
    return page("Best price: Kalshi vs Polymarket US | Rule Watch",
                "Which platform is cheaper for YES or NO on markets listed on both Kalshi and Polymarket US, after fees.",
                "prices.html", body,
                "Fees: Kalshi about 0.07 x P x (1 - P) per contract and Polymarket US about 0.06 x P x (1 - P), both estimates. "
                "Matching markets can still have different rules: see the rule differences page.",
                PRICES_CSS, PRICES_JS % data)


# ---------- data feed page ----------

DATA_CSS = """
.stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));border-top:2px solid var(--ink);margin:26px 0 8px}
.stats div{padding:14px 18px 6px 0}
.stats b{display:block;font-size:clamp(30px,4vw,44px);font-weight:800;line-height:1;letter-spacing:-.02em}
.stats span{color:var(--muted);font-size:14.5px}
h2.sec{font-size:clamp(22px,2.8vw,30px);line-height:1.1;margin:0 0 6px;letter-spacing:-.01em}
.secsub{margin:0 0 16px;color:var(--muted);max-width:70ch}
.cols{columns:2 360px;column-gap:40px;margin:0;padding:0;list-style:none}
.cols li{break-inside:avoid;padding:8px 0;border-top:1px solid var(--rule);font-size:15px}
.cols code{font-weight:700;font-family:inherit;display:block}
.cols span{color:var(--muted)}
.uses{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:0;border-top:1px solid var(--rule)}
.uses div{padding:16px 20px 16px 0}
.uses h3{margin:0 0 4px;font-size:17px}
.uses p{margin:0;font-size:15px;color:var(--muted)}
td.ok{color:var(--ok);font-weight:700}
td.bad{color:var(--brick);font-weight:700}
@media(max-width:760px){.stats{grid-template-columns:1fr 1fr}.uses{grid-template-columns:1fr}}
"""

SAMPLE_COLS = [("event", "Event"), ("kalshi_outcome", "Outcome"), ("kalshi_yes_ask", "Kalshi YES ask"),
               ("poly_yes_ask", "Polymarket YES ask"), ("cheaper_yes", "Cheaper for YES"),
               ("rules_verdict", "Rules check")]


def verdict_text(v):
    return {"LIKELY_EQUIVALENT": "Same rules", "EQUIVALENT_EXCEPT_EDGE_CASES": "Same except edge cases",
            "RISKY": "Rules differ", "NOT_COMPARABLE": "Not the same bet"}.get(v, "Not checked yet")


def showcase_rows(feed, n=8):
    """Sample rows for the page: priced markets, rules-checked first, at most two per category,
    one per event, so the sample shows the range of the feed."""
    def enough(r):        # real orders on both: no tiny placeholder sizes
        sizes = [bp.num(r.get(c)) for c in ("kalshi_ask_size", "poly_ask_size", "kalshi_bid_size", "poly_bid_size")]
        return all(x is not None and x >= bp.SMALL_SIZE for x in sizes)
    priced = [r for r in feed if r["status"] == "priced" and r["liquidity"] == "ok" and enough(r)]
    priced.sort(key=lambda r: (not r["rules_verdict"], r["liquidity"] != "ok"))
    picked, per_cat, events = [], Counter(), set()
    for r in priced:
        cat = ph.category(r["kalshi_ticker"])
        if per_cat[cat] >= 2 or r["event"] in events:
            continue
        picked.append(r)
        per_cat[cat] += 1
        events.add(r["event"])
        if len(picked) == n:
            break
    return picked


def data_page(feed, when):
    e = html.escape
    priced = [r for r in feed if r["status"] == "priced"]
    checked = [r for r in feed if r["rules_verdict"]]
    cats = Counter(ph.category(r["kalshi_ticker"]) for r in feed)
    sample = showcase_rows(feed)
    rows = []
    for r in sample:
        cells = []
        for key, _ in SAMPLE_COLS:
            v = r.get(key, "")
            if key in ("kalshi_yes_ask", "poly_yes_ask"):
                cells.append(f'<td class="num">{"–" if v in ("", None) else f"{float(v) * 100:.0f}¢"}</td>')
            elif key == "cheaper_yes":
                saving = r.get("yes_saving_cents")
                if v and float(saving) >= 0.05:
                    cells.append(f"<td>{e(v)} by {float(saving):.1f}¢</td>")
                else:
                    cells.append("<td>Same price</td>" if v else "<td>Not comparable</td>")
            elif key == "rules_verdict":
                cls = "ok" if v in ("LIKELY_EQUIVALENT", "EQUIVALENT_EXCEPT_EDGE_CASES") else "bad" if v else ""
                cells.append(f'<td class="{cls}">{e(verdict_text(v))}</td>')
            else:
                cells.append(f"<td>{e(str(v))}</td>")
        rows.append("<tr>" + "".join(cells) + "</tr>")
    head = "".join(f'<th{" class=num" if k.endswith("ask") else ""}>{e(t)}</th>' for k, t in SAMPLE_COLS)
    col_items = "".join(f"<li><code>{e(c)}</code><span>{e(fd.COLUMN_NOTES[c])}</span></li>" for c in fd.FEED_COLUMNS)
    top_cats = ", ".join(f"{e(c)} ({n})" for c, n in cats.most_common(6))
    body = f"""<div class="band" style="padding-top:0">
  <h1>Every market listed on both Kalshi and Polymarket US, in one file.</h1>
  <p class="lede">The two platforms name, split and word the same bets differently, so matching them by hand is slow. This feed does it for you: each matched pair with live order-book prices, sizes, the cheaper side after fees, a rules check and how each side settled.</p>
  <p class="meta">Built {e(when_text(when))}. Most common categories: {top_cats}.</p>
  <div class="stats">
    <div><b>{len(feed)}</b><span>matched markets</span></div>
    <div><b>{len(priced)}</b><span>with prices on both</span></div>
    <div><b>{len(checked)}</b><span>rules-checked</span></div>
    <div><b>{len(fd.FEED_COLUMNS)}</b><span>columns per market</span></div>
  </div>
</div>
<div class="band">
  <h2 class="sec">Free sample</h2>
  <p class="secsub">A few rows from the latest file, with six of the {len(fd.FEED_COLUMNS)} columns. The full feed is a CSV and a JSON file, updated daily.</p>
  <div class="sheet tablewrap"><table><thead><tr>{head}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>
</div>
<div class="band">
  <h2 class="sec">Who it's for</h2>
  <div class="uses">
    <div><h3>Traders on both platforms</h3><p>See at a glance where each market is cheaper and whether the rules really match.</p></div>
    <div><h3>Bot and model builders</h3><p>Skip building your own market matcher. Load one file with both platforms' ids side by side.</p></div>
    <div><h3>Researchers and writers</h3><p>Compare how the two markets price the same event, and when they settle differently.</p></div>
  </div>
</div>
<div class="band">
  <h2 class="sec">What's in each row</h2>
  <ul class="cols">{col_items}</ul>
</div>
<div class="band">
  <div class="end"><h2>Want the full feed?</h2><a class="cta" href="{e(SIGNUP_URL)}" rel="noopener">Ask for access</a></div>
</div>
"""
    return page("Matched-market data feed: Kalshi and Polymarket US | Rule Watch",
                "A daily file of every market listed on both Kalshi and Polymarket US, with prices, the cheaper side and rules checks.",
                "data.html", body,
                "Prices are snapshots and fees are estimates. Rules checks can be wrong: read both platforms' rules before trading.",
                DATA_CSS)


def main():
    rows = bp.load_rows()
    if not rows:
        print("No matched markets yet. Run: python scanner.py --prices-only")
        return
    when = fd.snapshot_time()
    feed = fd.build_feed(rows, fd.load_rule_checks(), sc.load_settlements(), when)
    os.makedirs(SITE_DIR, exist_ok=True)
    for name, text in (("prices.html", prices_page(rows, when)), ("data.html", data_page(feed, when))):
        with open(os.path.join(SITE_DIR, name), "w", encoding="utf-8") as f:
            f.write(text)
    print(f"Built site/prices.html and site/data.html from prices taken {when_text(when)}.\n"
          "Upload them to your GitHub repo (Add file > Upload files) to update the website.")


if __name__ == "__main__":
    main()
