"""
Content library, publishing, captions and new-creator onboarding
(backend/content.py + server.py). No LLM, model or network: the caption LLM
is stubbed. Every request is signed in; a second user never sees the first
user's content.
"""

from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("httpx")

from backend import content  # noqa: E402

PLAN = {"title": "Peshawar chapli kabab", "scenes": [
    {"segment": "HOOK", "voiceover": "Bhatti Army pakher raghle! Chapli kabab ka asli raaz.", "caption": "ASLI RAAZ"},
    {"segment": "SETUP", "voiceover": "Hum try kar rahe hain Namak Mandi ka kabab.", "caption": "NAMAK MANDI"},
]}
NEW_CREATOR = {"name": "Sara Khan", "handle": "sarabakes", "niche": "Food & Cooking",
               "contentPreferences": "Quick desi recipes, budget meals and honest reviews"}


@pytest.fixture
def client(make_user_client):
    """A signed-in test user."""
    c = make_user_client("owner@example.com")
    c.make_user_client = make_user_client
    return c


def _draft(client, **extra):
    """Save a draft through the API."""
    res = client.post("/content", json={"title": PLAN["title"], "topic": "Peshawar chapli kabab",
                                        "niche": "Food & Cooking", "plan": PLAN, **extra})
    assert res.status_code == 201, res.text
    return res.json()


def _future(hours=24):
    """A time some hours from now, as ISO text."""
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def test_library_starts_empty_then_lists_newest_first(client):
    """Library starts empty then lists newest first."""
    assert client.get("/content").json() == {"history": [], "counts": {"Draft": 0, "Scheduled": 0, "Published": 0}}
    first = _draft(client, hookType="Bold Claim", overall=84)
    second = _draft(client)
    body = client.get("/content").json()
    assert [i["id"] for i in body["history"]] == [second["id"], first["id"]]
    assert body["counts"]["Draft"] == 2
    assert first["status"] == "Draft" and first["overall"] == 84 and first["plan"] == PLAN


def test_update_records_export_video_and_plan_edits(client):
    """Update records export video and plan edits."""
    item = _draft(client)
    res = client.patch(f"/content/{item['id']}", json={"xmlExported": True, "videoJobId": "abc123def456",
                                                       "plan": {**PLAN, "title": "Edited title"}})
    assert res.status_code == 200
    body = res.json()
    assert body["xmlExported"] and body["videoJobId"] == "abc123def456" and body["title"] == "Edited title"


def test_schedule_then_mark_posted(client):
    """Schedule then mark posted."""
    item = _draft(client)
    res = client.post("/publish/schedule", json={"contentId": item["id"], "caption": "Kal aayega!",
                                                 "scheduledAt": _future()})
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "Scheduled" and res.json()["caption"] == "Kal aayega!"

    res = client.post("/publish/mark-posted", json={"contentId": item["id"], "caption": "Live!",
                                                    "postUrl": "https://www.instagram.com/reel/abc/"})
    assert res.status_code == 200
    assert res.json()["status"] == "Published" and res.json()["publishedAt"]
    assert client.get("/content").json()["counts"] == {"Draft": 0, "Scheduled": 0, "Published": 1}
    # a posted video can't be scheduled again
    res = client.post("/publish/schedule", json={"contentId": item["id"], "scheduledAt": _future()})
    assert res.status_code == 409


@pytest.mark.parametrize("when, code", [
    ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(), 422),   # in the past
    ((datetime.now() + timedelta(hours=5)).replace(tzinfo=None).isoformat(), 422),   # no time zone
])
def test_schedule_rejects_bad_times(client, when, code):
    """Schedule rejects bad times."""
    item = _draft(client)
    assert client.post("/publish/schedule", json={"contentId": item["id"], "scheduledAt": when}).status_code == code


def test_mark_posted_rejects_non_http_link(client):
    """Mark posted rejects non http link."""
    item = _draft(client)
    res = client.post("/publish/mark-posted", json={"contentId": item["id"], "postUrl": "javascript:alert(1)"})
    assert res.status_code == 422


def test_other_users_content_is_invisible(client):
    """Other users content is invisible."""
    item = _draft(client)
    other = client.make_user_client("other@example.com")
    assert other.get("/content").json()["history"] == []
    assert other.patch(f"/content/{item['id']}", json={"caption": "x"}).status_code == 404
    assert other.post("/publish/mark-posted", json={"contentId": item["id"]}).status_code == 404
    assert other.delete(f"/content/{item['id']}").status_code == 404
    assert client.delete(f"/content/{item['id']}").status_code == 204
    assert client.get("/content").json()["history"] == []


def test_content_needs_sign_in(make_user_client):
    """Content needs sign in."""
    from fastapi.testclient import TestClient
    import server
    make_user_client()   # installs the test database
    anon = TestClient(server.app)
    assert anon.get("/content").status_code == 401
    assert anon.post("/captions/generate", json={"topic": "x"}).status_code == 401


def test_new_creator_profile_then_dashboard_counts(client):
    """New creator profile then dashboard counts."""
    res = client.post("/onboarding/new-creator", json=NEW_CREATOR)
    assert res.status_code == 200, res.text
    profile = res.json()["profile"]
    assert profile["type"] == "new" and profile["handle"] == "@sarabakes" and profile["name"] == "Sara Khan"
    assert profile["niche"] == "Food & Cooking" and profile["analyzedVideos"] == 0
    assert "Quick desi recipes" in profile["rawProfile"]["recurring_topics"]

    _draft(client)
    again = client.get("/onboarding/profile").json()["profile"]   # no query params: details come from meta
    assert again["handle"] == "@sarabakes" and again["drafts"] == 1 and again["type"] == "new"
    assert client.get("/publish/account").json()["account"] == {
        "handle": "@sarabakes", "connected": False, "followers": None, "avatar": "SK"}


def test_new_creator_requires_fields(client):
    """New creator requires fields."""
    assert client.post("/onboarding/new-creator", json={**NEW_CREATOR, "niche": " "}).status_code == 422


def test_caption_falls_back_to_template_without_llm(client, monkeypatch):
    """Caption falls back to template without LLM."""
    from pipeline.local_llm import LocalLLMError

    def broken(*a, **k):
        raise LocalLLMError("ollama down")
    monkeypatch.setattr("pipeline.local_llm.chat_json", broken)
    res = client.post("/captions/generate", json={"topic": "Peshawar chapli kabab", "niche": "Food",
                                                  "script": [s["voiceover"] for s in PLAN["scenes"]]})
    assert res.status_code == 200
    body = res.json()
    assert body["source"] == "template"
    assert body["caption"].startswith("Bhatti Army pakher raghle!") and "#peshawar" in body["caption"]


def test_llm_caption_keeps_six_hashtags_and_rejects_empty():
    """LLM caption keeps six hashtags and rejects empty."""
    from pipeline.local_llm import LocalLLMError

    many = "Kabab ka asli raaz dekho!\nAap ka favourite kaun sa?\n" + " ".join(f"#t{i}" for i in range(10))
    caption = content.llm_caption("t", ["x"], "Food", chat=lambda *a, **k: {"caption": many})
    assert caption.count("#") == content.MAX_HASHTAGS and caption.startswith("Kabab ka asli raaz")
    with pytest.raises(LocalLLMError):
        content.llm_caption("t", [], "", chat=lambda *a, **k: {"caption": "#a"})


def test_trend_card_handles_unknown_views_and_outlier():
    """Trend card handles unknown views and outlier."""
    import server
    trend = {"topic": "Nihari", "trend_score": 0.71, "creator_fit": 0.6, "trend_type": "emerging",
             "data_summary": "5 creators, growing", "suggested_angle": "", "why_trending": "",
             "low_confidence": True, "growth_ratio": 1.8, "video_count": 6, "channel_count": 4,
             "evidence": [{"title": "Best nihari", "channel": "A", "views": None, "outlier": None, "url": ""},
                          {"title": "Nihari test", "channel": "B", "views": 12000, "outlier": 3.2,
                           "channel_median_views": 4000, "url": "https://youtu.be/x"}]}
    card = server._trend_to_frontend(trend, 0, "Food")
    assert card["trendScore"] == 71 and card["trendLabel"] == "Emerging" and card["growthRatio"] == 1.8
    assert card["signals"][1] == '"Best nihari" — A'
    assert card["signals"][2] == '"Nihari test" — B · 12,000 views (3.2× their usual) · https://youtu.be/x'
