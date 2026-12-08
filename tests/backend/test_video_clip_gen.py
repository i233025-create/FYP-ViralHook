"""
Tests for LTX-Video clip generation in the asset chain (clip_gen.py, E5) and
the server's video-venv subprocess render. No model is loaded: a fake clip
generator writes a tiny MP4 (or nothing), and the subprocess is a stub script.
"""

import json
import sys
import time
from pathlib import Path

import pytest

from pipeline.video import clip_gen, renderer
from pipeline.video.assets import AssetResolver
from pipeline.video.clip_gen import frames_for, video_prompt

needs_ffmpeg = pytest.mark.skipif(not renderer.ffmpeg_available(), reason="ffmpeg not installed")


class FakeClipGen:
    """Stands in for the video model; can fail a few times first."""

    upscale = False

    def __init__(self, fail_times=0):
        self.fail_times = fail_times
        self.calls = []
        self.unloaded = 0

    def generate(self, prompt, seconds, out_path, seed=0):
        self.calls.append((prompt, seconds))
        if len(self.calls) <= self.fail_times:
            raise RuntimeError("CUDA out of memory")
        Path(out_path).parent.mkdir(parents=True, exist_ok=True)
        Path(out_path).write_bytes(b"mp4")
        return Path(out_path)

    def unload(self):
        self.unloaded += 1


class FakeImageGen:
    """Stands in for the image model."""

    def generate(self, prompt, path, seed=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"png")


def _resolver(tmp_path, gen, **kwargs):
    """An asset resolver with fake models."""
    r = AssetResolver(tmp_path, pexels_key="", clip_gen=gen, use_clip_gen=True,
                      image_gen=FakeImageGen(), use_image_gen=True, image_candidates=1, **kwargs)
    r._scorer_failed = True          # no CLIP in tests: assets stay unranked
    return r


# ── clip_gen helpers ──────────────────────────────────────────────────────────

def test_frames_for_is_8k_plus_1_and_covers_the_shot():
    """Frames for is 8k plus 1 and covers the shot."""
    for seconds in (0.1, 1.0, 1.84, 3.0, 5.2):
        n = frames_for(seconds)
        assert (n - 1) % 8 == 0
        assert n >= min(clip_gen.MAX_FRAMES, seconds * clip_gen.FPS)


def test_frames_for_caps_long_shots():
    """Frames for caps long shots."""
    assert frames_for(60) == clip_gen.MAX_FRAMES


def test_video_prompt_steers_people_to_silhouettes():
    """Video prompt steers people to silhouettes."""
    with_people = video_prompt("man running at dawn", ["road", "mist"], ["dark moody"], people=True)
    assert with_people.startswith("man running at dawn")
    assert "dark moody" in with_people and "road mist" in with_people
    assert clip_gen.PEOPLE_HINT in with_people
    assert clip_gen.PEOPLE_HINT not in video_prompt("ocean waves", people=False)


def test_video_prompt_keeps_creator_lighting_but_not_their_setting():
    """Video prompt keeps creator lighting but not their setting."""
    prompt = video_prompt("cliff above clouds", ["sunrise"],
                          ["photorealistic photo", "dim moody lighting", "office or desk workspace"])
    assert "dim moody lighting" in prompt
    assert "office" not in prompt and "photorealistic photo" not in prompt


def test_video_prompt_never_asks_for_a_phone():
    """Video prompt never asks for a phone."""
    assert "phone" not in video_prompt("city at night", ["neon"], ["dim moody lighting"])


def test_video_prompt_animated_creator_leads_with_medium():
    """Video prompt animated creator leads with medium."""
    look = ["dark moody low-key lighting, dark background, night", "3D animated render",
            "high contrast", "office or desk workspace"]
    prompt = video_prompt("character shrugging", ["shrug"], look, people=True)
    assert prompt.startswith(clip_gen.STYLISED_MEDIUM["3D animated render"])
    assert "character shrugging" in prompt and "office or desk workspace" in prompt
    assert "realistic" not in prompt and clip_gen.PEOPLE_HINT not in prompt
    assert "3D animated render" not in prompt          # replaced by the fuller wording


def test_clip_gen_off_switch(monkeypatch):
    """Clip generation off switch."""
    monkeypatch.setenv("VIDEO_CLIP_GEN", "off")
    assert clip_gen.clip_gen_enabled() is False


def test_clip_gen_auto_needs_diffusers_and_cuda(monkeypatch):
    """Clip generation auto needs diffusers and cuda."""
    monkeypatch.setenv("VIDEO_CLIP_GEN", "auto")
    monkeypatch.setattr(clip_gen, "_available", lambda: False)
    assert clip_gen.clip_gen_enabled() is False
    monkeypatch.setattr(clip_gen, "_available", lambda: True)
    assert clip_gen.clip_gen_enabled() is True


# ── Asset chain ───────────────────────────────────────────────────────────────

def test_generated_clip_comes_before_sdxl(tmp_path):
    """Generated clip comes before SDXL."""
    gen = FakeClipGen()
    asset = _resolver(tmp_path, gen).resolve("sunrise", "sdxl prompt", video_prompt="video prompt", seconds=2.0)
    assert asset.source == "ltx" and asset.kind == "video"
    assert Path(asset.path).exists() and Path(asset.path).parent.name == "ltx"
    assert gen.calls == [("video prompt", 2.0)]


def test_same_prompt_and_length_reuses_cached_clip(tmp_path):
    """Same prompt and length reuses cached clip."""
    gen = FakeClipGen()
    r = _resolver(tmp_path, gen)
    first = r.resolve("sunrise", "p", video_prompt="video prompt", seconds=2.0)
    second = r.resolve("sunrise", "p", video_prompt="video prompt", seconds=2.0)
    assert first.path == second.path and len(gen.calls) == 1


def test_no_video_prompt_keeps_sdxl(tmp_path):
    """No video prompt keeps SDXL."""
    gen = FakeClipGen()
    assert _resolver(tmp_path, gen).resolve("sunrise", "sdxl prompt").source == "sdxl"
    assert gen.calls == []


def test_clip_gen_retries_once_after_freeing_gpu(tmp_path, monkeypatch):
    """Clip generation retries once after freeing gpu."""
    gen = FakeClipGen(fail_times=1)
    r = _resolver(tmp_path, gen)
    freed = []
    monkeypatch.setattr(r, "_free_gpu", lambda: freed.append(True))
    assert r.resolve("q", "p", video_prompt="v", seconds=1.5).source == "ltx"
    assert freed == [True] and r.use_clip_gen is True


def test_clip_gen_falls_back_to_stills_after_second_failure(tmp_path, monkeypatch):
    """Clip generation falls back to stills after second failure."""
    gen = FakeClipGen(fail_times=99)
    r = _resolver(tmp_path, gen)
    monkeypatch.setattr(r, "_free_gpu", lambda: None)
    assert r.resolve("q", "p", video_prompt="v", seconds=1.5).source == "sdxl"
    assert r.use_clip_gen is False and gen.unloaded == 1
    assert r.resolve("q2", "p2", video_prompt="v2", seconds=1.5).source == "sdxl"   # not retried
    assert len(gen.calls) == 2


def test_release_unloads_the_video_model(tmp_path):
    """Release unloads the video model."""
    gen = FakeClipGen()
    r = _resolver(tmp_path, gen)
    r.release()
    assert gen.unloaded == 1


@needs_ffmpeg
def test_end_to_end_with_generated_clips(tmp_path, sample_production_plan):
    """Video agent: clips on → shots get video prompts and render as moving video."""
    import subprocess

    from pipeline.agents.video_agent import generate_video
    from tests.backend.test_video_render import FakeTTS

    class TestPatternClips(FakeClipGen):
        def generate(self, prompt, seconds, out_path, seed=0):
            self.calls.append((prompt, seconds))
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                            f"testsrc=size=480x832:rate=24:duration={seconds:.2f}", "-pix_fmt", "yuv420p",
                            str(out_path)], check=True)
            return Path(out_path)

    gen = TestPatternClips()
    plan = {**sample_production_plan, "scenes": sample_production_plan["scenes"][:2]}
    result = generate_video(plan, {}, out_dir=tmp_path, tts=FakeTTS(0.3),
                            resolver=_resolver(tmp_path / "cache", gen),
                            use_llm=False, run_evaluation=False, creator=None)
    shots = [sh for sc in result["timeline"].scenes for sh in sc.shots]
    assert shots and all(sh.asset.source == "ltx" for sh in shots)
    assert all(sh.video_prompt and clip_gen.PEOPLE_HINT in sh.video_prompt for sh in shots)
    assert len(gen.calls) == len(shots)
    assert Path(result["video_path"]).stat().st_size > 0


# ── Server: render in the video venv as a subprocess ─────────────────────────

STUB_AGENT = '''
import json, sys
from pathlib import Path
job = json.loads(Path(sys.argv[sys.argv.index("--job") + 1]).read_text())
print("[VideoAgent] 2/7 Generating voiceover scene 1/1", flush=True)
print("[VideoAgent] 4/7 Fetching visual assets shot 1/1: sunrise", flush=True)
out = Path(job["out_dir"])
(out / "final.mp4").write_bytes(b"mp4")
timeline = {"job_id": job["job_id"], "style": json.loads(Path(STYLE_PATH).read_text()), "scenes": []}
(out / "timeline.json").write_text(json.dumps(timeline))
(out / "result.json").write_text(json.dumps({
    "job_id": job["job_id"], "mode": job["mode"], "video_path": str(out / "final.mp4"),
    "timeline_path": str(out / "timeline.json"), "evaluation": {"ok": True}, "seconds": 1.0}))
'''


@pytest.fixture
def subprocess_client(monkeypatch, tmp_path, make_user_client):
    """A signed-in user whose renders use a fake video subprocess."""
    import server
    from pipeline.video.style_plan import GENERIC

    # A fake "python" that ignores "-u -m pipeline.agents.video_agent" and runs the stub
    style = tmp_path / "style.json"
    style.write_text(GENERIC.model_dump_json())
    stub = tmp_path / "stub_agent.py"
    stub.write_text(STUB_AGENT.replace("STYLE_PATH", repr(str(style))))
    python = tmp_path / "python"
    python.write_text(f"#!/bin/sh\nexec {sys.executable} {stub} \"$@\"\n")
    python.chmod(0o755)
    monkeypatch.setattr(server, "VIDEO_PYTHON", str(python))
    return make_user_client("sub@example.com")


@pytest.mark.skipif(sys.platform == "win32", reason="shell stub")
def test_render_runs_in_video_python_subprocess(subprocess_client, sample_production_plan):
    """Render runs in video python subprocess."""
    job_id = subprocess_client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"]
    for _ in range(200):
        job = subprocess_client.get(f"/video/status/{job_id}").json()
        if job["status"] in ("done", "error"):
            break
        time.sleep(0.05)
    assert job["status"] == "done", job.get("error")
    assert job["evaluation"] == {"ok": True} and job["videoUrl"] == f"/video/file/{job_id}"
    assert subprocess_client.get(job["videoUrl"]).content == b"mp4"


def test_wan_frames_are_4k_plus_1_between_2_and_5_seconds():
    """Wan frames are 4k plus 1 between 2 and 5 seconds."""
    for seconds in (0.5, 2.0, 2.7, 3.3, 4.9):
        n = clip_gen.wan_frames(seconds)
        assert (n - 1) % 4 == 0 and n >= seconds * clip_gen.WAN_FPS
        assert clip_gen.WAN_MIN_FRAMES <= n <= clip_gen.WAN_MAX_FRAMES
    assert clip_gen.wan_frames(30) == clip_gen.WAN_MAX_FRAMES


def test_clip_model_switch(monkeypatch):
    """Clip model switch."""
    monkeypatch.delenv("VIDEO_CLIP_MODEL", raising=False)
    assert isinstance(clip_gen.make_clip_gen(), clip_gen.LTXClipGen)
    monkeypatch.setenv("VIDEO_CLIP_MODEL", "wan14")
    gen = clip_gen.make_clip_gen()
    assert isinstance(gen, clip_gen.WanClipGen) and gen.name == "wan14q4" and not gen.upscale


def test_wan_prompt_not_prepared_is_encoded_on_demand(monkeypatch, tmp_path):
    """Wan prompt not prepared is encoded on demand."""
    import types

    pytest.importorskip("diffusers")    # export_to_video; only in the video venv
    import torch
    gen = clip_gen.WanClipGen()
    encoded = []
    monkeypatch.setattr(gen, "prepare", lambda ps: (encoded.extend(ps), gen._embeds.update({p: torch.zeros(1, 2, 2) for p in ps})))
    calls = {}

    def pipe(**kw):
        calls.update(kw)
        return types.SimpleNamespace(frames=[[__import__("numpy").zeros((8, 8, 3), "uint8")] * kw["num_frames"]])
    monkeypatch.setattr(gen, "_load", lambda: pipe)
    monkeypatch.setattr(torch.Tensor, "cuda", lambda self: self)
    out = gen.generate("a cricket ball", 2.5, tmp_path / "c.mp4", seed=3)
    assert out.exists() and encoded == ["a cricket ball"]
    assert calls["num_frames"] == clip_gen.wan_frames(2.5) and calls["num_inference_steps"] == clip_gen.WAN_STEPS
