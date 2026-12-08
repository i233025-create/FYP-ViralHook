"""
One-scene edits of a finished render (video_agent.edit_video) and the
"swap visual" choices (visual_options). The agent tests need FFmpeg but no
model: a fake TTS writes tones, assets fall back to placeholders / fake gens.
"""

from pathlib import Path

import pytest

import pipeline.local_llm as local_llm
from pipeline.video import renderer
from pipeline.video.assets import AssetResolver
from pipeline.video.style_plan import GENERIC
from pipeline.video.visual_options import build_options, reshoot_plan, suggest_visuals

from .test_video_render import FakeTTS

needs_ffmpeg = pytest.mark.skipif(not renderer.ffmpeg_available(), reason="ffmpeg not installed")


class FakeImageGen:
    """Image model stand-in that records its seeds."""

    def __init__(self):
        self.seeds = []

    def generate(self, prompt, out_path, seed=0):
        from PIL import Image
        self.seeds.append(seed)
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 112), (seed % 255, 80, 120)).save(out_path)
        return Path(out_path)


def resolver(tmp_path, image_gen=None):
    """An asset resolver without network access."""
    return AssetResolver(tmp_path / "cache", pexels_key="", use_image_gen=image_gen is not None,
                         image_gen=image_gen, image_candidates=1, use_clip_gen=False)


@pytest.fixture
def rendered(tmp_path, sample_production_plan):
    """A finished fake render to edit."""
    from pipeline.agents.video_agent import generate_video

    plan = {**sample_production_plan, "scenes": sample_production_plan["scenes"][:2]}
    result = generate_video(plan, {}, mode="generic", out_dir=tmp_path / "v1", tts=FakeTTS(0.3),
                            resolver=resolver(tmp_path), use_llm=False, run_evaluation=False, creator=None)
    return result


def edit(tmp_path, rendered, change, name="v2", image_gen=None, tts=None):
    """Apply one scene change to the render."""
    from pipeline.agents.video_agent import edit_video
    return edit_video(Path(rendered["timeline_path"]).parent, change, {}, out_dir=tmp_path / name,
                      tts=tts or FakeTTS(0.3), resolver=resolver(tmp_path, image_gen), use_llm=False,
                      run_evaluation=False)


@needs_ffmpeg
def test_swap_still_regenerates_only_that_scene(tmp_path, rendered):
    """Swap still regenerates only that scene."""
    gen = FakeImageGen()
    before = rendered["timeline"]
    out = edit(tmp_path, rendered, {"scene": 0, "kind": "swap", "option": "still"}, image_gen=gen)
    after = out["timeline"]
    assert Path(out["video_path"]).exists()
    assert all(sh.asset.source == "sdxl" for sh in after.scenes[0].shots)
    assert [sh.asset.path for sh in after.scenes[1].shots] == [sh.asset.path for sh in before.scenes[1].shots]
    assert after.duration == pytest.approx(before.duration)


@needs_ffmpeg
def test_another_take_uses_new_seeds(tmp_path, rendered):
    """Another take uses new seeds."""
    gen = FakeImageGen()
    first = edit(tmp_path, rendered, {"scene": 0, "kind": "swap", "option": "still"}, "a", image_gen=gen)
    seeds = list(gen.seeds)
    again = edit(tmp_path, first, {"scene": 0, "kind": "swap", "option": "another_take"}, "b", image_gen=gen)
    assert all(sh.take == 1 for sh in again["timeline"].scenes[0].shots)
    assert gen.seeds[len(seeds):] and not set(gen.seeds[len(seeds):]) & set(seeds)


@needs_ffmpeg
def test_close_up_reframes_queries(tmp_path, rendered):
    """Close up reframes queries."""
    out = edit(tmp_path, rendered, {"scene": 1, "kind": "swap", "option": "close_up"})
    assert all(sh.query.endswith(" close up") for sh in out["timeline"].scenes[1].shots)
    out2 = edit(tmp_path, out, {"scene": 1, "kind": "swap", "option": "wide"}, "v3")
    q = out2["timeline"].scenes[1].shots[0].query
    assert q.endswith(" wide shot") and "close up" not in q        # framing replaced, not stacked


@needs_ffmpeg
def test_custom_description_replans_the_scene(tmp_path, rendered):
    """Custom description replans the scene."""
    out = edit(tmp_path, rendered, {"scene": 0, "kind": "swap", "option": "custom",
                                    "description": "sunrise over mountain lake"})
    sc = out["timeline"].scenes[0]
    assert sc.clip_idea == "sunrise over mountain lake"
    assert any("sunrise" in sh.query or "mountain" in sh.query for sh in sc.shots)


@needs_ffmpeg
def test_new_voiceover_moves_later_scenes(tmp_path, rendered):
    """New voiceover moves later scenes."""
    before = rendered["timeline"]
    longer = before.scenes[0].voiceover + " and a few more words at the end"
    out = edit(tmp_path, rendered, {"scene": 0, "kind": "text", "voiceover": longer, "caption": "NEW"})
    after = out["timeline"]
    a0, a1, b1 = after.scenes[0], after.scenes[1], before.scenes[1]
    assert a0.voiceover == longer and a0.caption == "NEW"
    assert a0.end > before.scenes[0].end and a1.start == a0.end
    delta = a1.start - b1.start
    assert [round(s.start - delta, 3) for s in a1.shots] == [s.start for s in b1.shots]
    assert a0.shots[0].start == 0 and a0.shots[-1].end == a0.end          # shots fill the new length
    assert a1.voice.path == b1.voice.path                                 # only scene 1's voice is new


@needs_ffmpeg
def test_bad_edits_raise(tmp_path, rendered):
    """Bad edits raise."""
    with pytest.raises(ValueError):
        edit(tmp_path, rendered, {"scene": 9, "kind": "swap", "option": "still"})
    with pytest.raises(ValueError):
        edit(tmp_path, rendered, {"scene": 0, "kind": "swap", "option": "custom", "description": " "})
    with pytest.raises(ValueError):
        edit(tmp_path, rendered, {"scene": 0, "kind": "dance"})


# ── visual_options ────────────────────────────────────────────────────────────

SCENE = {"clip_idea": "Red ball in focus", "voiceover": "red ball test cricket main",
         "shots": [{"query": "red cricket ball seam", "image_prompt": "red cricket ball", "video_prompt": "a red ball"}]}


def test_options_are_generic_and_name_the_subject(monkeypatch):
    """Options are generic and name the subject."""
    monkeypatch.delenv("PEXELS_API_KEY", raising=False)
    monkeypatch.delenv("PIXABAY_API_KEY", raising=False)
    opts = build_options(SCENE, {"visual_look": ["dim moody lighting"]}, "personalised")
    ids = [o["id"] for o in opts]
    assert ids == ["another_take", "close_up", "wide", "slow_motion", "stock", "ai_clip", "still", "my_style"]
    assert "red cricket ball" in opts[1]["hint"]
    stock = opts[4]
    assert stock["available"] is False and "key" in stock["reason"]
    assert "my_style" not in [o["id"] for o in build_options(SCENE, GENERIC.model_dump(), "generic")]


def test_reshoot_plan_sources_and_takes():
    """Reshoot plan sources and takes."""
    shots = SCENE["shots"]
    assert reshoot_plan("stock", shots)[0]["prefer"] == "stock"
    assert reshoot_plan("still", shots)[0]["prefer"] == "image"
    assert reshoot_plan("another_take", [{**shots[0], "take": 2}])[0]["take"] == 3
    slow = reshoot_plan("slow_motion", shots)[0]
    assert slow["video_prompt"].startswith("dramatic slow motion, ") and slow["prefer"] == "clip"
    styled = reshoot_plan("my_style", shots, ["blue neon accent lights"])[0]
    assert "blue neon accent lights" in styled["video_prompt"]
    with pytest.raises(ValueError):
        reshoot_plan("custom", shots)


def test_suggestions_are_filtered_and_optional(monkeypatch):
    """Suggestions are filtered and optional."""
    monkeypatch.setattr(local_llm, "chat_json", lambda prompt, **kw: {"ideas": [
        "Bowler releases a red cricket ball under floodlights", "Red ball in focus",
        "bowler releases a red cricket ball under floodlights", "ok", "Wicket keeper gloves catch a white ball"]})
    ideas = suggest_visuals(SCENE, topic="cricket balls")
    assert ideas == ["Bowler releases a red cricket ball under floodlights",
                     "Wicket keeper gloves catch a white ball"]

    def down(prompt, **kw):
        raise RuntimeError("ollama down")
    monkeypatch.setattr(local_llm, "chat_json", down)
    assert suggest_visuals(SCENE) == []
