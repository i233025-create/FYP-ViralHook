"""
Tests for the /video/* and /assets/* endpoints. The Video Agent itself is
replaced by a stub, so no model, GPU or FFmpeg is needed. Every request is
signed in (conftest.make_user_client); a second user must never see the
first user's jobs, photos or videos. Skipped if httpx is not installed.
"""

import time

import pytest

pytest.importorskip("httpx")
from fastapi.testclient import TestClient

import server
from pipeline.video.style_plan import GENERIC
from pipeline.video.timeline import SceneTrack, Timeline, VoiceClip


@pytest.fixture
def client(monkeypatch, tmp_path, make_user_client):
    """A signed-in user with a fake video agent."""
    import pipeline.agents.video_agent as agent
    import pipeline.video.creator_visual as creator_visual

    video = tmp_path / "final.mp4"
    video.write_bytes(b"fake mp4")

    calls = []

    def fake_generate(plan, profile, mode, job_id, title, on_step, assets=None, scene_assets=None,
                      out_dir=None, creator=None):
        calls.append({"assets": assets, "scene_assets": scene_assets, "out_dir": out_dir})
        on_step(4, "Fetching visual assets", "shot 1/1")
        scene = SceneTrack(scene_id=1, segment="HOOK", start=0, end=2, clip_idea="city", caption="HI",
                           voiceover="hello", voice=VoiceClip(path="v.wav", duration=1.5))
        timeline = Timeline(job_id=job_id, style=GENERIC, scenes=[scene])
        return {"video_path": str(video), "timeline": timeline, "seconds": 1.0,
                "evaluation": {"scores": {"style_fidelity": 0.9}}}

    monkeypatch.setattr(agent, "generate_video", fake_generate)
    monkeypatch.setattr(agent, "load_profile", lambda paths=None: {})
    monkeypatch.setattr(creator_visual, "load_creator_visual", lambda path=None: None)
    c = make_user_client("owner@example.com")
    c.calls = calls
    c.make_user_client = make_user_client
    return c


def _wait(client, job_id):
    """Poll a render until it ends."""
    for _ in range(100):
        job = client.get(f"/video/status/{job_id}").json()
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_generate_poll_and_download(client, sample_production_plan):
    """Generate poll and download."""
    res = client.post("/video/generate", json={"plan": sample_production_plan})
    assert res.status_code == 200
    job = _wait(client, res.json()["jobId"])
    assert job["status"] == "done"
    assert job["timeline"][0]["segment"] == "HOOK"
    assert job["evaluation"]["scores"]["style_fidelity"] == 0.9
    assert "videoPath" not in job                      # no server paths leak to the browser
    assert client.get(job["videoUrl"]).content == b"fake mp4"


def test_rejects_bad_mode(client, sample_production_plan):
    """Rejects bad mode."""
    res = client.post("/video/generate", json={"plan": sample_production_plan, "mode": "fancy"})
    assert res.status_code == 400


def test_rejects_empty_plan(client):
    """Rejects empty plan."""
    assert client.post("/video/generate", json={"plan": {"scenes": []}}).status_code == 400


def test_unknown_job_404(client):
    """Unknown job 404."""
    assert client.get("/video/status/nope").status_code == 404
    assert client.get("/video/file/nope").status_code == 404


# ── Creator photos: upload → match → reviewed choices reach the agent ─────────

class FakeLibrary:
    """Stands in for the photo matcher."""

    threshold = 0.064

    def __init__(self, folder):
        self.folder = folder

    def suggest(self, scenes):
        return [{"ranked": [{"name": "01_cafe.jpg", "score": 0.1}],
                 "suggested": "01_cafe.jpg" if i == 0 else None} for i, _ in enumerate(scenes)]


@pytest.fixture
def asset_client(client, monkeypatch):
    """The client with the fake photo matcher."""
    monkeypatch.setattr(server, "_get_library",
                        lambda ws, lib_id: FakeLibrary(server._library_dir(ws, lib_id)))
    return client


def _upload(client):
    """Upload one photo and one other file."""
    files = [("files", ("cafe.jpg", b"img", "image/jpeg")), ("files", ("notes.txt", b"x", "text/plain"))]
    res = client.post("/assets/upload", files=files)
    assert res.status_code == 200
    return res.json()


def test_upload_keeps_only_photos_and_serves_them(asset_client):
    """Upload keeps only photos and serves them."""
    data = _upload(asset_client)
    assert [p["name"] for p in data["photos"]] == ["01_cafe.jpg"]
    assert asset_client.get(data["photos"][0]["url"]).content == b"img"


def test_upload_rejects_no_photos(asset_client):
    """Upload rejects no photos."""
    res = asset_client.post("/assets/upload", files=[("files", ("a.txt", b"x", "text/plain"))])
    assert res.status_code == 400


def test_bad_library_ids_rejected(asset_client):
    """Bad library ids rejected."""
    assert asset_client.get("/assets/..%2F..%2Fserver/file/x.jpg").status_code in (400, 404)
    assert asset_client.post("/assets/match", json={"libraryId": "nope", "plan": {}}).status_code == 400
    assert asset_client.post("/assets/match", json={"libraryId": "0" * 12, "plan": {}}).status_code == 404


def test_match_returns_suggestion_per_scene(asset_client, sample_production_plan):
    """Match returns suggestion per scene."""
    lib = _upload(asset_client)["libraryId"]
    res = asset_client.post("/assets/match", json={"libraryId": lib, "plan": sample_production_plan})
    assert res.status_code == 200
    data = res.json()
    assert data["threshold"] == 0.064
    assert [s["index"] for s in data["scenes"]] == list(range(len(data["scenes"])))
    assert data["scenes"][0]["suggested"] == "01_cafe.jpg" and data["scenes"][1]["suggested"] is None


def test_reviewed_choices_reach_video_agent(asset_client, sample_production_plan):
    """Reviewed choices reach video agent."""
    lib = _upload(asset_client)["libraryId"]
    res = asset_client.post("/video/generate", json={"plan": sample_production_plan, "assetLibraryId": lib,
                                                     "sceneAssets": {"0": "01_cafe.jpg", "1": None}})
    assert _wait(asset_client, res.json()["jobId"])["status"] == "done"
    call = asset_client.calls[-1]
    assert isinstance(call["assets"], FakeLibrary)
    assert call["scene_assets"] == {0: "01_cafe.jpg", 1: None}


# ── Access control ────────────────────────────────────────────────────────────

def test_signed_out_requests_are_refused(client, sample_production_plan):
    """Signed out requests are refused."""
    anon = TestClient(server.app)
    assert anon.post("/video/generate", json={"plan": sample_production_plan}).status_code == 401
    assert anon.get("/video/status/0123456789ab").status_code == 401
    assert anon.post("/assets/upload", files=[("files", ("a.jpg", b"x", "image/jpeg"))]).status_code == 401
    assert anon.get("/onboarding/profile").status_code == 401
    assert anon.post("/script/generate", json={"topic": "x"}).status_code == 401
    assert anon.get("/health").status_code == 200


def test_render_goes_to_the_owners_workspace(client, sample_production_plan):
    """Render goes to the owners workspace."""
    res = client.post("/video/generate", json={"plan": sample_production_plan})
    _wait(client, res.json()["jobId"])
    out_dir = client.calls[-1]["out_dir"]
    assert client.user_id in str(out_dir) and str(out_dir).endswith(res.json()["jobId"])


def test_other_users_cannot_see_jobs_or_videos(client, sample_production_plan):
    """Other users cannot see jobs or videos."""
    job_id = client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"]
    _wait(client, job_id)
    other = client.make_user_client("intruder@example.com")
    assert other.get(f"/video/status/{job_id}").status_code == 404
    assert other.get(f"/video/file/{job_id}").status_code == 404


def test_other_users_cannot_use_or_see_photos(asset_client, sample_production_plan):
    """Other users cannot use or see photos."""
    data = _upload(asset_client)
    other = asset_client.make_user_client("intruder@example.com")
    assert other.get(data["photos"][0]["url"]).status_code == 404
    assert other.post("/assets/match", json={"libraryId": data["libraryId"],
                                             "plan": sample_production_plan}).status_code == 404
    res = other.post("/video/generate", json={"plan": sample_production_plan,
                                              "assetLibraryId": data["libraryId"]})
    assert res.status_code == 404


def test_failed_render_refunds_the_credit(client, monkeypatch, sample_production_plan):
    """Failed render refunds the credit."""
    import pipeline.agents.video_agent as agent

    def broken(*args, **kwargs):
        raise RuntimeError("GPU out of memory")
    monkeypatch.setattr(agent, "generate_video", broken)
    job_id = client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"]
    assert _wait(client, job_id)["status"] == "error"
    assert client.get("/billing/me").json()["usage"]["render"]["used"] == 0


def test_successful_render_uses_one_credit(client, sample_production_plan):
    """Successful render uses one credit."""
    job_id = client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"]
    assert _wait(client, job_id)["status"] == "done"
    assert client.get("/billing/me").json()["usage"]["render"]["used"] == 1


# ── One-scene edits: swap visual / edit scene ─────────────────────────────────

@pytest.fixture
def finished(client, monkeypatch, sample_production_plan):
    """A finished render on disk plus a stubbed edit_video."""
    import pipeline.agents.video_agent as agent
    import pipeline.video.visual_options as vo

    job = _wait(client, client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"])
    out_dir = client.calls[-1]["out_dir"]
    scene = SceneTrack(scene_id=1, segment="HOOK", start=0, end=2, clip_idea="city", caption="HI",
                       voiceover="hello", voice=VoiceClip(path="v.wav", duration=1.5))
    Timeline(job_id=job["jobId"], style=GENERIC, scenes=[scene]).save(out_dir / "timeline.json")
    edits = []

    def fake_edit(source_dir, edit, profile, job_id, out_dir, creator=None, on_step=None):
        edits.append({"source": source_dir, "edit": edit})
        on_step(4, "Fetching visual assets", "shot 1/1")
        video = out_dir / "final.mp4"
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"edited mp4")
        timeline = Timeline(job_id=job_id, style=GENERIC, scenes=[scene.model_copy(update={"clip_idea": "beach"})])
        return {"video_path": str(video), "timeline": timeline, "seconds": 1.0, "evaluation": None}

    monkeypatch.setattr(agent, "edit_video", fake_edit)
    monkeypatch.setattr(vo, "suggest_visuals", lambda *a, **k: ["a beach at sunset with waves"])
    client.edits = edits
    return job["jobId"]


def test_swap_visual_renders_a_new_version(client, finished):
    """Swap visual renders a new version."""
    res = client.post("/video/edit", json={"jobId": finished, "scene": 0, "kind": "swap", "option": "close_up"})
    assert res.status_code == 200
    job = _wait(client, res.json()["jobId"])
    assert job["status"] == "done" and job["timeline"][0]["visual"] == "beach"
    assert client.get(job["videoUrl"]).content == b"edited mp4"
    assert client.edits[-1]["edit"] == {"scene": 0, "kind": "swap", "option": "close_up", "description": None}
    assert client.edits[-1]["source"].name == finished


def test_edit_validation(client, finished):
    """Edit validation."""
    post = lambda **b: client.post("/video/edit", json={"jobId": finished, "scene": 0, **b})  # noqa: E731
    assert post(kind="swap", option="teleport").status_code == 400
    assert post(kind="swap", option="custom", description=" ").status_code == 400
    assert post(kind="text", voiceover="hello", caption="HI").status_code == 400      # nothing changed
    assert post(kind="text", voiceover="  ").status_code == 400
    assert client.post("/video/edit", json={"jobId": finished, "scene": 5, "kind": "swap",
                                            "option": "still"}).status_code == 400
    assert client.post("/video/edit", json={"jobId": "0" * 12, "scene": 0, "kind": "swap",
                                            "option": "still"}).status_code == 404
    ok = post(kind="text", voiceover="hello there", caption="HI")
    assert ok.status_code == 200
    _wait(client, ok.json()["jobId"])
    assert client.edits[-1]["edit"] == {"scene": 0, "kind": "text", "voiceover": "hello there"}


def test_visual_options(client, finished):
    """Visual options."""
    res = client.post("/video/visual-options", json={"jobId": finished, "scene": 0})
    assert res.status_code == 200
    body = res.json()
    assert body["current"] == "city" and body["suggestions"] == ["a beach at sunset with waves"]
    assert {"another_take", "close_up", "stock", "still"} <= {o["id"] for o in body["options"]}


def test_other_user_cannot_edit(client, finished):
    """Other user cannot edit."""
    other = client.make_user_client("intruder@example.com")
    assert other.post("/video/edit", json={"jobId": finished, "scene": 0, "kind": "swap",
                                           "option": "still"}).status_code == 404
    assert other.post("/video/visual-options", json={"jobId": finished, "scene": 0}).status_code == 404


# ── Guard rails on edits ──────────────────────────────────────────────────────

def test_unsafe_edit_text_is_refused(client, finished):
    """Unsafe edit text is refused."""
    res = client.post("/video/edit", json={"jobId": finished, "scene": 0, "kind": "swap", "option": "custom",
                                           "description": "a shirtless man and a nude woman"})
    assert res.status_code == 422 and "family-friendly" in res.json()["detail"]
    res = client.post("/video/edit", json={"jobId": finished, "scene": 0, "kind": "text", "voiceover": "buy cocaine"})
    assert res.status_code == 422 and client.edits == []


def test_saved_video_still_opens_after_a_server_restart(client, sample_production_plan, monkeypatch):
    """Saved video still opens after a server restart, for its owner only."""
    import server
    from backend.workspace import workspace_for

    job_id = client.post("/video/generate", json={"plan": sample_production_plan}).json()["jobId"]
    _wait(client, job_id)
    folder = workspace_for(client.user_id).videos_dir / job_id
    monkeypatch.setattr(server, "_video_jobs", {})     # a restart forgets every job
    assert client.get(f"/video/status/{job_id}").status_code == 404      # nothing on disk yet

    from pipeline.video.timeline import dump_json
    scene = SceneTrack(scene_id=1, segment="HOOK", start=0, end=2, clip_idea="city", caption="HI",
                       voiceover="hello", voice=VoiceClip(path="v.wav", duration=1.5))
    Timeline(job_id=job_id, style=GENERIC, scenes=[scene]).save(folder / "timeline.json")
    dump_json({"mode": "generic", "scores": {}}, folder / "evaluation.json")
    (folder / "final.mp4").write_bytes(b"saved mp4")
    job = client.get(f"/video/status/{job_id}").json()
    assert job["status"] == "done" and job["mode"] == "generic" and job["timeline"][0]["segment"] == "HOOK"
    assert "videoPath" not in job
    assert client.get(job["videoUrl"]).content == b"saved mp4"
    other = client.make_user_client("intruder@example.com")
    assert other.get(job["videoUrl"]).status_code == 404
