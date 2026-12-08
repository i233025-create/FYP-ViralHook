"""
web_search.py — trend signals from outside YouTube (no API keys needed)
============================================================================
Facts for scripts come from fact_agent.py.

  web_check(topic, as_of)   Research Agent, check 5: is the topic alive outside
                            YouTube in the week before `as_of`?
      news      Google News RSS (Pakistan edition), articles per 7-day window,
                via the after:/before: search operators, so a past date can be
                checked the same way as today (the E1 evaluation does this).
                growth = articles in the last 7 days ÷ mean of the 3 weeks before.
      wikipedia Pageviews of the topic's best-matching article (Wikimedia
                REST API): mean daily views, last 7 days ÷ the 21 days before.
      passes when news grows (≥ NEWS_MIN_RECENT articles and growth ≥
      GROWTH_MIN) or Wikipedia views grow (≥ WIKI_MIN_DAILY views/day and
      growth ≥ GROWTH_MIN). A topic that fails is marked YouTube-only, not
      dropped.

All calls are cached in pipeline/cache/web/ and never raise: a failed source
returns None and the result says which source failed.
"""

from __future__ import annotations

import hashlib
import json
import re
import statistics
import time
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

USER_AGENT = "research-client/1.0"
TIMEOUT = 15
CACHE_DIR = Path(__file__).parent.parent / "cache" / "web"
CACHE_TTL_HOURS = 24 * 7          # past windows never change; today's changes slowly
REQUEST_GAP_SECONDS = 0.4         # be polite to Google News / Wikimedia

NEWS_URL = "https://news.google.com/rss/search"
NEWS_LOCALE = {"hl": "en-PK", "gl": "PK", "ceid": "PK:en"}
NEWS_CAP = 100                    # the RSS feed returns at most 100 items
WIKI_API = "https://en.wikipedia.org/w/api.php"
PAGEVIEWS_URL = ("https://wikimedia.org/api/rest_v1/metrics/pageviews/per-article/"
                 "en.wikipedia/all-access/user/{title}/daily/{start}/{end}")

WINDOW_DAYS = 7
PRIOR_WINDOWS = 3                 # 3 earlier weeks form the baseline
GROWTH_MIN = 1.3                  # same threshold as the YouTube "growing" check
NEWS_MIN_RECENT = 3               # fewer articles than this is noise
WIKI_MIN_DAILY = 50               # mean daily views below this is noise
QUERY_MAX_WORDS = 4

# Words that describe a Shorts video, not its subject: they only make the
# search miss. Kept short on purpose; everything else is treated as content.
_STOP = set("""
a an the and or but of for to in on at by with from into your you yours my our this that these those
is are was were be been it its how what why when which who will can should must need needs try
best top easy quick simple ways way tips tip tricks trick ideas idea things thing guide must-have
build serious really actually ever every everyone never new today now day daily minute minutes
make makes made get gets let lets use using vs versus more most less than very just only also
video videos shorts short reels viral trending part full ultimate secret secrets hack hacks
""".split())


# ─── Cache / HTTP ──────────────────────────────────────────────────────────────

def _cache_file(key: str) -> Path:
    """Cache file of a request."""
    return CACHE_DIR / (hashlib.sha1(key.encode()).hexdigest()[:20] + ".json")


def _cached_get(url: str, params: dict | None = None) -> tuple[int, str] | None:
    """GET with a disk cache. Returns (status, text) or None on a network error."""
    key = url + "?" + json.dumps(params or {}, sort_keys=True)
    path = _cache_file(key)
    if path.exists() and time.time() - path.stat().st_mtime < CACHE_TTL_HOURS * 3600:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data["status"], data["text"]
    time.sleep(REQUEST_GAP_SECONDS)
    try:
        r = requests.get(url, params=params, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT)
    except requests.RequestException as e:
        print(f"[WebSearch] {url}: {e}")
        return None
    if r.status_code in (200, 404):          # 404 = article has no views: a real answer
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"status": r.status_code, "text": r.text}), encoding="utf-8")
    return r.status_code, r.text


# ─── Query ─────────────────────────────────────────────────────────────────────

def search_query(topic: str, max_words: int = QUERY_MAX_WORDS) -> str:
    """
    Topic label → a short web query: drop numbers, emoji, hashtags and
    words that describe the video rather than its subject.
    "4 Push-Up Variations to Build Serious Strength!" → "push-up variations strength"
    """
    text = re.sub(r"#\w+", " ", topic.lower())
    words = re.findall(r"[a-z][a-z'\-]*[a-z]|[a-z]", text)
    kept = [w for w in words if w not in _STOP and len(w) > 1]
    return " ".join(list(dict.fromkeys(kept))[:max_words])


# ─── News ──────────────────────────────────────────────────────────────────────

def _news_count(query: str, start: date, end: date) -> int | None:
    """Articles whose date is in [start, end) per Google News search operators."""
    q = f"{query} after:{start.isoformat()} before:{end.isoformat()}"
    got = _cached_get(NEWS_URL, {"q": q, **NEWS_LOCALE})
    if not got or got[0] != 200:
        return None
    try:
        return len(ET.fromstring(got[1]).findall(".//item"))
    except ET.ParseError:
        return None


def news_signal(query: str, as_of: date) -> dict | None:
    """Last 7 days vs the mean of the 3 weeks before. None if Google News failed."""
    counts = []
    for w in range(PRIOR_WINDOWS + 1):
        end = as_of + timedelta(days=1) - timedelta(days=WINDOW_DAYS * w)
        n = _news_count(query, end - timedelta(days=WINDOW_DAYS), end)
        if n is None:
            return None
        counts.append(n)
    recent, prior = counts[0], counts[1:]
    prior_mean = statistics.mean(prior)
    # A full feed (100 items) in every window says "much coverage", not growth.
    saturated = recent >= NEWS_CAP and all(p >= NEWS_CAP for p in prior)
    growth = 1.0 if saturated else (recent + 1) / (prior_mean + 1)
    return {"recent": recent, "prior_weekly": round(prior_mean, 1), "growth": round(growth, 2),
            "saturated": saturated}


# ─── Wikipedia ─────────────────────────────────────────────────────────────────

def wiki_articles(query: str, limit: int = 1) -> list[str]:
    """Best-matching article titles (exact title first, then full-text search)."""
    if not query:
        return []
    got = _cached_get(WIKI_API, {"action": "query", "list": "search", "srsearch": query,
                                 "srlimit": limit, "format": "json"})
    if not got or got[0] != 200:
        return []
    try:
        return [hit["title"] for hit in json.loads(got[1])["query"]["search"]]
    except (KeyError, ValueError):
        return []


def _stems(text: str) -> set[str]:
    """First 5 letters of each word: 'deliveries' and 'delivery' match."""
    return {w[:5] for w in re.findall(r"[a-z]+", text.lower()) if len(w) > 2}


def _title_matches(title: str, query: str) -> bool:
    """Search can return an unrelated article ('motivational quotes' → 'Mike Tomlin')."""
    return bool(_stems(title) & _stems(query))


def wiki_signal(query: str, as_of: date) -> dict | None:
    """Views of the matching article: last 7 days vs the 3 weeks before. None if there is none."""
    titles = [t for t in wiki_articles(query, limit=3) if _title_matches(t, query)]
    if not titles:
        return None
    title = titles[0]
    start = as_of - timedelta(days=WINDOW_DAYS * (PRIOR_WINDOWS + 1) - 1)
    url = PAGEVIEWS_URL.format(title=requests.utils.quote(title.replace(" ", "_"), safe=""),
                               start=start.strftime("%Y%m%d"), end=as_of.strftime("%Y%m%d"))
    got = _cached_get(url)
    if not got or got[0] != 200:
        return None
    try:
        views = {item["timestamp"][:8]: item["views"] for item in json.loads(got[1])["items"]}
    except (KeyError, ValueError):
        return None
    days = [(as_of - timedelta(days=i)).strftime("%Y%m%d") for i in range(WINDOW_DAYS * (PRIOR_WINDOWS + 1))]
    daily = [views.get(d, 0) for d in days]
    recent = statistics.mean(daily[:WINDOW_DAYS])
    prior = statistics.mean(daily[WINDOW_DAYS:])
    return {"article": title, "recent_daily": round(recent, 1), "prior_daily": round(prior, 1),
            "growth": round((recent + 1) / (prior + 1), 2)}


# ─── Check 5 ───────────────────────────────────────────────────────────────────

def web_check(topic: str, as_of: date | datetime) -> dict[str, Any]:
    """
    Is `topic` growing outside YouTube in the 7 days up to `as_of`?
    Returns {"query", "news", "wikipedia", "passes", "reason"}; passes is None
    when both sources failed (no network), so a missing signal is never a "no".
    """
    if isinstance(as_of, datetime):
        as_of = as_of.date()
    query = search_query(topic)
    news = news_signal(query, as_of) if query else None
    wiki = wiki_signal(query, as_of) if query else None
    news_ok = bool(news and news["recent"] >= NEWS_MIN_RECENT and news["growth"] >= GROWTH_MIN)
    wiki_ok = bool(wiki and wiki["recent_daily"] >= WIKI_MIN_DAILY and wiki["growth"] >= GROWTH_MIN)
    if news is None and wiki is None:
        passes, reason = None, "no web signal (query empty or both sources failed)"
    else:
        passes = news_ok or wiki_ok
        reason = ("news growing" if news_ok else "") + (" + " if news_ok and wiki_ok else "") + \
                 ("Wikipedia views growing" if wiki_ok else "") if passes else "YouTube-only"
    return {"query": query, "news": news, "wikipedia": wiki, "passes": passes, "reason": reason}
