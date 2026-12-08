"""
Creator profile from ALL videos, with counts made in code
(module1_style_extraction/profile_stats.py + creator_profiler.py).

The case these tests protect: 10 videos, mostly makeup reviews, one about
eyeshadow palettes. The old profile (top-3 retrieval, LLM counting) made
"eyeshadow palettes" the niche and called a reviewer "Educational".
No LLM or embedding model: both are faked.
"""

import pytest

from module1_style_extraction import creator_profiler, profile_stats as ps
from module1_style_extraction.video_profiler import _clean_profile


def video(topic, tags, fmt="Review / Recommendations", tone="Enthusiastic", hook="Curiosity Gap"):
    """One fake video profile."""
    return {"topic": topic, "topic_tags": tags, "content_format": fmt, "tone": tone, "hook_type": hook,
            "pacing": "Moderate", "structure": "Hook → Demo → Verdict", "hook_text": "...",
            "transcript_summary": "..."}


RABIKA = [
    video("5 minute makeup", ["affordable makeup", "quick makeup"], fmt="Tutorial / How-to"),
    video("10 affordable products", ["affordable makeup"]),
    video("eyeshadow collection", ["eyeshadow palettes"], fmt="Collection / Haul"),
    video("acne face wash", ["skincare", "acne"], tone="Honest / Critical"),
    video("best affordable makeup", ["affordable makeup", "makeup products"]),
    video("pakistani makeup", ["pakistani makeup brands", "affordable makeup"]),
    video("sunscreen", ["skincare", "sunscreen"], tone="Honest / Critical"),
    video("bridal makeup", ["bridal makeup"], fmt="Tutorial / How-to"),
    video("exposing brands", ["pakistani makeup brands"], tone="Honest / Critical"),
    video("grwm university", ["get ready with me"], fmt="Routine / GRWM", tone="Humorous", hook="Contrarian"),
]


def fake_embed(texts):
    """Tags sharing a word with 'makeup' / 'skin' land together; everything else is apart."""
    vecs = []
    for i, t in enumerate(texts):
        if "pakistani" in t:
            vecs.append([0, 0, 1] + [0] * len(texts))
        elif "makeup" in t and "bridal" not in t:
            vecs.append([1, 0, 0] + [0] * len(texts))
        elif t in ("skincare", "sunscreen", "acne"):
            vecs.append([0, 1, 0] + [0] * len(texts))
        else:
            vecs.append([0, 0, 0] + [1 if j == i else 0 for j in range(len(texts))])
    return vecs


def test_one_video_topic_is_not_recurring():
    """One video topic is not recurring."""
    stats = ps.compute_stats(RABIKA, embed=fake_embed)
    recurring = {t["topic"]: t["videos"] for t in stats["recurring"]}
    assert recurring["Affordable makeup"] == 4          # 4 videos, not 4 tags
    assert recurring["Skincare"] == 2
    assert "Eyeshadow palettes" not in recurring
    assert any(t["topic"] == "Eyeshadow palettes" and t["videos"] == 1 for t in stats["topics"])


def test_counts_go_into_the_profile_not_the_llm_guess():
    """Counts go into the profile not the LLM guess."""
    stats = ps.compute_stats(RABIKA, embed=fake_embed)
    llm = {"creator_niche": "Eyeshadow palettes", "dominant_tone": "Educational",
           "signature_hooks": ["Statistic"], "recurring_topics": ["Eyeshadow palettes"]}
    out = ps.apply_stats(llm, stats)
    assert out["content_format"] == "Review / Recommendations"               # 6/10
    assert out["dominant_tone"] == "Enthusiastic and Honest / Critical"      # 6/10 and 3/10
    assert out["signature_hooks"] == ["Curiosity Gap"]                       # Contrarian is 1/10
    assert out["recurring_topics"][0] == "Affordable makeup"
    assert "Eyeshadow palettes" not in out["recurring_topics"]
    assert out["videos_analyzed"] == 10
    assert {"name": "Review / Recommendations", "videos": 6} in out["counts"]["formats"]


def test_stats_text_flags_single_video_topics():
    """Stats text flags single video topics."""
    text = ps.stats_text(ps.compute_stats(RABIKA, embed=fake_embed))
    assert "Content format: Review / Recommendations 6/10" in text
    assert "ONE video only" in text and "Eyeshadow palettes" in text


def test_small_creators_count_single_topics():
    """Small creators count single topics."""
    stats = ps.compute_stats(RABIKA[:2], embed=None)
    assert stats["min_support"] == 1 and stats["recurring"]


@pytest.mark.parametrize("value, expected", [
    ("review", "Review / Recommendations"),
    ("Product Review", "Review / Recommendations"),
    ("GRWM", "Routine / GRWM"),
    ("tutorial", "Tutorial / How-to"),
    ("something new", "Other"),
    ("", "Other"),
])
def test_format_answers_snap_to_the_list(value, expected):
    """Format answers snap to the list."""
    assert ps.normalise_choice(value, ps.FORMATS, "Other") == expected


def test_clean_profile_lists_and_choices():
    """Clean profile lists and choices."""
    p = _clean_profile({"topic": "Sunscreen", "topic_tags": "skincare", "key_phrases": "spf",
                        "content_format": "review", "tone": "honest", "hook_type": "question",
                        "pacing": "fast"})
    assert p["topic_tags"] == ["skincare"] and p["key_phrases"] == ["spf"]
    assert (p["content_format"], p["tone"], p["hook_type"], p["pacing"]) == \
        ("Review / Recommendations", "Honest / Critical", "Question", "Fast-paced")
    assert _clean_profile({"topic": "Nihari"})["topic_tags"] == ["Nihari"]


def test_captions_csv_matches_renamed_uploads(tmp_path):
    """Captions CSV matches renamed uploads."""
    (tmp_path / "captions.csv").write_text(
        'file,caption\n10 affordable makeup.mp4,"10 affordable makeup products\nworth your money"\n'
        "Best sunscreen.mp4,My holy grail sunscreen\n", encoding="utf-8")
    captions = ps.load_captions(tmp_path)
    assert ps.video_title("/x/02_10_affordable_makeup.mp4", captions) == \
        "10 affordable makeup products worth your money"
    assert ps.video_title("/x/07_Best_sunscreen.mp4", captions) == "My holy grail sunscreen"
    assert ps.video_title("/x/03_All_my_eyeshadow_palattes.mp4", captions) == "All my eyeshadow palattes"
    assert ps.load_captions(tmp_path / "missing") == {}


def test_build_creator_profile_sees_every_video(monkeypatch):
    """Build creator profile sees every video."""
    seen = {}

    class Chain:
        def invoke(self, values):
            seen.update(values)
            return {"creator_niche": "Affordable makeup & skincare reviews", "typical_structure": "Hook → Verdict",
                    "target_audience": "Pakistani makeup buyers", "content_style_summary": "Honest reviews.",
                    "visual_style_suggestions": "Close-up swatches"}
    profiles = [dict(p, title=f"title {i}") for i, p in enumerate(RABIKA)]
    out = creator_profiler.build_creator_profile(Chain(), profiles, embed=fake_embed)
    assert seen["context"].count("--- VIDEO") == 10 and "title 9" in seen["context"]
    assert "Recurring topics" in seen["stats"]
    assert out["visual_style_suggestions"] == ["Close-up swatches"]
    assert out["content_format"] == "Review / Recommendations" and out["videos_analyzed"] == 10


def test_build_creator_profile_without_profiles_fails():
    """Build creator profile without profiles fails."""
    with pytest.raises(RuntimeError):
        creator_profiler.build_creator_profile(None, [{"topic": "Unknown (empty transcript)"}])


# ── Reels with no speech (music + on-screen text) ─────────────────────────────
# Tech Wisdom's meme reels came back from Whisper as "Thanks for watching!" / "I";
# with only a file-name title ("3", "9") the LLM invented "Daily skincare routine".

@pytest.mark.parametrize("text", ["Thanks for watching!", "I", "", "  ", "Thank you. Thank you.",
                                  "Subtitles by the Amara.org community", "you you"])
def test_asr_noise_catches_whisper_silence(text):
    """Asr noise catches whisper silence."""
    assert ps.asr_noise(text)


@pytest.mark.parametrize("text", [
    "Don't write good code. If your code is too clean, you're making yourself replaceable.",
    "Thanks for watching my review of the new iPhone, it is great",
    "GitHub copilot is crazy.",
])
def test_asr_noise_keeps_real_speech(text):
    """Asr noise keeps real speech."""
    assert not ps.asr_noise(text)


@pytest.mark.parametrize("title, expected", [
    ("Vibe coders trying to secure their apps #vibecoding", True),
    ("Be yourself A Bhattis Original", True),
    ("3", False), ("10", False), ("", False), ("ig DZ1etjBPvoN", False),
])
def test_informative_title(title, expected):
    """Informative title."""
    assert ps.informative_title(title) is expected


def test_no_speech_and_no_caption_gets_placeholder_not_an_llm_guess():
    """No speech and no caption gets placeholder not an LLM guess."""
    from module1_style_extraction.video_profiler import extract_video_profile

    class NeverCalled:
        def invoke(self, value):
            raise AssertionError("LLM must not guess a topic from nothing")

    profile = extract_video_profile(NeverCalled(), "", "09_9.mp4", title="9")
    assert profile["topic"] == "Unknown (empty transcript)"


def test_no_speech_but_caption_is_profiled_from_the_caption():
    """No speech but caption is profiled from the caption."""
    from module1_style_extraction.video_profiler import extract_video_profile

    seen = {}

    class Chain:
        def invoke(self, value):
            seen.update(value)
            return {"topic": "vibe coding security", "hook_text": "", "hook_type": "Bold Claim",
                    "structure": "Hook", "tone": "Humorous", "pacing": "Fast", "key_phrases": [],
                    "transcript_summary": "meme"}

    profile = extract_video_profile(Chain(), "", "09_9.mp4", title="Vibe coders trying to secure their apps")
    assert profile["topic"] == "vibe coding security"
    assert seen["transcript"] == "(no speech recognised)"
