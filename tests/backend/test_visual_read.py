"""Module 1 visual read: on-screen text (OCR) + scene descriptions feed the profile."""
import subprocess

import pytest

from module1_style_extraction import visual_read as vr
from module1_style_extraction.video_profiler import extract_video_profile
from module1_style_extraction.creator_profiler import format_profiles


def test_merge_lines_merges_ocr_variants_and_drops_handles():
    """Merge lines merges OCR variants and drops handles."""
    readings = [
        [("Vibecoders implementing", 0.95), ("@techwisdom", 0.99)],
        [("Vibe coders implementing", 0.9), ("the best security vs", 0.85), ("ok", 0.99)],
        [("blurry junk", 0.3), ("www.site.com", 0.9)],
    ]
    assert vr.merge_lines(readings) == ["Vibe coders implementing", "the best security vs"]


def test_pick_keyframes_returns_distinct_frames_in_time_order(tmp_path):
    """Pick keyframes returns distinct frames in time order."""
    from PIL import Image
    frames = []
    for i, shade in enumerate([0, 0, 0, 255, 255, 128]):
        f = tmp_path / f"f{i:03d}.jpg"
        Image.new("L", (64, 64), shade).save(f)
        frames.append(f)
    picked = vr.pick_keyframes(frames, 3)
    assert picked == sorted(picked)
    assert {Image.open(f).getpixel((0, 0)) // 60 for f in picked} == {0, 4, 2}


def test_prompt_text():
    """Prompt text."""
    text, shown = vr.prompt_text({"on_screen_text": ["POV: light mode"], "scenes": ["A desk"],
                                  "people": "acting / skit", "setting": "home office", "visual_style": ""})
    assert text == "- POV: light mode"
    assert "Frame 1: A desk" in shown and "People on screen: acting / skit" in shown
    assert vr.prompt_text(None) == ("", "")


def test_describe_scenes_survives_ollama_down(monkeypatch, tmp_path):
    """Describe scenes survives Ollama down."""
    from PIL import Image
    f = tmp_path / "a.jpg"
    Image.new("RGB", (8, 8)).save(f)
    monkeypatch.setenv("OLLAMA_HOST", "http://127.0.0.1:9")
    assert vr.describe_scenes([f]) == {}


def test_read_video_reads_text_from_a_real_clip(tmp_path, monkeypatch):
    """Read video reads text from a real clip."""
    pytest.importorskip("rapidocr_onnxruntime")
    video = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=white:s=720x1280:d=3",
                    "-vf", "drawtext=text='POV frontend gets a response':fontsize=48:x=60:y=600:fontcolor=black",
                    str(video)], check=True)
    monkeypatch.setattr(vr, "describe_scenes", lambda frames, model=None: {"scenes": ["white"], "people": "no people"})
    out = vr.read_video(video, ocr_frames=3, keyframes=2)
    assert out["frames_read"] == 3 and out["people"] == "no people"
    assert any("frontend" in line.lower() for line in out["on_screen_text"])


class _Chain:
    """Fake LLM chain that records its input."""

    def __init__(self):
        self.seen = {}

    def invoke(self, value):
        self.seen.update(value)
        return {"topic": "frontend vs backend meme", "topic_tags": ["tech"], "hook_text": "", "hook_type": "Bold Claim",
                "structure": "Hook", "tone": "Humorous", "pacing": "Fast-paced", "key_phrases": [],
                "transcript_summary": "meme"}


def test_silent_video_is_profiled_from_screen_text_and_keeps_it():
    """Silent video is profiled from screen text and keeps it."""
    chain = _Chain()
    visual = {"on_screen_text": ["POV: Frontend gets a response from Backend", "200 OK"],
              "scenes": ["Man at desk looks shocked"], "people": "acting / skit", "setting": "home office"}
    profile = extract_video_profile(chain, "", "03_3.mp4", title="3", visual=visual)
    assert profile["topic"] == "frontend vs backend meme"
    assert "Frontend gets a response" in chain.seen["on_screen_text"]
    assert "Man at desk" in chain.seen["scenes"]
    assert profile["visual"] == visual


def test_speech_video_still_gets_visual_context():
    """Speech video still gets visual context."""
    chain = _Chain()
    extract_video_profile(chain, "Today I will show you my coding setup", "01.mp4", title="1", visual={})
    assert chain.seen["on_screen_text"] == "(none found)"
    assert chain.seen["scenes"] == "(not available)"


def test_creator_synthesis_sees_what_is_shown():
    """Creator synthesis sees what is shown."""
    text = format_profiles([{"topic": "t", "visual": {"people": "acting / skit", "setting": "home office desk",
                                                      "on_screen_text": ["POV: light mode"]}}])
    assert "Shown: people: acting / skit; setting: home office desk; on-screen text: POV: light mode" in text
    assert "Shown" not in format_profiles([{"topic": "t"}])
