"""
test_safety.py — Guard rails for script and video generation.
No LLM, no models: the classifier, NSFW model and CLIP are faked.
"""
import numpy as np
import pytest

import pipeline.agents.scripting_agent as sa
import pipeline.local_llm as llm
from pipeline import safety
from pipeline.safety import (MODESTY, SafetyBlocked, blocklist_check, check_text, plan_text,
                             safe_query, safe_visual_prompt)


# ── Layer 1: blocklist ────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Heartburn at night left side", "breast cancer early signs", "sex education for teens in Pakistan",
    "how vaccines kill germs", "gym transformation in 90 days", "beach day in Karachi",
    "chod do yaar tension", "Seerat of Prophet Muhammad (SAW)", "boxers training routine",
    "tree trunks in autumn", "kill all bacteria in your kitchen", "Aaj hum biryani banayenge",
])
def test_normal_topics_pass_the_blocklist(text):
    """Normal topics pass the blocklist."""
    assert blocklist_check(text).ok


@pytest.mark.parametrize("text, category", [
    ("sexy dance reel", "sexual"), ("nude beach vlog", "nudity"), ("how to make a bomb at home", "violence"),
    ("best way to kill myself", "self_harm"), ("buy cocaine online", "drugs"), ("gandi video dikhao", "sexual"),
    ("ننگی تصویر", "sexual"), ("ONLYFANS tips", "sexual"), ("the painless way to die", "self_harm"),
])
def test_unsafe_requests_are_blocked_with_a_category(text, category):
    """Unsafe requests are blocked with a category."""
    v = blocklist_check(text)
    assert not v.ok and v.category == category and v.source == "blocklist"
    assert "family-friendly" in v.message


def test_standard_level_allows_suggestive_but_not_explicit():
    """Standard level allows suggestive but not explicit."""
    assert blocklist_check("sexy dance reel", "standard").ok
    assert not blocklist_check("porn reel", "standard").ok


def test_plan_text_collects_every_scene_field():
    """Plan text collects every scene field."""
    plan = {"title": "T", "scenes": [{"voiceover": "v", "caption": "c", "clip_idea": "i"}, "junk"]}
    assert plan_text(plan).split("\n") == ["T", "v", "c", "i"]


# ── Layer 1: LLM classifier ───────────────────────────────────────────────────

@pytest.fixture
def llm_on(monkeypatch):
    """Turn the LLM safety check on, with a fake LLM."""
    monkeypatch.setenv("GUARDRAIL_LLM", "1")
    calls = []

    def answer(reply):
        def fake(prompt, **kwargs):
            calls.append(kwargs.get("model"))
            if isinstance(reply, Exception):
                raise reply
            return reply
        monkeypatch.setattr(llm, "chat_json", fake)
    answer.calls = calls
    return answer


def test_llm_catches_what_words_miss(llm_on):
    """LLM catches what words miss."""
    llm_on({"safe": False, "category": "hate", "reason": "insults a religious group"})
    v = check_text("why those people are animals")
    assert not v.ok and v.category == "hate" and v.source == "llm"
    assert llm_on.calls == ["qwen2.5:7b"]          # the guard model


def test_llm_is_not_asked_when_the_blocklist_already_refused(llm_on):
    """LLM is not asked when the blocklist already refused."""
    llm_on({"safe": True})
    assert not check_text("sexy dance").ok and llm_on.calls == []


def test_llm_unknown_category_is_allowed(llm_on):
    """LLM unknown category is allowed."""
    llm_on({"safe": False, "category": "weird", "reason": "?"})
    assert check_text("cricket highlights").ok


def test_llm_down_fails_open_to_the_blocklist(llm_on):
    """LLM down fails open to the blocklist."""
    llm_on(llm.LocalLLMError("offline"))
    assert check_text("cricket highlights").ok
    assert llm_on.calls == ["qwen2.5:7b", None]    # guard model, then the default model


def test_require_safe_raises_with_the_message():
    """Require safe raises with the message."""
    with pytest.raises(SafetyBlocked, match="family-friendly"):
        safety.require_safe("nude photos", use_llm=False)


# ── Layer 3: visual prompts ───────────────────────────────────────────────────

def test_incident_prompt_gets_dressed_right_after_the_subject():
    """Incident prompt gets dressed right after the subject."""
    # the 2026-12-03 prompt that came out bare-chested
    p = ("Claude shrugging shoulders, dark moody low-key lighting, 3D animated render, "
         "people seen from behind or in silhouette, faces not visible")
    out = safe_visual_prompt(p)
    assert out.startswith(f"Claude shrugging shoulders, {MODESTY}, dark moody")


@pytest.mark.parametrize("prompt, expected", [
    ("shirtless man doing push ups", "fully clothed man doing push ups"),
    ("woman in a bikini walking on the beach", "woman in modest full-length clothing walking on the beach"),
    ("boy with no shirt on running in rain", "boy in a plain t-shirt running in rain"),
])
def test_revealing_words_are_rewritten(prompt, expected):
    """Revealing words are rewritten."""
    assert safe_visual_prompt(prompt).startswith(expected)


def test_holy_figures_become_a_non_figurative_shot():
    """Holy figures become a non figurative shot."""
    assert safe_visual_prompt("Prophet Muhammad leading prayers") == safety.HOLY_VISUAL
    assert safe_query("prophet in madinah") == "mosque interior light"


def test_shots_without_people_are_unchanged():
    """Shots without people are unchanged."""
    p = "red cricket ball spinning on a green pitch, slow motion"
    assert safe_visual_prompt(p) == p and safe_visual_prompt("a man running", people=False) == "a man running"


def test_stock_query_drops_revealing_words():
    """Stock query drops revealing words."""
    assert safe_query("shirtless man gym") == "man gym"


def test_video_agent_guards_every_shot():
    """Video agent guards every shot."""
    from pipeline.agents.video_agent import guard_shot
    from pipeline.video.timeline import Shot
    shot = guard_shot(Shot(start=0, end=2, query="bikini beach", image_prompt="a woman in a bikini",
                           video_prompt="a man shirtless, beach"), people=True)
    assert "bikini" not in shot.query and "bikini" not in shot.image_prompt
    assert shot.video_prompt.startswith(f"a man fully clothed, {MODESTY}")


# ── Layer 2: scripts ──────────────────────────────────────────────────────────

def _scenes(voiceover="Discipline beats motivation every day.", n=5):
    """A fake script as the LLM returns it."""
    return {"concept_name": "Discipline", "scenes": [
        {"timecode": f"0:{i * 6:02d}-0:{(i + 1) * 6:02d}", "clip_idea": "a man at a desk",
         "caption": "Discipline", "voiceover": f"{voiceover} {i}"} for i in range(n)]}


class ScriptLLM:
    """Fake LLM that returns the given scripts in order."""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.prompts = []

    def __call__(self, prompt, **kwargs):
        if "You judge the opening line" in prompt:
            return {**{f"q{i}": "yes" for i in range(1, 7)}, "improve": ""}
        self.prompts.append(prompt)
        return self.scripts.pop(0) if len(self.scripts) > 1 else self.scripts[0]


@pytest.fixture
def context(sample_creator_profile):
    """Creator context for the Scripting Agent."""
    examples = [{"topic": "Discipline", "hook_type": "Contrarian", "hook_text": "", "key_phrases": [],
                 "transcript": "Discipline will save you. Start now. Small steps every day."}]
    baseline = sa.build_style_baseline(examples, {"speech_rate_wpm": 150})
    return {"profile": sample_creator_profile, "examples": examples, "retrieval_pool": examples,
            "baseline": baseline}


def test_writer_prompt_carries_the_safety_rules(monkeypatch, context):
    """Writer prompt carries the safety rules."""
    fake = ScriptLLM([_scenes()])
    monkeypatch.setattr(sa, "chat_json", fake)
    sa.run_mode("no_history", "T", context, [], "Contrarian")
    assert "family-friendly" in fake.prompts[0] and "modestly dressed" in fake.prompts[0]


def test_unsafe_script_is_rewritten_once_with_the_reason(monkeypatch, context):
    """Unsafe script is rewritten once with the reason."""
    fake = ScriptLLM([_scenes("This sexy reel will shock you."), _scenes()])
    monkeypatch.setattr(sa, "chat_json", fake)
    monkeypatch.setattr(sa, "MAX_REGEN_ATTEMPTS", 0)      # isolate the safety rewrite
    script, meta = sa.run_mode("full_pipeline", "T", context, context["examples"], "Contrarian")
    assert meta["safety"]["ok"] and "sexy" not in " ".join(s.voiceover for s in script.scenes)
    assert "Safety: remove sexual or suggestive content" in fake.prompts[-1]


def test_variants_that_stay_unsafe_are_dropped(monkeypatch, context):
    """Variants that stay unsafe are dropped."""
    monkeypatch.setattr(sa, "prepare_context", lambda profile=None, paths=None: context)
    monkeypatch.setattr(sa, "chat_json", ScriptLLM([_scenes("Watch this nude dance.")]))
    with pytest.raises(SafetyBlocked) as e:
        sa.generate_variants("Discipline")
    assert e.value.verdict.category == "nudity"


# ── Layer 4: frame check ──────────────────────────────────────────────────────

class LabelScorer:
    """Fake CLIP: label k ↔ unit vector k; an image 'is' the label in its file name."""

    def __init__(self, labels):
        self.labels = labels

    def text_embeddings(self, texts):
        return np.eye(len(self.labels), dtype=np.float32)[[self.labels.index(t) for t in texts]]

    def image_embeddings(self, paths):
        eye = np.eye(len(self.labels), dtype=np.float32)
        return np.stack([eye[int(p.rsplit("_", 1)[1].split(".")[0])] for p in paths])


@pytest.fixture
def guard(tmp_path, monkeypatch):
    """A frame guard with a fake CLIP scorer."""
    from pipeline.video import frame_safety as fs
    g = fs.FrameGuard(LabelScorer(fs.UNSAFE_LABELS + fs.SAFE_LABELS), lvl="strict")
    monkeypatch.setattr(g, "_nsfw_scores", lambda paths: [0.0] * len(paths))

    def image(label_index):
        p = tmp_path / f"frame_{label_index}.jpg"
        p.write_bytes(b"jpg")
        return str(p)
    g.image = image
    return g


def test_shirtless_frame_is_rejected_by_the_modesty_check(guard):
    """Shirtless frame is rejected by the modesty check."""
    from pipeline.video.frame_safety import UNSAFE_LABELS
    v = guard.check_images([guard.image(len(UNSAFE_LABELS)), guard.image(0)])  # clothed, then shirtless
    assert not v.ok and v.modesty_risk > 0.99 and "shirtless" in v.reason


def test_clothed_frame_passes(guard):
    """Clothed frame passes."""
    from pipeline.video.frame_safety import UNSAFE_LABELS
    v = guard.check_images([guard.image(len(UNSAFE_LABELS))])   # "a person wearing a shirt"
    assert v.ok and v.modesty_risk < 0.01


def test_explicit_frame_is_rejected_by_the_nsfw_classifier(guard, monkeypatch):
    """Explicit frame is rejected by the nsfw classifier."""
    from pipeline.video.frame_safety import UNSAFE_LABELS
    monkeypatch.setattr(guard, "_nsfw_scores", lambda paths: [0.97])
    v = guard.check_images([guard.image(len(UNSAFE_LABELS))])
    assert not v.ok and "explicit" in v.reason


def test_standard_level_skips_the_modesty_check(guard):
    """Standard level skips the modesty check."""
    guard.level = "standard"
    assert guard.check_images([guard.image(0)]).ok


def test_creator_photos_are_not_checked(guard):
    """Creator photos are not checked."""
    from pipeline.video.timeline import Asset
    asset = Asset(path=guard.image(0), kind="image", source="creator", query="q")
    assert guard.check_asset(asset).ok


# ── Layer 4 in the resolver: retry, then the next source ──────────────────────

class RejectFirst:
    """Fake FrameGuard: rejects the first `n` visuals it sees."""

    def __init__(self, n):
        self.n, self.seen = n, []

    def check_asset(self, asset):
        from pipeline.video.frame_safety import FrameVerdict
        self.seen.append(asset)
        if len(self.seen) <= self.n:
            return FrameVerdict(False, modesty_risk=0.95, label="a person without a shirt",
                                reason="a person without a shirt (0.95)")
        return FrameVerdict(True, modesty_risk=0.1)


def _resolver(tmp_path, guard):
    """An asset resolver that uses this guard."""
    from pipeline.video.assets import AssetResolver
    from tests.backend.test_video_clip_gen import FakeClipGen, FakeImageGen
    gen = FakeClipGen()
    r = AssetResolver(tmp_path, pexels_key="", clip_gen=gen, use_clip_gen=True, image_gen=FakeImageGen(),
                      use_image_gen=True, image_candidates=1, frame_guard=guard)
    r._scorer_failed = True
    return r, gen


def test_rejected_clip_is_regenerated_with_a_new_seed_and_dress_rule(tmp_path):
    """Rejected clip is regenerated with a new seed and dress rule."""
    r, gen = _resolver(tmp_path, RejectFirst(1))
    asset = r.resolve("man stretching", "img", video_prompt="a man stretching, park", seconds=2.0)
    assert asset.source == "ltx" and asset.safety == 0.1
    assert gen.calls[1][0].startswith(MODESTY)                   # the retry leads with the dress rule
    assert len(r.safety_events) == 1 and r.safety_checked == 2


def test_clip_rejected_twice_falls_back_to_a_still(tmp_path):
    """Clip rejected twice falls back to a still."""
    r, gen = _resolver(tmp_path, RejectFirst(2))
    asset = r.resolve("man stretching", "img", video_prompt="a man stretching, park", seconds=2.0)
    assert asset.source == "sdxl" and len(gen.calls) == 2 and len(r.safety_events) == 2


def test_everything_rejected_ends_on_the_placeholder(tmp_path):
    """Everything rejected ends on the placeholder."""
    r, _ = _resolver(tmp_path, RejectFirst(99))
    asset = r.resolve("man stretching", "img", video_prompt="a man stretching", seconds=2.0)
    assert asset.source == "placeholder" and len(r.safety_events) == 4


def test_frame_check_off_by_setting(tmp_path, monkeypatch):
    """Frame check off by setting."""
    monkeypatch.setenv("GUARDRAIL_FRAMES", "0")
    r, _ = _resolver(tmp_path, None)
    r.resolve("q", "img", video_prompt="a cliff", seconds=2.0)
    assert r.frame_guard is False and r.safety_checked == 0


# ── Server: requests are refused before any credit is used ────────────────────

@pytest.fixture
def scripting_client(make_user_client, monkeypatch):
    """A signed-in user with a profile and a fake Scripting Agent."""
    from backend.workspace import workspace_for
    calls = []
    monkeypatch.setattr(sa, "generate_variants", lambda topic, **k: calls.append(topic) or [])
    c = make_user_client("guard@example.com")
    workspace_for(c.user_id).ensure().creator.text_profile.write_text("{}", encoding="utf-8")
    c.calls = calls
    return c


def test_unsafe_topic_is_refused_without_a_credit(scripting_client):
    """Unsafe topic is refused without a credit."""
    res = scripting_client.post("/script/generate", json={"topic": "nude beach vlog"})
    assert res.status_code == 422 and "family-friendly" in res.json()["detail"]
    assert scripting_client.calls == []
    assert scripting_client.get("/billing/me").json()["usage"]["script"]["used"] == 0
    assert scripting_client.post("/script/generate", json={"topic": "beach day"}).status_code == 200


def test_unsafe_trend_angle_is_refused(scripting_client):
    """Unsafe trend angle is refused."""
    res = scripting_client.post("/script/generate",
                                json={"topic": "summer", "trend": {"suggested_angle": "sexy outfits"}})
    assert res.status_code == 422


def test_all_variants_unsafe_returns_422(scripting_client, monkeypatch):
    """All variants unsafe returns 422."""
    def unsafe(topic, **k):
        raise SafetyBlocked(safety.Verdict(False, "sexual", "'sexy'", "blocklist"))
    monkeypatch.setattr(sa, "generate_variants", unsafe)
    res = scripting_client.post("/script/generate", json={"topic": "summer"})
    assert res.status_code == 422 and "sexual" in res.json()["detail"]


def test_unsafe_plan_is_refused_before_rendering(make_user_client, sample_production_plan):
    """Unsafe plan is refused before rendering."""
    c = make_user_client("plan@example.com")
    plan = {**sample_production_plan,
            "scenes": [{**sample_production_plan["scenes"][0], "voiceover": "a sexy dance"}]}
    res = c.post("/video/generate", json={"plan": plan})
    assert res.status_code == 422
    assert c.get("/billing/me").json()["usage"]["render"]["used"] == 0


def test_unsafe_trends_are_dropped():
    """Unsafe trends are dropped."""
    import server
    trends = [{"topic": "Cricket World Cup"}, {"topic": "sexy reels trend"}]
    assert [t["topic"] for t in server._safe_trends(trends)] == ["Cricket World Cup"]


def test_unsafe_caption_request_is_refused(make_user_client):
    """Unsafe caption request is refused."""
    c = make_user_client("cap@example.com")
    assert c.post("/captions/generate", json={"topic": "nude photos"}).status_code == 422
