"""Uploading videos to an existing profile: add to it, or replace it."""

import json

import pytest

import server
from backend.workspace import workspace_for
from module1_style_extraction.profile_stats import load_captions


@pytest.fixture
def creator(make_user_client, monkeypatch):
    """A user with a two-video profile; profile jobs are recorded, not run."""
    client = make_user_client("creator@example.com")
    ws = workspace_for(client.user_id).ensure()
    ws.creator.input_videos.mkdir()
    (ws.creator.input_videos / "01_a.mp4").write_bytes(b"video a")
    (ws.creator.input_videos / "07_b.mp4").write_bytes(b"video b")
    (ws.creator.input_videos / "captions.csv").write_text("file,caption\na.mp4,Old caption\n")
    ws.creator.text_profile.write_text('{"old": true}')
    client.ws, client.jobs = ws, []
    monkeypatch.setattr(server, "_profile_jobs", {})
    monkeypatch.setattr(server._video_executor, "submit", lambda fn, *args: client.jobs.append(args))
    return client


def _upload(client, mode, *files):
    """Upload (name, content) files with a mode."""
    return client.post("/onboarding/upload", data={"mode": mode, "handle": "x", "niche": "Tech"},
                       files=[("files", (name, data, "video/mp4")) for name, data in files])


def _names(folder):
    """Video file names in a folder."""
    return sorted(p.name for p in folder.glob("*.mp4"))


def test_add_keeps_old_videos_and_skips_duplicates(creator):
    """Add keeps old videos and skips duplicates."""
    res = _upload(creator, "add", ("again.mp4", b"video a"), ("c.mp4", b"video c"),
                  ("captions.csv", b"file,caption\nc.mp4,New caption\n"))
    assert res.status_code == 200
    videos = creator.ws.creator.input_videos
    assert _names(videos) == ["01_a.mp4", "07_b.mp4", "08_c.mp4"]
    assert load_captions(videos) == {"a": "Old caption", "c": "New caption"}
    assert json.loads(creator.ws.creator.text_profile.read_text()) == {"old": True}   # usable meanwhile
    _, archive, _, add = creator.jobs[0]
    assert add is True and _names(archive / "input_videos") == ["01_a.mp4", "07_b.mp4"]
    assert load_captions(archive / "input_videos") == {"a": "Old caption"}


def test_failed_add_restores_the_old_profile(creator, monkeypatch):
    """Failed add restores the old profile."""
    _upload(creator, "add", ("c.mp4", b"video c"))

    def broken(*args):
        raise RuntimeError("no GPU")
    monkeypatch.setattr(server, "_run_module", broken)
    server._run_profile_job(*creator.jobs[0])
    assert _names(creator.ws.creator.input_videos) == ["01_a.mp4", "07_b.mp4"]
    assert json.loads(creator.ws.creator.text_profile.read_text()) == {"old": True}
    assert next(iter(server._profile_jobs.values()))["status"] == "error"


def test_replace_uses_only_the_new_videos(creator):
    """Replace uses only the new videos."""
    assert _upload(creator, "replace", ("c.mp4", b"video c")).status_code == 200
    assert _names(creator.ws.creator.input_videos) == ["01_c.mp4"]
    assert creator.jobs[0][3] is False


def test_add_refuses_known_videos_and_too_many(creator, monkeypatch):
    """Add refuses known videos and too many."""
    assert "already in your profile" in _upload(creator, "add", ("z.mp4", b"video b")).json()["detail"]
    monkeypatch.setattr(server, "MAX_PROFILE_VIDEOS", 2)
    assert _upload(creator, "add", ("c.mp4", b"video c")).status_code == 400
    assert _upload(creator, "other", ("c.mp4", b"video c")).status_code == 422
    assert creator.jobs == [] and not creator.ws.archive_dir.exists()


def test_module2_reuses_saved_measurements():
    """Module 2 reuses saved measurements, with Module 1's current text profile."""
    mp = pytest.importorskip("module2_multimodal_rag.multimodal_profiler")
    from module2_multimodal_rag.qdrant_store import create_client, init_collection

    client = create_client()
    init_collection(client)
    point = {"text_vector": [0.1] * 384, "visual_vector": [0.1] * 512, "payload": {
        "video_id": "01_a", "video_path": "/x/01_a.mp4", "avg_shot_duration": 2.5, "speech_rate_wpm": 170.0,
        "visual_tone": {"brightness": 0.5}, "caption_analysis": {"caption_frame_ratio": 0.1}, "tone": "Old"}}
    video = {"transcript": "hi", "profile": {"topic": "Tea", "tone": "Calm"}}
    result = mp.reuse_video(point, video, client)
    assert result["shot_features"]["avg_shot_duration"] == 2.5 and result["audio_features"]["speech_rate_wpm"] == 170.0
    assert result["payload"]["tone"] == "Calm"
    assert mp.reuse_video({**point, "visual_vector": [0.0] * 512}, video, client) is None
