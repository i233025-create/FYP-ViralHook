"""Prompt writer: the LLM's shot prompts pass through code-side checks (no real LLM)."""

import pytest

import pipeline.local_llm as local_llm
from pipeline.video import prompt_writer
from pipeline.video.prompt_writer import write_shot_prompts

TOPIC = "tell me about different types of balls in cricket and their usage"
SCENES = [
    {"segment": "HOOK", "clip_idea": "Red ball in focus", "caption": "", "voiceover": "red ball test cricket main"},
    {"segment": "CTA", "clip_idea": "Tag someone", "caption": "", "voiceover": "dost ko tag kro, comment karo"},
]
LONG = ("a red leather cricket ball with a raised white stitched seam spins slowly on a green grass "
        "pitch, stumps behind it, slow push in, bright stadium floodlights")


def fake_llm(monkeypatch, answer):
    """Replace the LLM with a fixed answer and record the prompts."""
    calls = []

    def chat_json(prompt, **kw):
        calls.append(prompt)
        return answer
    monkeypatch.setattr(local_llm, "chat_json", chat_json)
    return calls


def test_good_answer_is_used_and_look_appended(monkeypatch):
    """Good answer is used and look appended."""
    calls = fake_llm(monkeypatch, {"scenes": [
        {"scene": 1, "shots": [{"query": "red cricket ball", "prompt": LONG}]},
        {"scene": 2, "shots": [{"query": "cricket stadium crowd", "prompt": LONG.replace("spins", "rolls")}]},
    ]})
    look = ["dim moody lighting", "high contrast", "office or desk workspace"]
    out = write_shot_prompts(SCENES, [1, 1], topic=TOPIC, niche="Sports", look=look)
    assert out[0][0]["query"] == "red cricket ball"             # already on topic ("ball" ~ "balls")
    assert out[0][0]["prompt"].endswith("dim moody lighting, high contrast")
    assert "office" not in out[0][0]["prompt"]                  # real footage: topic picks the setting
    assert "Video topic: " + TOPIC in calls[0] and "Roman Urdu" in calls[0]


def test_banned_subject_or_short_prompt_falls_back_per_scene(monkeypatch):
    """Banned subject or short prompt falls back per scene."""
    fake_llm(monkeypatch, {"scenes": [
        {"scene": 1, "shots": [{"query": "red cricket ball", "prompt": LONG}]},
        {"scene": 2, "shots": [{"query": "phone comments", "prompt": "a hand holds a phone showing "
                                "comments under a cricket video, close up on the screen, warm light"}]},
    ]})
    out = write_shot_prompts(SCENES, [1, 1], topic=TOPIC)
    assert out[0] is not None and out[1] is None                # scene 2 → template


def test_too_few_shots_reuses_good_ones(monkeypatch):
    """Too few shots reuses good ones."""
    fake_llm(monkeypatch, {"scenes": [{"scene": 1, "shots": [{"query": "cricket ball", "prompt": LONG}]}]})
    out = write_shot_prompts(SCENES, [2, 1], topic=TOPIC)
    assert [s["query"] for s in out[0]] == ["cricket ball", "cricket ball close up"]
    assert out[0][1]["prompt"].startswith("close up shot, ")
    assert out[1] is None                                       # no shots at all for scene 2


def test_missing_topic_word_is_added(monkeypatch):
    """Missing topic word is added."""
    fake_llm(monkeypatch, {"scenes": [{"shots": [{"query": "red ball", "prompt": LONG.replace("cricket ", "")}]}]})
    out = write_shot_prompts(SCENES[:1], [1], topic=TOPIC)
    assert out[0][0]["prompt"].startswith("cricket scene: ")


def test_animated_creator_medium_leads(monkeypatch):
    """Animated creator medium leads."""
    calls = fake_llm(monkeypatch, {"scenes": [{"scene": 1, "shots": [{"query": "cricket ball", "prompt": LONG}]}]})
    look = ["3D animated render", "office or desk workspace"]
    out = write_shot_prompts(SCENES[:1], [1], topic=TOPIC, look=look)
    from pipeline.video.clip_gen import STYLISED_MEDIUM
    assert out[0][0]["prompt"].startswith(STYLISED_MEDIUM["3D animated render"])
    # the topic picks the setting; the measured one is only a hint to the LLM
    assert "office or desk workspace" not in out[0][0]["prompt"]
    assert "usual setting looks like 'office or desk workspace'" in calls[0]


def test_no_scenes_raises(monkeypatch):
    """No scenes raises."""
    fake_llm(monkeypatch, {"oops": 1})
    with pytest.raises(ValueError):
        write_shot_prompts(SCENES, [1, 1], topic=TOPIC)


def test_off_switch(monkeypatch):
    """Off switch."""
    monkeypatch.setenv("VIDEO_PROMPT_WRITER", "off")
    assert prompt_writer.prompt_writer_enabled() is False


def test_repeated_queries_get_made_distinct(monkeypatch):
    """Repeated queries get made distinct."""
    shots = [{"query": "cricket ball", "prompt": LONG},
             {"query": "cricket ball", "prompt": LONG.replace("red leather", "white leather")}]
    fake_llm(monkeypatch, {"scenes": [{"scene": 1, "shots": shots}]})
    out = write_shot_prompts(SCENES[:1], [2], topic=TOPIC)
    queries = [s["query"] for s in out[0]]
    assert queries[0] == "cricket ball" and queries[1] != "cricket ball"
    assert queries[1].startswith("cricket ball ")
