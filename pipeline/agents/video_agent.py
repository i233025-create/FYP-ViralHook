"""
video_agent.py — Module 4: Video Generation Agent
==================================================
Script (Scripting Agent output or frontend production plan) + creator profile
→ rendered 1080×1920 MP4, timeline.json and a measured evaluation.

  1. style plan     profile + Module 2 CLIP vectors → StyleParams (cuts, pace, look)
  2. voiceover      Kokoro per scene, wpm-calibrated → real scene timing
  3. shot plan      scene ÷ shot_duration → sub-shots + search queries
  4. assets         creator's own photos (SigLIP, E3) → Pexels → LTX-Video clip
                    (clip_gen.py, E5) → SDXL stills, ranked by topic (+ creator look)
  5. timeline       timeline.json (single source of truth)
  6. render         FFmpeg + burned-in captions
  7. evaluate       Module 2 extractors on the MP4 vs the creator profile

Modes:
  personalised — edit parameters measured from the creator's own videos, shots
                 ranked toward the creator's visual look, look words in SDXL prompts,
                 creator-supplied photos used where they fit a scene
  generic      — fixed template defaults, topic-only ranking (the baseline)

Output: pipeline/output/video/<job_id>/{final.mp4, timeline.json, evaluation.json}

CLI:
  python -m pipeline.agents.video_agent                       # personalised
  python -m pipeline.agents.video_agent --compare             # both modes + deltas
  python -m pipeline.agents.video_agent --script my.json --script-mode full_pipeline
  python -m pipeline.agents.video_agent --assets path/to/creator/photos
  python -m pipeline.agents.video_agent --job job.json        # server render in the video venv
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path
from typing import Callable

# Kokoro, CLIP and SDXL share one 10 GB GPU; must be set before CUDA initialises
os.environ.setdefault("PYTORCH_CUDA_ALLOC_CONF", "expandable_segments:True")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pipeline.video import renderer                                   # noqa: E402
from pipeline.local_llm import release_gpu                             # noqa: E402
from pipeline.video.assets import AssetResolver                       # noqa: E402
from pipeline.video.creator_assets import (                           # noqa: E402
    CreatorAssetLibrary, load_creator_assets,
)
from pipeline.video.clip_gen import STYLISED_MEDIUM, video_prompt      # noqa: E402
from pipeline.video.creator_visual import (                           # noqa: E402
    CreatorVisual, apply_measured_tone, describe_look, load_creator_visual,
)
from pipeline.video.evaluator import compare, evaluate                # noqa: E402
from pipeline.video.prompt_writer import prompt_writer_enabled, write_shot_prompts  # noqa: E402
from pipeline.video.shot_planner import image_prompt, keywords, plan_queries  # noqa: E402
from pipeline.video.style_plan import plan_style                      # noqa: E402
from pipeline.video.timeline import (                                 # noqa: E402
    SceneTrack, Shot, Timeline, dump_json, layout_scenes, motion_for, normalize_scenes, split_shots,
)
from pipeline.video.tts import KokoroTTS, TTSEngine, synthesize_scene  # noqa: E402
from pipeline.safety import level as guardrail_level, safe_query, safe_visual_prompt  # noqa: E402

OUTPUT_DIR = ROOT / "pipeline" / "output" / "video"
CACHE_DIR = ROOT / "pipeline" / "cache" / "video_assets"
MULTIMODAL_PROFILE = ROOT / "module2_multimodal_rag" / "creator_profile_multimodal.json"
TEXT_PROFILE = ROOT / "module1_style_extraction" / "creator_profile.json"
DEFAULT_SCRIPT = ROOT / "pipeline" / "test_scripting_comparison_output.json"

STEPS = [
    "Planning edit style",
    "Generating voiceover",
    "Planning shots",
    "Fetching visual assets",
    "Building timeline",
    "Rendering video",
    "Evaluating video",
]

StepCallback = Callable[[int, str, str], None]   # (step 1-7, label, detail)


def guard_shot(shot: Shot, people: bool) -> Shot:
    """Guard rail layer 3: the shot's search query and model prompts, made safe (pipeline/safety.py)."""
    shot.query = safe_query(shot.query)
    shot.image_prompt = safe_visual_prompt(shot.image_prompt, people)
    shot.video_prompt = safe_visual_prompt(shot.video_prompt, people)
    return shot


def safety_report(resolver: AssetResolver) -> dict:
    """What the guard rails did in this render (evaluation.json / the API result)."""
    return {"level": guardrail_level(), "visuals_checked": resolver.safety_checked,
            "visuals_rejected": len(resolver.safety_events), "events": resolver.safety_events}


def load_profile(paths=None) -> dict:
    """Multimodal profile (has measured visual/audio stats) over the text-only one.
    `paths`: the creator's CreatorPaths (default: the single-creator repo layout)."""
    profile = {}
    sources = (paths.text_profile, paths.multimodal_profile) if paths else (TEXT_PROFILE, MULTIMODAL_PROFILE)
    for path in sources:
        if path.exists():
            profile.update(json.loads(path.read_text(encoding="utf-8")))
    return profile


def generate_video(script, profile: dict, mode: str = "personalised",
                   job_id: str | None = None, out_dir: str | Path | None = None,
                   on_step: StepCallback | None = None,
                   tts: TTSEngine | None = None, resolver: AssetResolver | None = None,
                   use_llm: bool = True, run_evaluation: bool = True, title: str = "ViralHook",
                   creator: CreatorVisual | None | bool = True,
                   assets: CreatorAssetLibrary | str | Path | None = None,
                   scene_assets: dict[int, str | None] | None = None) -> dict:
    """
    Run the full pipeline once. Returns
      {job_id, mode, video_path, timeline_path, timeline, evaluation, seconds}
    `creator`: True = load Module 2 vectors, None/False = run without them.
    `assets`: creator's photo folder (or library); default CREATOR_ASSETS_DIR.
              Personalised mode only — generic stays the stock/generated baseline.
    `scene_assets`: the creator's reviewed choice per scene index (photo name,
              or None = no photo). Given → used as-is: the photo opens its scene
              (first shot), the rest of the scene uses stock / generated visuals.
              Not given → automatic SigLIP matching with the threshold.
    """
    started = time.time()
    job_id = job_id or uuid.uuid4().hex[:12]
    job_dir = Path(out_dir or OUTPUT_DIR / job_id)
    work = job_dir / "work"
    work.mkdir(parents=True, exist_ok=True)

    def step(n: int, detail: str = ""):
        """Print and report the current step."""
        print(f"[VideoAgent] {n}/{len(STEPS)} {STEPS[n - 1]} {detail}".rstrip())
        if on_step:
            on_step(n, STEPS[n - 1], detail)

    scenes = normalize_scenes(script)
    if creator is True:
        creator = load_creator_visual()
    creator = creator or None
    resolver = resolver or AssetResolver(CACHE_DIR)
    library = None
    if mode == "personalised":
        library = assets if isinstance(assets, CreatorAssetLibrary) else load_creator_assets(assets, CACHE_DIR)

    # 1. Style
    step(1, mode)
    look = []
    if mode == "personalised" and creator is not None and resolver._scorer() is not None:
        try:
            look = apply_measured_tone(describe_look(creator, resolver.scorer),
                                       profile.get("visual_analysis"))
        except Exception as e:   # CLIP missing → still personalise cuts/pace
            print(f"[VideoAgent] Creator look unavailable: {e}")
    style = plan_style(profile, mode, visual_look=look, has_creator_visual=creator is not None)

    # 2. Voiceover → real timing
    tts = tts or KokoroTTS()
    voices = []
    for i, sc in enumerate(scenes):
        step(2, f"scene {i + 1}/{len(scenes)}")
        voices.append(synthesize_scene(tts, sc["voiceover"], str(work / f"vo_{i + 1:02d}.wav"),
                                       style.target_wpm))
    windows = layout_scenes([v.duration for v in voices], style.scene_gap)

    # 3. Shots
    tracks, shot_index = [], 0
    # SDXL Lightning can't be steered away from people (no CFG) and draws them
    # deformed, so shots are object/place-only unless VIDEO_ALLOW_PEOPLE=1.
    # With LTX clips (E5) people work as silhouettes / from behind, so they are
    # allowed by default when clip generation is on.
    clips_on = resolver.use_clip_gen
    people = os.getenv("VIDEO_ALLOW_PEOPLE", "1" if clips_on else "0").strip().lower() in ("1", "true", "yes")
    niche = profile.get("creator_niche", "")
    all_bounds = [split_shots(start, end, style.shot_duration) for start, end in windows]
    # The LLM prompt writer reads the whole script once; a scene it gets wrong
    # (or all of them, with Ollama down) uses the template below
    written = [None] * len(scenes)
    if use_llm and clips_on and prompt_writer_enabled():
        step(3, "writing shot prompts")
        try:
            written = write_shot_prompts(scenes, [len(b) for b in all_bounds], topic=title, niche=niche,
                                         look=style.visual_look, people=people)
        except Exception as e:
            print(f"[VideoAgent] Prompt writer unavailable ({e}); using the shot template")
    for i, (sc, voice, (start, end), bounds) in enumerate(zip(scenes, voices, windows, all_bounds)):
        step(3, f"scene {i + 1}/{len(scenes)}")
        if written[i] is not None:
            planned = [(w["query"], w["prompt"]) for w in written[i]]
        else:
            queries, _ = plan_queries(sc["clip_idea"], sc["voiceover"], len(bounds), niche,
                                      use_llm=use_llm, people=people, topic=title)
            planned = [(q, video_prompt(q, keywords(sc["clip_idea"], 6), style.visual_look, people=people)
                        if clips_on else "") for q in queries]
        shots = []
        for (s, e), (q, vp) in zip(bounds, planned):
            shots.append(guard_shot(Shot(start=s, end=e, query=q,
                                         image_prompt=image_prompt(q, sc["clip_idea"], style.visual_look,
                                                                   people=people),
                                         video_prompt=vp,
                                         motion=motion_for(shot_index)), people))
            shot_index += 1
        tracks.append(SceneTrack(scene_id=i + 1, segment=sc["segment"], start=start, end=end,
                                 clip_idea=sc["clip_idea"], caption=sc["caption"],
                                 voiceover=sc["voiceover"], voice=voice, shots=shots))

    if use_llm:
        release_gpu()   # unload Ollama before SDXL needs the VRAM

    # 4. Assets
    # An animated creator's video stays animated: real stock footage next to
    # their style clashed (cricket explainer channel, 2026-12-03), so stock is
    # skipped for them unless VIDEO_STOCK_FOR_ANIMATED=1. Generic mode keeps it.
    animated = mode == "personalised" and any(t in STYLISED_MEDIUM for t in style.visual_look)
    use_stock = not animated or os.getenv("VIDEO_STOCK_FOR_ANIMATED", "0").strip().lower() in ("1", "true", "yes")
    if not use_stock:
        print("[VideoAgent] Animated creator: stock footage skipped (VIDEO_STOCK_FOR_ANIMATED=1 to allow)")
    if clips_on:   # Wan encodes every prompt once, before its experts load
        resolver.prepare_clips([s.video_prompt for t in tracks for s in t.shots])
    used_ids: set = set()
    total = sum(len(t.shots) for t in tracks)
    done = 0
    reviewed = library is not None and scene_assets is not None
    for i, track in enumerate(tracks):
        chosen = scene_assets.get(i) if reviewed else None
        for k, shot in enumerate(track.shots):
            done += 1
            step(4, f"shot {done}/{total}: {shot.query}")
            if chosen and k == 0:
                shot.asset = resolver.creator_photo(library, chosen, track.clip_idea, shot.query)
                continue
            shot.asset = resolver.resolve(shot.query, shot.image_prompt, used_ids,
                                          creator=creator, creator_weight=style.creator_weight,
                                          creator_assets=None if reviewed else library,
                                          scene=track.clip_idea, video_prompt=shot.video_prompt,
                                          seconds=shot.duration, use_stock=use_stock)
    resolver.release()

    # 5. Timeline
    step(5)
    timeline = Timeline(job_id=job_id, title=title, style=style, scenes=tracks)
    timeline_path = timeline.save(job_dir / "timeline.json")

    # 6. Render
    step(6)
    video_path = renderer.render(timeline, job_dir / "final.mp4", work,
                                 on_progress=lambda k, n: step(6, f"shot {k}/{n}") if k == n or k % 5 == 0 else None)

    # 7. Evaluate
    evaluation = None
    if run_evaluation:
        step(7)
        try:
            evaluation = evaluate(video_path, timeline, profile, work, clean_video=work / "video.mp4",
                                  scorer=resolver._scorer(), creator=creator)
            evaluation["safety"] = safety_report(resolver)
            dump_json(evaluation, job_dir / "evaluation.json")
        except Exception as e:   # evaluation must never lose a finished render
            print(f"[VideoAgent] Evaluation failed: {e}")
            evaluation = {"error": str(e)}

    return {
        "job_id": job_id,
        "mode": mode,
        "video_path": str(video_path),
        "timeline_path": str(timeline_path),
        "timeline": timeline,
        "evaluation": evaluation,
        "safety": safety_report(resolver),
        "seconds": round(time.time() - started, 1),
    }


def edit_video(source_dir: str | Path, edit: dict, profile: dict, job_id: str | None = None,
               out_dir: str | Path | None = None, on_step: StepCallback | None = None,
               tts: TTSEngine | None = None, resolver: AssetResolver | None = None,
               creator: CreatorVisual | None = None, use_llm: bool = True,
               run_evaluation: bool = True) -> dict:
    """
    Change one scene of a finished render and render again, keeping every
    other scene's voice and visuals (the asset cache makes them free).

    `edit` = {"scene": index, "kind": "swap" | "text", ...}
      swap: {"option": visual_options.OPTION_IDS, "description"?: str}
            framing / source / take / style choices re-shoot the scene's
            shots; "custom" / "suggestion" re-plan them from `description`
      text: {"voiceover"?, "caption"?, "visual"?}
            new voiceover → new voice for the scene, every later scene moves;
            new caption → captions only; new visual → re-planned shots
    Returns the same dict as generate_video.
    """
    from pipeline.video.visual_options import DESCRIBED, reshoot_plan

    started = time.time()
    source_dir = Path(source_dir)
    timeline = Timeline.load(source_dir / "timeline.json")
    job_id = job_id or uuid.uuid4().hex[:12]
    job_dir = Path(out_dir or OUTPUT_DIR / job_id)
    work = job_dir / "work"
    work.mkdir(parents=True, exist_ok=True)

    def step(n: int, detail: str = ""):
        """Print and report the current step."""
        print(f"[VideoAgent] {n}/{len(STEPS)} {STEPS[n - 1]} {detail}".rstrip())
        if on_step:
            on_step(n, STEPS[n - 1], detail)

    i = int(edit.get("scene", -1))
    if not 0 <= i < len(timeline.scenes):
        raise ValueError(f"scene {i} is not in this video ({len(timeline.scenes)} scenes)")
    kind = edit.get("kind")
    track = timeline.scenes[i]
    style = timeline.style
    resolver = resolver or AssetResolver(CACHE_DIR)
    step(1, f"edit scene {i + 1}")

    replan_from = None          # a new visual description → re-planned shots
    reshoot = None              # a swap choice that keeps the idea → per-shot changes
    if kind == "swap":
        option = edit.get("option", "")
        if option in DESCRIBED:
            replan_from = (edit.get("description") or "").strip()
            if not replan_from:
                raise ValueError("describe the visual you want")
        else:
            reshoot = reshoot_plan(option, [s.model_dump() for s in track.shots], style.visual_look)
    elif kind == "text":
        voiceover = (edit.get("voiceover") or "").strip()
        if "caption" in edit and edit["caption"] is not None:
            track.caption = edit["caption"].strip()
        visual = (edit.get("visual") or "").strip()
        if visual and visual != track.clip_idea:
            replan_from = visual
        if voiceover and voiceover != track.voiceover:
            # 2. New voice → this scene's length changes, later scenes move
            step(2, f"scene {i + 1}")
            tts = tts or KokoroTTS()
            track.voiceover = voiceover
            track.voice = synthesize_scene(tts, voiceover, str(work / f"vo_{i + 1:02d}.wav"), style.target_wpm)
            windows = layout_scenes([sc.voice.duration for sc in timeline.scenes], style.scene_gap)
            for j, (sc, (start, end)) in enumerate(zip(timeline.scenes, windows)):
                if j == i:
                    old = sc.shots
                    bounds = split_shots(start, end, style.shot_duration)
                    # the scene's existing visuals fill its new shots, in order
                    sc.shots = [old[k % len(old)].model_copy(update={"start": s, "end": e})
                                for k, (s, e) in enumerate(bounds)]
                else:
                    delta = start - sc.start
                    for sh in sc.shots:
                        sh.start, sh.end = round(sh.start + delta, 3), round(sh.end + delta, 3)
                sc.start, sc.end = start, end
    else:
        raise ValueError("edit kind must be 'swap' or 'text'")

    # 3. Shots
    clips_on = resolver.use_clip_gen
    people = os.getenv("VIDEO_ALLOW_PEOPLE", "1" if clips_on else "0").strip().lower() in ("1", "true", "yes")
    targets: list[tuple[Shot, str | None]] = []     # (shot, preferred source) to fetch again
    if replan_from is not None:
        step(3, f"scene {i + 1}: {replan_from[:60]}")
        track.clip_idea = replan_from
        n = len(track.shots)
        scene = {"segment": track.segment, "clip_idea": replan_from, "caption": track.caption,
                 "voiceover": track.voiceover}
        planned = None
        if use_llm and clips_on and prompt_writer_enabled():
            try:
                planned = write_shot_prompts([scene], [n], topic=timeline.title,
                                             niche=profile.get("creator_niche", ""),
                                             look=style.visual_look, people=people)[0]
            except Exception as e:
                print(f"[VideoAgent] Prompt writer unavailable ({e}); using the shot template")
        if planned:
            pairs = [(w["query"], w["prompt"]) for w in planned]
        else:
            queries, _ = plan_queries(replan_from, track.voiceover, n, profile.get("creator_niche", ""),
                                      use_llm=use_llm, people=people, topic=timeline.title)
            pairs = [(q, video_prompt(q, keywords(replan_from, 6), style.visual_look, people=people)
                      if clips_on else "") for q in queries]
        for sh, (q, vp) in zip(track.shots, pairs):
            sh.query, sh.video_prompt, sh.take = q, vp, 0
            sh.image_prompt = image_prompt(q, replan_from, style.visual_look, people=people)
            targets.append((guard_shot(sh, people), None))
    elif reshoot is not None:
        step(3, f"scene {i + 1}: {edit.get('option')}")
        for sh, change in zip(track.shots, reshoot):
            sh.query, sh.image_prompt, sh.video_prompt = change["query"], change["image_prompt"], change["video_prompt"]
            sh.take = change["take"]
            targets.append((guard_shot(sh, people), change["prefer"]))
    if use_llm:
        release_gpu()

    # 4. Assets — only the changed shots; the scene's old clips count as used,
    # so stock search and "another take" never hand back the same clip
    if targets:
        if clips_on:
            resolver.prepare_clips([sh.video_prompt for sh, _ in targets])
        used_ids = {sh.asset.source_id for sc in timeline.scenes for sh in sc.shots
                    if sh.asset and sh.asset.source_id}
        animated = style.mode == "personalised" and any(t in STYLISED_MEDIUM for t in style.visual_look)
        use_stock = not animated or os.getenv("VIDEO_STOCK_FOR_ANIMATED", "0").strip().lower() in ("1", "true", "yes")
        for k, (sh, prefer) in enumerate(targets, 1):
            step(4, f"shot {k}/{len(targets)}: {sh.query}")
            sh.asset = resolver.resolve(sh.query, sh.image_prompt, used_ids, creator=creator,
                                        creator_weight=style.creator_weight, scene=track.clip_idea,
                                        video_prompt=sh.video_prompt, seconds=sh.duration,
                                        use_stock=use_stock, prefer=prefer, take=sh.take)
        resolver.release()

    # 5–7 as in generate_video
    step(5)
    timeline.job_id = job_id
    timeline_path = timeline.save(job_dir / "timeline.json")
    step(6)
    video_path = renderer.render(timeline, job_dir / "final.mp4", work,
                                 on_progress=lambda k, n: step(6, f"shot {k}/{n}") if k == n or k % 5 == 0 else None)
    evaluation = None
    if run_evaluation:
        step(7)
        try:
            evaluation = evaluate(video_path, timeline, profile, work, clean_video=work / "video.mp4",
                                  scorer=resolver._scorer(), creator=creator)
            evaluation["safety"] = safety_report(resolver)
            dump_json(evaluation, job_dir / "evaluation.json")
        except Exception as e:
            print(f"[VideoAgent] Evaluation failed: {e}")
            evaluation = {"error": str(e)}
    return {
        "job_id": job_id,
        "mode": style.mode,
        "video_path": str(video_path),
        "timeline_path": str(timeline_path),
        "timeline": timeline,
        "evaluation": evaluation,
        "safety": safety_report(resolver),
        "seconds": round(time.time() - started, 1),
    }


def compare_modes(script, profile: dict, out_dir: str | Path | None = None, **kwargs) -> dict:
    """Render personalised and generic from the same script; assets are shared via the cache."""
    base = Path(out_dir or OUTPUT_DIR / f"compare_{uuid.uuid4().hex[:8]}")
    resolver = kwargs.pop("resolver", None) or AssetResolver(CACHE_DIR)
    tts = kwargs.pop("tts", None) or KokoroTTS()
    results = {mode: generate_video(script, profile, mode=mode, out_dir=base / mode,
                                    resolver=resolver, tts=tts, **kwargs)
               for mode in ("personalised", "generic")}
    report = {mode: {"video_path": r["video_path"], "evaluation": r["evaluation"]}
              for mode, r in results.items()}
    p_eval, g_eval = results["personalised"]["evaluation"], results["generic"]["evaluation"]
    if p_eval and g_eval and "scores" in p_eval and "scores" in g_eval:
        report["comparison"] = compare(p_eval, g_eval)
    dump_json(report, base / "comparison.json")
    return report


def _load_script(path: Path, script_mode: str):
    """Accept a scripting comparison output, a bare ScriptOutput, or a production plan."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if "results" in data:
        return data["results"][script_mode]["script"], data.get("topic", "ViralHook")
    return data, data.get("title") or data.get("concept_name") or "ViralHook"


def run_job(job_file: Path) -> dict:
    """
    One server render, run in the video venv (server.py, VIDEO_PYTHON). job.json:
      {job_id, plan, mode, out_dir, title, library_dir?, scene_assets?}
    or, for a one-scene edit of a finished render (edit_video):
      {job_id, edit: {scene, kind, ...}, source_dir, out_dir}
    The creator's files come from $VIRALHOOK_WORKSPACE. Progress goes to stdout
    as "[VideoAgent] n/7 ..." lines; the result is written to <out_dir>/result.json.
    """
    from pipeline.creator_paths import CreatorPaths

    job = json.loads(job_file.read_text(encoding="utf-8"))
    paths = CreatorPaths.from_env()
    if job.get("edit"):
        result = edit_video(job["source_dir"], job["edit"], load_profile(paths), job_id=job["job_id"],
                            out_dir=job["out_dir"], creator=load_creator_visual(paths.qdrant_snapshot))
        out = {k: v for k, v in result.items() if k != "timeline"}
        dump_json(out, Path(job["out_dir"]) / "result.json")
        return out
    library = None
    if job.get("library_dir"):
        library = CreatorAssetLibrary(job["library_dir"], CACHE_DIR)
    scene_assets = job.get("scene_assets")
    result = generate_video(
        job["plan"], load_profile(paths), mode=job.get("mode", "personalised"), job_id=job["job_id"],
        out_dir=job["out_dir"], title=job.get("title") or "ViralHook",
        creator=load_creator_visual(paths.qdrant_snapshot), assets=library,
        scene_assets={int(k): v for k, v in scene_assets.items()} if scene_assets is not None else None,
    )
    out = {k: v for k, v in result.items() if k != "timeline"}
    dump_json(out, Path(job["out_dir"]) / "result.json")
    return out


def main():
    """Command line: render a video from a script file."""
    from dotenv import load_dotenv

    load_dotenv(ROOT / "module1_style_extraction" / ".env")
    load_dotenv(ROOT / ".env")

    parser = argparse.ArgumentParser(description="ViralHook video generation (Module 4)")
    parser.add_argument("--script", type=Path, default=DEFAULT_SCRIPT)
    parser.add_argument("--script-mode", default="full_pipeline",
                        help="Which result to use from a scripting comparison file")
    parser.add_argument("--mode", choices=["personalised", "generic"], default="personalised")
    parser.add_argument("--compare", action="store_true", help="Render both modes and compare")
    parser.add_argument("--no-llm", action="store_true", help="Keyword shot queries, no Ollama")
    parser.add_argument("--assets", type=Path, default=None,
                        help="Folder of creator photos (default: CREATOR_ASSETS_DIR)")
    parser.add_argument("--job", type=Path, default=None, help="Server render job file (job.json)")
    args = parser.parse_args()

    if args.job:
        result = run_job(args.job)
        print(f"[VideoAgent] done {result['video_path']}")
        return

    script, title = _load_script(args.script, args.script_mode)
    profile = load_profile()
    if args.compare:
        report = compare_modes(script, profile, use_llm=not args.no_llm, title=title,
                               assets=args.assets)
        print(json.dumps(report.get("comparison", report), indent=2))
    else:
        result = generate_video(script, profile, mode=args.mode, use_llm=not args.no_llm, title=title,
                                assets=args.assets)
        print(f"\nVideo     : {result['video_path']}\nTimeline  : {result['timeline_path']}"
              f"\nTook      : {result['seconds']}s")
        print(json.dumps(result["evaluation"], indent=2))


if __name__ == "__main__":
    main()
