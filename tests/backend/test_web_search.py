"""web_search.py: query building, news/Wikipedia growth, check 5, facts — no network."""
import json
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent.parent))

from pipeline.agents import research_agent as ra  # noqa: E402
from pipeline.agents import scripting_agent as sa  # noqa: E402
from pipeline.agents import web_search as ws  # noqa: E402

AS_OF = date(2026, 12, 4)


def _rss(n: int) -> str:
    return "<rss><channel>" + "<item><title>x</title></item>" * n + "</channel></rss>"


def fake_web(news_by_window: list[int] | None = None, article: str | None = None,
             daily_views: list[int] | None = None, extract: str = ""):
    """A stand-in for _cached_get. news_by_window: newest week first."""
    def get(url, params=None):
        params = params or {}
        if url == ws.NEWS_URL:
            if news_by_window is None:
                return None
            after = re.search(r"after:(\S+)", params["q"]).group(1)
            week = (AS_OF - date.fromisoformat(after)).days // ws.WINDOW_DAYS
            return 200, _rss(news_by_window[week])
        if url == ws.WIKI_API and params.get("list") == "search":
            hits = [{"title": article}] if article else []
            return 200, json.dumps({"query": {"search": hits}})
        if url == ws.WIKI_API and params.get("prop") == "extracts":
            return 200, json.dumps({"query": {"pages": {"1": {"extract": extract}}}})
        if url.startswith("https://wikimedia.org"):
            if daily_views is None:
                return 404, ""
            items = [{"timestamp": date.fromordinal(AS_OF.toordinal() - i).strftime("%Y%m%d00"),
                      "views": v} for i, v in enumerate(daily_views)]
            return 200, json.dumps({"items": items})
        raise AssertionError(f"unexpected URL {url}")
    return get


def test_search_query_keeps_subject_words():
    assert ws.search_query("4 Push-Up Variations to Build Serious Strength!") == "push-up variations strength"
    assert ws.search_query("iPhone Duo reviews #tech") == "iphone duo reviews"
    assert ws.search_query("10 Best Tips You Need") == ""


def test_news_growth_compares_last_week_with_three_before(monkeypatch):
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[12, 3, 4, 5]))
    news = ws.news_signal("air fryer bark", AS_OF)
    assert news["recent"] == 12 and news["prior_weekly"] == 4
    assert news["growth"] == round(13 / 5, 2)


def test_full_news_feed_every_week_is_not_growth(monkeypatch):
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[100, 100, 100, 100]))
    assert ws.news_signal("iphone", AS_OF)["growth"] == 1.0


def test_check_passes_on_growing_news(monkeypatch):
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[12, 3, 4, 5]))
    check = ws.web_check("Crunchy Air Fryer Chocolate Bark", AS_OF)
    assert check["passes"] is True and check["reason"] == "news growing"


def test_flat_news_and_no_article_is_youtube_only(monkeypatch):
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[5, 5, 5, 5]))
    check = ws.web_check("Motivational Quotes", AS_OF)
    assert check["passes"] is False and check["reason"] == "YouTube-only"


def test_no_network_is_unknown_not_no(monkeypatch):
    monkeypatch.setattr(ws, "_cached_get", lambda url, params=None: None)
    assert ws.web_check("iPhone Duo reviews", AS_OF)["passes"] is None


def test_wikipedia_growth_counts_and_unrelated_article_is_ignored(monkeypatch):
    views = [300] * 7 + [100] * 21
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[0, 0, 0, 0],
                                                    article="IPhone Duo", daily_views=views))
    check = ws.web_check("iPhone Duo reviews", AS_OF)
    assert check["wikipedia"]["growth"] == round(301 / 101, 2) and check["passes"] is True
    monkeypatch.setattr(ws, "_cached_get", fake_web(news_by_window=[0, 0, 0, 0],
                                                    article="Mike Tomlin", daily_views=views))
    assert ws.web_check("Motivational Quotes", AS_OF)["wikipedia"] is None


def test_facts_pick_topic_sentences_within_budget(monkeypatch):
    text = ("Cricket balls are traditionally red and are used in Test cricket matches.\n"
            "White cricket balls are used in One Day International and T20 matches.\n"
            "The ball is made of cork covered by leather and stitched by hand by workers.\n"
            "London is a large city with many famous parks and museums to visit there.")
    monkeypatch.setattr(ws, "_cached_get", fake_web(article="Cricket ball", extract=text))
    facts = ws.wiki_facts("types of cricket balls and when they are used")
    assert [f["text"][:5] for f in facts][:2] == ["Crick", "White"]
    assert all("London" not in f["text"] for f in facts)
    assert facts[0]["url"] == "https://en.wikipedia.org/wiki/Cricket_ball"
    assert ws.wiki_facts("types of cricket balls", max_chars=80) == facts[:1]


def test_facts_go_into_every_scripting_prompt():
    facts = [{"text": "Red balls are used in Test cricket.", "source": "Cricket ball", "url": "u"}]
    baseline = {"wpm": 150, "word_budget": 75}
    prompt = sa.build_prompt("no_history", "cricket balls", "Bold Claim", "list", {}, baseline, [],
                             facts=facts)
    assert "FACTS (from Wikipedia: Cricket ball)" in prompt
    assert "- Red balls are used in Test cricket." in prompt
    assert "FACTS" not in sa.build_prompt("no_history", "cricket balls", "Bold Claim", "list", {},
                                          baseline, [])


def test_web_checks_mark_trends_without_changing_type(monkeypatch):
    monkeypatch.setattr(ws, "web_check", lambda topic, as_of: {
        "query": topic, "news": None, "wikipedia": None,
        "passes": topic == "air fryer bark", "reason": "x"})
    trends = [{"topic": "air fryer bark", "trend_type": "trend"},
              {"topic": "motivational quotes", "trend_type": "evergreen"}]
    ra.add_web_checks(trends, AS_OF)
    assert [t["web_confirmed"] for t in trends] == [True, False]
    assert [t["trend_type"] for t in trends] == ["trend", "evergreen"]
