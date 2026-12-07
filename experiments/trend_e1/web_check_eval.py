"""Check 5 (web_search.web_check) on the hand-labelled E1 rows.

  py -3.10 experiments/trend_e1/web_check_eval.py

For every row in results/labels_<date>.csv (the 4 labelled days) it runs the
web check as of that row's date, so a topic shown on 28 Nov is judged by the
news and Wikipedia views of the week up to 28 Nov. The hand labels are not
changed. Writes results/web_check_eval.md and results/web_check_eval.csv.
"""
from __future__ import annotations

import csv
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))
from pipeline.agents import web_search  # noqa: E402

RESULTS = HERE / "results"
DATES = ["2026-11-28", "2026-12-01", "2026-12-02", "2026-12-04"]


def precision(rows: list[dict]) -> str:
    if not rows:
        return "–"
    hits = sum(r["label"] == "trend" for r in rows)
    return f"{hits / len(rows):.2f} ({hits}/{len(rows)})"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")   # the summary has ≥ and – (Windows console)
    rows = []
    for d in DATES:
        with open(RESULTS / f"labels_{d}.csv", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r["label"] not in ("trend", "not_trend"):
                    continue
                check = web_search.web_check(r["topic"], date.fromisoformat(d))
                news, wiki = check["news"] or {}, check["wikipedia"] or {}
                rows.append({"date": d, "niche": r["niche"], "rank": r["rank"], "topic": r["topic"],
                             "trend_type": r["trend_type"], "label": r["label"],
                             "query": check["query"], "web": check["passes"],
                             "news_recent": news.get("recent"), "news_prior_weekly": news.get("prior_weekly"),
                             "news_growth": news.get("growth"), "wiki_article": wiki.get("article"),
                             "wiki_recent_daily": wiki.get("recent_daily"), "wiki_growth": wiki.get("growth"),
                             "reason": check["reason"]})
                print(f"{d} {r['niche'][:10]:10} {str(check['passes']):5} {r['label']:9} | "
                      f"{check['query']:35} | {check['reason']}")

    with open(RESULTS / "web_check_eval.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    passed = [r for r in rows if r["web"] is True]
    failed = [r for r in rows if r["web"] is False]
    unknown = [r for r in rows if r["web"] is None]
    shown_types = ("trend", "emerging")
    out = [
        "# Check 5 (web) on the hand-labelled E1 rows",
        "",
        f"{len(rows)} labelled rows, 4 days. Web check as of each row's date: Google News (PK) articles "
        f"in the last 7 days vs the 3 weeks before, and Wikipedia pageviews of the matching article. "
        f"Passes when either grows ≥ {web_search.GROWTH_MIN}× (news ≥ {web_search.NEWS_MIN_RECENT} "
        f"articles, Wikipedia ≥ {web_search.WIKI_MIN_DAILY} views/day).",
        "",
        "Precision = share of rows the labellers called `trend`.",
        "",
        "| Rows | Precision |",
        "|---|---|",
        f"| All shown (no web check) | {precision(rows)} |",
        f"| Web check passes | {precision(passed)} |",
        f"| Web check fails (YouTube-only) | {precision(failed)} |",
        f"| No web signal | {precision(unknown)} |",
        f"| System `trend`/`emerging` | {precision([r for r in rows if r['trend_type'] in shown_types])} |",
        f"| System `trend`/`emerging` + web passes | "
        f"{precision([r for r in passed if r['trend_type'] in shown_types])} |",
        "",
        "## By niche",
        "",
        "| Niche | Web passes | Precision when passes | Precision when fails |",
        "|---|---|---|---|",
    ]
    by_niche = defaultdict(list)
    for r in rows:
        by_niche[r["niche"]].append(r)
    for niche, rs in by_niche.items():
        p = [r for r in rs if r["web"] is True]
        out.append(f"| {niche} | {len(p)}/{len(rs)} | {precision(p)} | "
                   f"{precision([r for r in rs if r['web'] is False])} |")
    out += ["", "Per-row signals: `web_check_eval.csv`."]
    (RESULTS / "web_check_eval.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n" + "\n".join(out))


if __name__ == "__main__":
    main()
