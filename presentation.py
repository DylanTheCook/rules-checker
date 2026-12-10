"""
How a finished comparison is shown: a colored terminal view (needs the 'rich' package)
and a standalone HTML report you can open in a browser or screenshot.

Both draw from the same `view` dict built by rules_checker.build_view(), so the numbers and
hedge logic are identical everywhere. Nothing here talks to the internet.
"""

import html
import os
import webbrowser
from pathlib import Path

try:
    from rich.console import Console, Group
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich import box
    HAVE_RICH = True
except ImportError:
    HAVE_RICH = False

VERDICT_TEXT = {
    "LIKELY_EQUIVALENT": "Likely equivalent",
    "EQUIVALENT_EXCEPT_EDGE_CASES": "Equivalent except edge cases",
    "RISKY": "Risky: they can resolve differently",
    "NOT_COMPARABLE": "Not comparable: different bets",
}
VERDICT_LEVEL = {"LIKELY_EQUIVALENT": "ok", "EQUIVALENT_EXCEPT_EDGE_CASES": "MEDIUM",
                 "RISKY": "HIGH", "NOT_COMPARABLE": "HIGH"}
SEV_WORD = {"HIGH": "High", "MEDIUM": "Medium", "LOW": "Low"}
FEE_NOTE = ("Fees are estimates: Kalshi about 7% x P x (1 - P) per contract unless the market "
            "is fee-free; Polymarket US fees are not included. Slippage and the time until "
            "payout are not included either.")


def verdict_text(v):
    return VERDICT_TEXT.get(v, v.replace("_", " ").capitalize())


def cents(x):
    return "n/a" if x is None else f"{x * 100:.1f}¢"


def hedge_summary(h):
    """Short description of a hedge's price status."""
    if h["status"] == "no_quote":
        return "No quote available"
    if h["status"] == "no_gap":
        return f"Costs {h['cost'] * 100:.1f}¢. No price gap."
    base = (f"Costs {h['cost'] * 100:.1f}¢. Gross edge {h['gross']:.1f}¢, "
            f"est. fees {h['fee']:.1f}¢, net {h['net']:.1f}¢.")
    if h["status"] == "too_small":
        return base + " Too small to matter after fees and slippage."
    return base


# =====================================================================
# terminal view (rich)
# =====================================================================

RICH_SEV = {"HIGH": "bold red", "MEDIUM": "bold yellow", "LOW": "grey62", "ok": "bold green"}
RICH_RES = {"YES": "bold green", "NO": "bold red", "UNCLEAR": "bold yellow"}


def _quote_text(label, quote, status, color):
    t = Text()
    t.append(f"{label}  ", style=f"bold {color}")
    if status == "none":
        t.append("no quote (not stated in this market's text)", style="dim italic")
        return t
    t.append(f"“{quote}”", style="italic")
    if status == "verified":
        t.append("  ✓ found in rules", style="green")
    else:
        t.append("  ✗ NOT found in rules, double-check", style="bold red")
    return t


def render_rich(v, console=None):
    console = console or Console()
    a, b = v["a"], v["b"]
    A_COL, B_COL = "cyan", "magenta"

    head = Text()
    head.append(f"{a['platform']}  ", style=f"bold {A_COL}")
    head.append(a["title"] + "\n")
    head.append(f"{b['platform']}  ", style=f"bold {B_COL}")
    head.append(b["title"])
    docs = [f"{v[s]['platform']}: {d['url']}" for s in ("a", "b") for d in v[s]["docs"]]
    if docs:
        head.append("\n\nAlso read linked rules: " + "  |  ".join(docs), style="dim")
    console.print()
    console.print(Panel(head, title="Rules comparison", title_align="left", box=box.ROUNDED))

    means = Table(box=box.SIMPLE_HEAD, expand=True, show_edge=False)
    means.add_column(f"YES on {a['platform']} means", style="default", ratio=1, header_style=f"bold {A_COL}")
    means.add_column(f"YES on {b['platform']} means", style="default", ratio=1, header_style=f"bold {B_COL}")
    means.add_row(v["summary_a"], v["summary_b"])
    console.print(means)

    c = v["counts"]
    count_line = Text(f"{len(v['diffs'])} difference(s): ")
    for k in ("HIGH", "MEDIUM", "LOW"):
        count_line.append(f"{SEV_WORD[k]} {c[k]}  ", style=RICH_SEV[k] if c[k] else "dim")
    console.print(count_line)

    for d in v["diffs"]:
        sev = d["severity"]
        parts = []
        if d["a_text"]:
            parts.append(Text.assemble((f"{a['platform']}: ", f"bold {A_COL}"), d["a_text"]))
        if d["b_text"]:
            parts.append(Text.assemble((f"{b['platform']}: ", f"bold {B_COL}"), d["b_text"]))
        parts.append(Text(""))
        parts.append(_quote_text(a["platform"], d["a_quote"], d["a_quote_status"], A_COL))
        parts.append(_quote_text(b["platform"], d["b_quote"], d["b_quote_status"], B_COL))
        parts.append(Text(""))
        parts.append(Text.assemble(("When they'd differ: ", "bold"), d["scenario"]))
        if d["impact"]:
            res = Text("Outcome: ", style="bold")
            res.append(f"{a['platform']} ", style=A_COL)
            res.append(d["a_resolves"] or "?", style=RICH_RES.get(d["a_resolves"], ""))
            res.append("   vs   ")
            res.append(f"{b['platform']} ", style=B_COL)
            res.append(d["b_resolves"] or "?", style=RICH_RES.get(d["b_resolves"], ""))
            parts.append(res)
            parts.append(Text.assemble(("Hedge impact: ", "bold"), d["impact"]))
        title = Text.assemble((f" #{d['n']}  {SEV_WORD.get(sev, sev)} ", RICH_SEV.get(sev, "")),
                              (f" {d['topic']} ", "bold"))
        console.print(Panel(Group(*parts), title=title, title_align="left",
                            border_style=RICH_SEV.get(sev, "white"), box=box.ROUNDED))

    level = VERDICT_LEVEL.get(v["verdict"], "MEDIUM")
    vt = Text()
    vt.append(verdict_text(v["verdict"]) + "\n", style=RICH_SEV[level])
    vt.append(v["verdict_reason"], style="default")
    if v["unverified"]:
        vt.append(f"\n\n{v['unverified']} quote(s) were not found in the rules text. "
                  "Read the original rules before trusting this.", style="bold red")
    console.print(Panel(vt, title="Verdict", title_align="left", border_style=RICH_SEV[level],
                        box=box.HEAVY))

    p = v["pricing"]
    console.print(Text("Prices (YES side, per $1 payout)", style="bold"))
    prices = Table(box=box.SIMPLE_HEAD, show_edge=False)
    prices.add_column("Market")
    prices.add_column("Bid", justify="right")
    prices.add_column("Ask", justify="right")
    prices.add_row(Text(a["platform"], style=A_COL), cents(p["a"]["bid"]), cents(p["a"]["ask"]))
    prices.add_row(Text(b["platform"], style=B_COL), cents(p["b"]["bid"]), cents(p["b"]["ask"]))
    console.print(prices)

    hedges = Table(box=box.SIMPLE_HEAD, show_edge=False, expand=True)
    hedges.add_column("Hedge", ratio=2)
    hedges.add_column("Price", ratio=3)
    hedges.add_column("Can lose both legs if", ratio=3)
    for h in p["hedges"]:
        style = "bold green" if h["status"] == "edge" else ("dim" if h["status"] != "too_small" else "yellow")
        if h["breakers"]:
            brk = Text("; ".join(f"#{x['n']} {x['topic']} ({SEV_WORD.get(x['severity'], x['severity'])})"
                                 for x in h["breakers"]), style="red")
        elif h["status"] == "edge":
            brk = Text("No rule difference found. Read both rule sets yourself first.", style="green")
        else:
            brk = Text("Nothing found", style="dim")
        hedges.add_row(f"{h['n']}. {h['name']}", Text(hedge_summary(h), style=style), brk)
    console.print(hedges)
    console.print(Text(FEE_NOTE, style="dim"))
    console.print(Text("Reading aid only, not advice. Check the rules on each platform yourself.",
                       style="dim italic"))


# =====================================================================
# HTML report
# =====================================================================

CSS = """
:root{
  --paper:#F3F5F7; --sheet:#FFFFFF; --ink:#1B2733; --muted:#5E6B7A; --rule:#D5DCE3;
  --a:#0E7468; --a-soft:#E3F1EF; --b:#3B4CC0; --b-soft:#E8EAF8;
  --high:#B42318; --medium:#A35F00; --low:#66758A; --ok:#1E7A3C;
  --yes:#1E7A3C; --no:#B42318; --unclear:#A35F00;
}
*{box-sizing:border-box}
html{font-size:17px}
body{margin:0;background:var(--paper);color:var(--ink);
  font-family:"IBM Plex Sans",system-ui,-apple-system,"Segoe UI",sans-serif;line-height:1.5;
  font-variant-numeric:tabular-nums}
main{max-width:1040px;margin:0 auto;padding:40px 24px 64px}
a{color:inherit}
a:focus-visible{outline:3px solid var(--b);outline-offset:2px}
.markets{display:grid;gap:6px;margin:0 0 28px}
.market{display:flex;gap:14px;align-items:baseline;font-size:1.45rem;line-height:1.25;font-weight:600;margin:0}
.market .venue{flex:0 0 auto;font-size:.8rem;font-weight:600;padding:3px 10px;border-radius:999px;transform:translateY(-3px)}
.market.a .venue{background:var(--a-soft);color:var(--a)}
.market.b .venue{background:var(--b-soft);color:var(--b)}
.verdict{border-radius:6px;padding:18px 22px;margin:0 0 32px;background:var(--sheet);
  border:1px solid var(--rule);border-left:8px solid var(--lvl)}
.verdict h2{margin:0 0 4px;font-size:1.25rem;color:var(--lvl)}
.verdict p{margin:0;max-width:72ch}
.verdict .warn{margin-top:10px;color:var(--high);font-weight:600}
.means{display:grid;grid-template-columns:1fr 1fr;gap:0;margin:0 0 36px;background:var(--sheet);
  border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.means div{padding:16px 20px}
.means div+div{border-left:1px solid var(--rule)}
.means h3{margin:0 0 6px;font-size:.95rem}
.means .a h3{color:var(--a)} .means .b h3{color:var(--b)}
.means p{margin:0;max-width:60ch}
h2.section{font-size:1.1rem;margin:0 0 14px}
.counts{color:var(--muted);font-weight:400}
.diff{background:var(--sheet);border:1px solid var(--rule);border-radius:6px;margin:0 0 18px;
  border-top:5px solid var(--sev)}
.diff header{display:flex;gap:12px;align-items:baseline;padding:14px 20px 0}
.diff header .num{color:var(--muted);font-weight:600}
.diff header h3{margin:0;font-size:1.1rem}
.sev{margin-left:auto;font-size:.85rem;font-weight:600;color:var(--sev)}
.sides{display:grid;grid-template-columns:1fr 1fr;gap:16px;padding:14px 20px}
.side p{margin:0 0 8px;font-size:.95rem}
.side .who{font-weight:600}
.side.a .who{color:var(--a)} .side.b .who{color:var(--b)}
blockquote{margin:0;padding:10px 14px;font-family:"IBM Plex Serif",Georgia,serif;font-size:.95rem;
  line-height:1.6;border-left:3px solid currentColor;border-radius:0 4px 4px 0}
.side.a blockquote{color:var(--a);background:var(--a-soft)}
.side.b blockquote{color:var(--b);background:var(--b-soft)}
blockquote span{color:var(--ink)}
.check{display:block;margin-top:6px;font-family:"IBM Plex Sans",system-ui,sans-serif;font-size:.8rem;color:var(--muted)}
.check.bad{color:var(--high);font-weight:600}
.silent{margin:0;padding:10px 14px;font-size:.9rem;color:var(--muted);border:1px dashed var(--rule);border-radius:4px}
.scenario{padding:0 20px 14px;margin:0;max-width:80ch}
.fork{display:grid;grid-template-columns:1fr auto 1fr;align-items:stretch;margin:0 20px 14px;
  border:1px solid var(--rule);border-radius:6px;overflow:hidden}
.fork div{padding:12px 16px;display:flex;flex-direction:column;gap:2px}
.fork .vs{justify-content:center;color:var(--muted);font-size:.85rem;border-left:1px solid var(--rule);border-right:1px solid var(--rule)}
.fork .venue{font-size:.85rem;font-weight:600}
.fork .fa .venue{color:var(--a)} .fork .fb .venue{color:var(--b)}
.fork .fb{text-align:right;align-items:flex-end}
.res{font-size:1.6rem;font-weight:700;line-height:1.1}
.res.YES{color:var(--yes)} .res.NO{color:var(--no)} .res.UNCLEAR{color:var(--unclear);font-size:1.25rem}
.impact{margin:0;padding:12px 20px 16px;border-top:1px solid var(--rule);font-size:.95rem}
.prices{background:var(--sheet);border:1px solid var(--rule);border-radius:6px;padding:18px 20px;margin-top:32px}
table{border-collapse:collapse;width:100%}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--rule);vertical-align:top;font-size:.95rem}
th{font-weight:600;color:var(--muted)}
td.num,th.num{text-align:right}
.quotes{max-width:420px;margin-bottom:18px}
.hedge-edge{color:var(--ok);font-weight:600}
.hedge-small{color:var(--medium)}
.breakers{color:var(--high)}
.note{color:var(--muted);font-size:.85rem;margin:12px 0 0;max-width:80ch}
footer{margin-top:36px;color:var(--muted);font-size:.85rem}
footer p{margin:4px 0}
@media (max-width:720px){
  html{font-size:16px} main{padding:24px 14px 48px}
  .means,.sides{grid-template-columns:1fr} .means div+div{border-left:0;border-top:1px solid var(--rule)}
  .market{flex-direction:column;gap:4px}
  table.hedges thead{display:none}
  table.hedges tr{display:block;padding:10px 0;border-bottom:1px solid var(--rule)}
  table.hedges td{display:block;border:0;padding:2px 0}
  table.hedges td:first-child{font-weight:600}
}
@media print{body{background:#fff} .diff,.verdict,.means,.prices{break-inside:avoid}}
"""

SEV_VAR = {"HIGH": "var(--high)", "MEDIUM": "var(--medium)", "LOW": "var(--low)", "ok": "var(--ok)"}


def e(x):
    return html.escape(str(x if x is not None else ""))


def _link(url):
    u = str(url)
    if u.startswith(("http://", "https://")):
        return f'<a href="{e(u)}">{e(u)}</a>'
    return e(u)


def _side_html(cls, venue, text, quote, status):
    out = [f'<div class="side {cls}">']
    if text:
        out.append(f'<p><span class="who">{e(venue)}:</span> {e(text)}</p>')
    if status == "none":
        out.append('<p class="silent">No matching rule text in what this market published.</p>')
    else:
        check = ('<span class="check">Quote found in the rules</span>' if status == "verified"
                 else '<span class="check bad">Quote NOT found in the rules. Double-check it.</span>')
        out.append(f"<blockquote><span>“{e(quote)}”</span>{check}</blockquote>")
    out.append("</div>")
    return "".join(out)


def render_html(v, when=None):
    a, b = v["a"], v["b"]
    level = VERDICT_LEVEL.get(v["verdict"], "MEDIUM")
    c = v["counts"]
    parts = [f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{e(a['platform'])} vs {e(b['platform'])}: {e(a['title'])}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;600;700&family=IBM+Plex+Serif:ital@0;1&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><main>
<section class="markets" aria-label="Markets compared">
  <h1 class="market a"><span class="venue">{e(a['platform'])}</span><span>{e(a['title'])}</span></h1>
  <p class="market b"><span class="venue">{e(b['platform'])}</span><span>{e(b['title'])}</span></p>
</section>
<section class="verdict" style="--lvl:{SEV_VAR[level]}">
  <h2>{e(verdict_text(v['verdict']))}</h2>
  <p>{e(v['verdict_reason'])}</p>"""]
    if v["unverified"]:
        parts.append(f'<p class="warn">{v["unverified"]} quote(s) were not found in the rules text. '
                     "Read the original rules before trusting this verdict.</p>")
    parts.append(f"""</section>
<section class="means" aria-label="What YES means on each market">
  <div class="a"><h3>YES on {e(a['platform'])} means</h3><p>{e(v['summary_a'])}</p></div>
  <div class="b"><h3>YES on {e(b['platform'])} means</h3><p>{e(v['summary_b'])}</p></div>
</section>
<h2 class="section">Where the rules differ <span class="counts">({len(v['diffs'])} found:
 {c['HIGH']} high, {c['MEDIUM']} medium, {c['LOW']} low)</span></h2>""")
    if not v["diffs"]:
        parts.append('<p>No differences that would change the outcome were found.</p>')
    for d in v["diffs"]:
        sev = d["severity"]
        parts.append(f"""<article class="diff" style="--sev:{SEV_VAR.get(sev, 'var(--low)')}" id="d{d['n']}">
<header><span class="num">#{d['n']}</span><h3>{e(d['topic'])}</h3><span class="sev">{e(SEV_WORD.get(sev, sev))} risk</span></header>
<div class="sides">{_side_html('a', a['platform'], d['a_text'], d['a_quote'], d['a_quote_status'])}{_side_html('b', b['platform'], d['b_text'], d['b_quote'], d['b_quote_status'])}</div>
<p class="scenario"><strong>When they'd differ:</strong> {e(d['scenario'])}</p>""")
        if d["impact"]:
            parts.append(f"""<div class="fork" aria-label="How each market resolves in that case">
  <div class="fa"><span class="venue">{e(a['platform'])}</span><span class="res {e(d['a_resolves'])}">{e(d['a_resolves'].capitalize())}</span></div>
  <div class="vs">vs</div>
  <div class="fb"><span class="venue">{e(b['platform'])}</span><span class="res {e(d['b_resolves'])}">{e(d['b_resolves'].capitalize())}</span></div>
</div>
<p class="impact"><strong>Hedge impact:</strong> {e(d['impact'])}</p>""")
        parts.append("</article>")

    p = v["pricing"]
    parts.append(f"""<section class="prices" aria-label="Prices">
<h2 class="section">Prices and hedges</h2>
<table class="quotes"><thead><tr><th>YES side, per $1 payout</th><th class="num">Bid</th><th class="num">Ask</th></tr></thead><tbody>
<tr><td>{e(a['platform'])}</td><td class="num">{cents(p['a']['bid'])}</td><td class="num">{cents(p['a']['ask'])}</td></tr>
<tr><td>{e(b['platform'])}</td><td class="num">{cents(p['b']['bid'])}</td><td class="num">{cents(p['b']['ask'])}</td></tr>
</tbody></table>
<table class="hedges"><thead><tr><th>Hedge</th><th>Price</th><th>Can lose both legs if</th></tr></thead><tbody>""")
    for h in p["hedges"]:
        cls = {"edge": "hedge-edge", "too_small": "hedge-small"}.get(h["status"], "")
        if h["breakers"]:
            brk = "<br>".join(f'<a href="#d{x["n"]}">#{x["n"]} {e(x["topic"])}</a> '
                              f'({e(SEV_WORD.get(x["severity"], x["severity"]).lower())})'
                              for x in h["breakers"])
            brk = f'<span class="breakers">{brk}</span>'
        elif h["status"] == "edge":
            brk = "No rule difference found. Read both rule sets yourself before acting."
        else:
            brk = '<span class="counts">Nothing found</span>'
        parts.append(f'<tr><td>{h["n"]}. {e(h["name"])}</td><td class="{cls}">{e(hedge_summary(h))}</td><td>{brk}</td></tr>')
    parts.append(f"""</tbody></table>
<p class="note">{e(FEE_NOTE)} A price gap that exists because of a rule difference is not free money.</p>
</section>
<footer>""")
    docs = [(v[s]["platform"], d["url"]) for s in ("a", "b") for d in v[s]["docs"]]
    for venue, url in docs:
        parts.append(f"<p>Also read {e(venue)} rules document: {_link(url)}</p>")
    usage = v.get("usage") or {}
    meta = f"Market IDs: {e(a['id'])} and {e(b['id'])}. Model: {e(v.get('model', ''))}."
    if usage.get("input_tokens"):
        meta += f" API usage: {usage['input_tokens']} tokens in, {usage['output_tokens']} out."
    if when is not None:
        meta += f" Run at {e(when.strftime('%Y-%m-%d %H:%M UTC'))}."
    parts.append(f"<p>{meta}</p><p>Reading aid only, not financial or betting advice. "
                 "Check the rules on each platform yourself.</p></footer></main></body></html>")
    return "\n".join(parts)


def write_html(v, out_dir, when, name_id):
    os.makedirs(out_dir, exist_ok=True)
    path = Path(out_dir) / f"{when:%Y%m%d-%H%M%S}_{name_id}.html"
    path.write_text(render_html(v, when), encoding="utf-8")
    return path


def open_in_browser(path):
    try:
        webbrowser.open(Path(path).resolve().as_uri())
    except Exception:
        pass
