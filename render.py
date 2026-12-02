#!/usr/bin/env python3
"""Render dependents.json as the Tau Ceti statistics chart and its list page.

Writes `dependents.svg`, a cumulative chart in the shared Tau Ceti chart style (with the
exact-value hover metadata that the site's chart-hover.js reads), and `dependents.html`, a
standalone page listing every repository and Palomar registration. The site links the chart to
the page. `--chart-style-dir` is a directory holding chart_style.py from TauCetiProject/TauCetiTools
(tauceti_tools/assets/scripts).
"""

import argparse
import datetime as dt
import html
import json
import sys
from pathlib import Path

W, H = 900, 460
L, R, T, B = 64, 28, 76, 52


def series(ledger):
    repos = list(ledger.get("repos", {}).values())
    palomar = (ledger.get("palomar") or {}).get("entries", [])
    starts = [r["added"] for r in repos] + [e["registered"] for e in palomar if e.get("registered")]
    end = dt.date.fromisoformat(ledger["updated"])
    start = dt.date.fromisoformat(min(starts)) - dt.timedelta(days=1) if starts else end
    days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]

    def active(r, day):
        d = day.isoformat()
        return r["added"] <= d and not (r["status"] == "dropped" and r.get("dropped_on", "9999") <= d)

    out = {"labels": [d.isoformat() for d in days], "dependency": [], "vendored": [], "palomar": []}
    for day in days:
        d = day.isoformat()
        out["dependency"].append(sum(active(r, day) for r in repos if r["kind"] == "dependency"))
        out["vendored"].append(sum(active(r, day) for r in repos if r["kind"] == "vendored"))
        out["palomar"].append(sum(1 for e in palomar if (e.get("registered") or "9999") <= d))
    out["repos"] = [a + b for a, b in zip(out["dependency"], out["vendored"])]
    return out


def axis(v):
    """(ymax, step): at most eight gridlines with a little headroom above v."""
    target = max(v * 1.05, 5)
    for step in (1, 2, 5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000, 10000):
        if -(-target // step) <= 8:
            return int(-(-target // step) * step), step
    return int(target), int(target)


def render_svg(ledger, cs):
    s = series(ledger)
    labels = s["labels"]
    pw, ph = W - L - R, H - T - B
    n = len(labels)
    ymax, ystep = axis(max(s["repos"] + s["palomar"] + [1]))

    def X(i):
        return L + (i / max(n - 1, 1)) * pw

    def Y(v):
        return T + ph - v / ymax * ph

    def step_path(values):
        pts = [f"M{X(0):.1f},{Y(values[0]):.1f}"]
        for i in range(1, n):
            if values[i] != values[i - 1]:
                pts.append(f"H{X(i):.1f}V{Y(values[i]):.1f}")
        pts.append(f"H{X(n - 1):.1f}")
        return "".join(pts)

    lines = [
        ("All repositories", s["repos"], cs.PALETTE[0], 2.5),
        ("Git dependency", s["dependency"], cs.PALETTE[2], 2),
        ("Palomar registrations", s["palomar"], cs.PALETTE[1], 2),
    ]
    grid = []
    for v in range(0, ymax + 1, ystep):
        grid.append(f'<line class="grid" x1="{L}" y1="{Y(v):.1f}" x2="{L + pw}" y2="{Y(v):.1f}"/>'
                    f'<text class="tick ytick" x="{L - 10}" y="{Y(v) + 4:.1f}">{v:,}</text>')
    xt, last = [], -1e9
    for i, d in enumerate(labels):
        day = dt.date.fromisoformat(d)
        if i == n - 1:
            if xt and X(i) - last < 70:
                xt.pop()  # the final date always gets a label; drop a crowded month label instead
        elif not (day.day == 1 or i == 0) or X(i) - last < 70:
            continue
        xt.append(f'<text class="tick xtick" x="{X(i):.1f}" y="{T + ph + 24}">{day:%b} {day.day}</text>')
        last = X(i)
    legend, lx = [], L
    for name, values, colour, _ in lines:
        legend.append(f'<rect x="{lx}" y="{T - 18}" width="14" height="4" rx="2" fill="{colour}"/>'
                      f'<text class="legend" x="{lx + 20}" y="{T - 13}">{html.escape(name)} ({values[-1]:,})</text>')
        lx += 40 + 7.0 * len(f"{name} ({values[-1]:,})")
    paths = "".join(
        f'<path d="{step_path(v)}" fill="none" stroke="{c}" stroke-width="{w}" '
        f'stroke-linejoin="round" stroke-linecap="round"/>' for _, v, c, w in lines)
    total = s["repos"][-1]
    metadata = cs.hover_metadata([{
        "bounds": [L, T, pw, ph], "x": [round(X(i), 1) for i in range(n)], "labels": labels,
        "series": [
            {"label": "All repositories", "unit": "repos", "values": s["repos"]},
            {"label": "Git dependency", "unit": "repos", "values": s["dependency"]},
            {"label": "Vendored copy", "unit": "repos", "values": s["vendored"]},
            {"label": "Palomar registrations", "unit": "entries", "values": s["palomar"]},
        ],
        "note": "Public GitHub repositories found by code search: a lower bound.",
    }])
    title = "Who uses Tau Ceti?"
    subtitle = (f"{total:,} public GitHub repositories and {s['palomar'][-1]:,} Palomar registrations "
                f"as of {ledger['updated']} · click for the list")
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" role="img"
     aria-label="{html.escape(title)} {html.escape(subtitle)}">
  {metadata}
  <style>
    {cs.base_css(W)}
    .ytick{{text-anchor:end}}
    .xtick{{text-anchor:middle}}
    .legend{{font-size:{cs.css_px(W, 12)};fill:{cs.TEXT}}}
  </style>
  {cs.card_rect(W, H)}
  <text class="title" x="{L}" y="30">{title}</text>
  <text class="subtitle" x="{L}" y="48">{html.escape(subtitle)}</text>
  {"".join(legend)}
  {"".join(grid)}
  <line class="axis" x1="{L}" y1="{T}" x2="{L}" y2="{T + ph}"/>
  <line class="axis" x1="{L}" y1="{T + ph}" x2="{L + pw}" y2="{T + ph}"/>
  {paths}
  {"".join(xt)}
</svg>
'''


PAGE_CSS = """
* { box-sizing: border-box; }
body { margin: 0; background: #0b1229; color: #eef2fb;
       font: 16px/1.5 'Helvetica Neue',Helvetica,Arial,'Liberation Sans',sans-serif; }
main { max-width: 1100px; margin: 0 auto; padding: 32px 20px 64px; }
h1 { font-size: 30px; margin: 8px 0 4px; }
h2 { font-size: 22px; margin: 36px 0 8px; }
p { margin: 8px 0; }
a { color: #5eead4; }
.muted, .back { color: #9aa6c9; font-size: 15px; }
.back a { color: #9aa6c9; }
section { background: #101936; border: 1px solid #1b2547; border-radius: 12px; padding: 8px 20px 16px; margin-top: 20px; }
table { width: 100%; border-collapse: collapse; }
th, td { border-top: 1px solid #27335a; padding: 8px 10px 8px 0; text-align: left; vertical-align: top; }
th { color: #9aa6c9; font-weight: 400; font-size: 14px; border-top: 0; }
td.num, th.num { text-align: right; white-space: nowrap; }
td.date { white-space: nowrap; color: #9aa6c9; }
.desc { color: #9aa6c9; font-size: 14px; }
.tag { font-size: 12px; padding: 1px 7px; border-radius: 9px; background: #27335a; color: #9aa6c9; white-space: nowrap; }
@media (max-width: 700px) { .desc, .hide-narrow { display: none; } }
"""


def render_html(ledger):
    esc = html.escape
    repos = ledger.get("repos", {})
    active = sorted(((name, r) for name, r in repos.items() if r["status"] == "active"),
                    key=lambda kv: (kv[1]["added"], kv[0].lower()), reverse=True)
    dropped = sorted(((n, r) for n, r in repos.items() if r["status"] == "dropped"),
                     key=lambda kv: kv[0].lower())
    palomar = list(reversed((ledger.get("palomar") or {}).get("entries", [])))
    ndep = sum(r["kind"] == "dependency" for _, r in active)

    def repo_rows(items, dropped_col=False):
        rows = []
        for name, r in items:
            kind = "git dependency" if r["kind"] == "dependency" else "vendored copy"
            extra = ' <span class="tag">archived</span>' if r.get("archived") else ""
            when = r.get("dropped_on", "") if dropped_col else r["added"]
            rows.append(
                f'<tr><td><a href="https://github.com/{esc(name)}">{esc(name)}</a>{extra}'
                f'<div class="desc">{esc(r.get("description") or "")}</div></td>'
                f'<td class="hide-narrow"><span class="tag">{kind}</span></td>'
                f'<td class="num hide-narrow">{r.get("stars", 0):,}</td>'
                f'<td class="date">{esc(when)}</td></tr>')
        return "\n".join(rows)

    palomar_rows = "\n".join(
        f'<tr><td><a href="https://palomar-registry.org/entry.html?id={esc(e["id"])}">{esc(e["title"])}</a>'
        f'<div class="desc">{esc(", ".join(e.get("authors", [])))}</div></td>'
        f'<td class="hide-narrow muted">{esc(e["id"])}</td>'
        f'<td class="date">{esc(e.get("registered") or "")}</td></tr>' for e in palomar)
    dropped_html = ""
    if dropped:
        dropped_html = f'''<h2>No longer using Tau Ceti</h2>
<section><table>
<tr><th>Repository</th><th class="hide-narrow">Was</th><th class="num hide-narrow">Stars</th><th>Stopped</th></tr>
{repo_rows(dropped, dropped_col=True)}
</table></section>'''
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>Who uses Tau Ceti?</title>
<style>{PAGE_CSS}</style>
</head>
<body>
<main>
<p class="back"><a href="../statistics/">← Statistics</a></p>
<h1>Who uses Tau Ceti?</h1>
<p>{len(active):,} public GitHub repositories use Tau Ceti: {ndep:,} as a git dependency in their
Lake configuration and {len(active) - ndep:,} with a vendored copy of its sources.
{len(palomar):,} <a href="https://palomar-registry.org/">Palomar</a> registrations build against it.</p>
<p class="muted">Updated {esc(ledger["updated"])}. Repositories are found by GitHub code search over
default branches, which misses private repositories, most forks and anything it has not indexed,
so these counts are a lower bound. The date is when the repository's Lake files first used Tau Ceti.
The data and collector are in
<a href="https://github.com/TauCetiProject/TauCetiDependents">TauCetiProject/TauCetiDependents</a>;
<a href="https://github.com/TauCetiProject/TauCetiDependents/blob/main/dependents.json">dependents.json</a>
has every record.</p>
<h2>GitHub repositories</h2>
<section><table>
<tr><th>Repository</th><th class="hide-narrow">How</th><th class="num hide-narrow">Stars</th><th>Since</th></tr>
{repo_rows(active)}
</table></section>
<h2>Palomar registrations</h2>
<section><table>
<tr><th>Registration</th><th class="hide-narrow">Entry</th><th>Registered</th></tr>
{palomar_rows}
</table></section>
{dropped_html}
</main>
</body>
</html>
'''


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ledger", default="dependents.json")
    ap.add_argument("--chart-style-dir", required=True)
    ap.add_argument("--out-dir", default="site")
    a = ap.parse_args()
    sys.path.insert(0, a.chart_style_dir)
    import chart_style
    ledger = json.loads(Path(a.ledger).read_text())
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "dependents.svg").write_text(render_svg(ledger, chart_style))
    (out / "dependents.html").write_text(render_html(ledger))
    print(f"wrote {out}/dependents.svg and {out}/dependents.html")


if __name__ == "__main__":
    main()
