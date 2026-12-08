"""
server.py — ViralHook PoC Backend
===================================
Every endpoint except /, /health and /auth/* needs a signed-in user, and works
on that user's own workspace (data/users/<id>/, see backend/workspace.py).

Endpoints:

  /auth/*                         → sign up, log in, sessions (backend/auth.py)
  /billing/*                      → plans, usage, checkout (backend/billing.py)
  /content, /publish/*, /captions → library, scheduling, captions (backend/content.py)
  Script generation, research and video renders use plan credits (402 when used up).
  GET  /health
  GET  /onboarding/profile        → reads creator_profile.json → frontend profile shape
  POST /onboarding/new-creator    → starting profile from a form (no videos yet)
  POST /onboarding/upload         → save videos, run Module 1 + 2 in background (returns job_id)
  GET  /onboarding/status/{job_id}→ extraction progress
  POST /research/trends           → Trend Agent: trending topics from real YouTube Shorts
  POST /script/generate           → Fact Agent (factual topics) + Scripting Agent: 3 hook variants, measured evaluator
  POST /research/start, /script/start → the same two as background jobs (returns jobId; the UI uses these)
  GET  /jobs/{job_id}             → status and result of such a job
  POST /export/xml                → Premiere Pro XML from production plan
  POST /assets/upload             → save the creator's photos for a video (returns library_id)
  GET  /assets/{lib}/file/{name}  → one uploaded photo
  POST /assets/match              → SigLIP suggestion per scene, for the creator to review (E3)
  POST /video/generate            → Video Agent: start a render job (returns job_id)
  GET  /video/status/{job_id}     → job progress, timeline + evaluation when done
  GET  /video/file/{job_id}       → the rendered MP4

Run:
  module1_style_extraction\\venv\\Scripts\\python.exe -m uvicorn server:app --reload --port 8000
"""

import os
import sys
import csv
import hashlib
import json
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Literal, Optional

from fastapi import Depends, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from dotenv import load_dotenv

# ── Paths & env ───────────────────────────────────────────────────────────────
ROOT = Path(__file__).parent.resolve()
sys.path.insert(0, str(ROOT))

load_dotenv(ROOT / "module1_style_extraction" / ".env")
load_dotenv(ROOT / ".env")

from backend import auth, billing, content  # noqa: E402
from backend.billing import Meter, metered  # noqa: E402
from backend.config import get_settings  # noqa: E402
from backend.db import get_db, migrate  # noqa: E402
from backend.models import User  # noqa: E402
from backend.workspace import Workspace, child_dir, current_workspace  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

# ── App ───────────────────────────────────────────────────────────────────────
@asynccontextmanager
async def _lifespan(_app: FastAPI):
    migrate()   # create / upgrade the product database (SQLite in development)
    yield


app = FastAPI(title="ViralHook API", version="0.2.0", lifespan=_lifespan)
auth.install_origin_guard(app)   # registered first, so it runs inside CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_settings().allowed_origins),
    allow_credentials=True,          # session cookies
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(auth.router)
app.include_router(billing.router)
app.include_router(content.router)


# ══════════════════════════════════════════════════════════════════════════════
# HELPERS
# ══════════════════════════════════════════════════════════════════════════════

def _parse_timecode(tc: str):
    '''"0:05-0:10" → ("00:05", "00:10").'''
    m = re.match(r"(\d+):(\d+)\s*[-–]\s*(\d+):(\d+)", tc.strip())
    if not m:
        return "00:00", "00:05"
    sm, ss, em, es = m.groups()
    return f"{int(sm):02d}:{int(ss):02d}", f"{int(em):02d}:{int(es):02d}"


def _scene_to_frontend(scene, index: int, total: int) -> dict:
    """One script scene in the shape the frontend uses."""
    s = scene if isinstance(scene, dict) else scene.model_dump()
    start, end = _parse_timecode(s.get("timecode", f"0:0{index*5}-0:0{(index+1)*5}"))
    _segments = ["HOOK", "SETUP", "MAIN POINT", "EVIDENCE", "CONCLUSION"]
    segment = _segments[min(index, len(_segments) - 1)] if total <= 5 else _segments[int((index / max(total - 1, 1)) * 4)]
    clip = s.get("clip_idea", "")
    if "talking" in clip.lower() or "face" in clip.lower():
        shot = "Close-up talking head"
    elif "screen" in clip.lower() or "code" in clip.lower():
        shot = "Screen recording"
    else:
        shot = "Medium shot"
    return {
        "id": f"s{index+1}",
        "startTime": start,
        "endTime": end,
        "segment": segment,
        "voiceover": s.get("voiceover", ""),
        "caption": s.get("caption", ""),
        "shot": shot,
        "visual": clip,
    }


def _score_pct(scores: dict, key: str) -> Optional[int]:
    """Evaluator 0-10 → 0-100. None stays None (metric could not be measured)."""
    value = scores.get(key)
    if value is None:
        return None
    return max(0, min(100, round(float(value) * 10)))


def _script_to_variant(script, metadata: dict, topic: str, index: int) -> dict:
    """Map a scripting_agent result to the variant card the frontend renders."""
    s = script if isinstance(script, dict) else script.model_dump()
    scenes_raw = s.get("scenes", [])
    scenes = [_scene_to_frontend(sc, i, len(scenes_raw)) for i, sc in enumerate(scenes_raw)]
    scores = metadata.get("evaluator_scores") or {}
    mode = metadata.get("mode", "full_pipeline")
    return {
        "id": f"sv_{index + 1}" if mode == "full_pipeline" else f"{mode}_{index + 1}",
        "label": f"VARIANT {chr(ord('A') + index)}",
        "topic": topic,
        "hook": scenes[0]["voiceover"] if scenes else "",
        "hookType": s.get("hook_type", "Bold Claim"),
        "structure": metadata.get("structure", ""),
        # All measured by the evaluator; None = not measurable (e.g. no transcripts yet)
        "styleConsistency":   _score_pct(scores, "style_match"),
        "hookAlignment":      _score_pct(scores, "hook_strength"),
        "structureAlignment": _score_pct(scores, "structure"),
        "timingFit":          _score_pct(scores, "timing"),
        "overall":            _score_pct(scores, "overall"),
        "languageOk":         scores.get("language_ok", True),
        "scenes": scenes,
        "mode": mode,
        "regenTriggered": metadata.get("regen_triggered", False),
        "evaluatorScores": scores,
        "feedback": scores.get("feedback", []),
        # Web facts behind the script and which claims they support (pipeline/agents/fact_agent.py)
        "facts": metadata.get("facts"),
    }


def _raw_profile_to_frontend(raw: dict, handle: str = "", niche: str = "", meta: dict | None = None,
                             counts: dict | None = None, analyzed: int | None = None) -> dict:
    """
    Translate creator_profile.json (Module 1 output) → frontend CreatorProfile shape.
    Matches the shape used by DashboardScreen and ExperiencedCreatorScreen.
    `meta` (creator_meta.json: name, handle, niche, type) fills what the
    request does not give; `counts` are the content library's status counts.
    """
    meta = meta or {}
    counts = counts or {}
    handle = handle or meta.get("handle", "")
    niche = niche or meta.get("niche", "")
    hooks = raw.get("signature_hooks", [])
    dominant_hook = hooks[0] if hooks else "Contrarian"

    structure = raw.get("typical_structure", "Hook → Problem → Solution")

    style_summary = raw.get("content_style_summary", "")
    if not style_summary:
        tone   = raw.get("dominant_tone", "")
        pacing = raw.get("avg_pacing", "")
        style_summary = f"{tone} tone, {pacing} pacing. Extracted from transcript analysis."

    resolved_niche  = niche  or raw.get("creator_niche", "Tech")
    resolved_handle = handle or "@creator"
    if not resolved_handle.startswith("@"):
        resolved_handle = "@" + resolved_handle

    name = meta.get("name") or resolved_handle.lstrip("@").replace("_", " ").title()
    creator_type = meta.get("type") or ("new" if raw.get("_source") == "new_creator" else "experienced")
    if analyzed is None:
        analyzed = raw.get("_analyzed_videos", 0)

    return {
        "id": "cp_real",
        "type": creator_type,
        "name": name,
        "handle": resolved_handle,
        "niche": resolved_niche,
        "dominantHookType": dominant_hook,
        "dominantStructure": structure,
        "styleSummary": style_summary,
        "contentPreferences": meta.get("contentPreferences", ""),
        "analyzedVideos": analyzed,
        "drafts": counts.get("Draft", 0),
        "scheduled": counts.get("Scheduled", 0),
        "published": counts.get("Published", 0),
        "pocNote": creator_type == "experienced",
        # Pass raw profile through so frontend can show extra detail if needed
        "rawProfile": raw,
    }


# ══════════════════════════════════════════════════════════════════════════════
# REQUEST SCHEMAS
# ══════════════════════════════════════════════════════════════════════════════

class ResearchRequest(BaseModel):
    """Request body of the trend research endpoints."""

    niche: str = "Tech"
    # None = automatic: ("en", "ur") for a creator with Roman Urdu transcripts, else TREND_LANGUAGES
    languages: Optional[List[str]] = None


class NewCreatorRequest(BaseModel):
    """Request body that sets up a creator without videos."""

    name: str
    handle: str
    niche: str
    contentPreferences: str = ""

class ScriptRequest(BaseModel):
    """Request body of the script endpoints."""

    topic: str
    niche: Optional[str] = "Tech"
    trend: Optional[dict] = None   # research topic card: why_trending, suggested_angle, evidence
    # how much the writer knows about the creator (scripting_agent.MODES)
    mode: Literal["full_pipeline", "retrieval_only", "no_history"] = "full_pipeline"

class ExportXMLRequest(BaseModel):
    """Request body of the Premiere XML export."""

    plan: dict

class VideoRequest(BaseModel):
    """Request body that starts a video render."""

    plan: dict                       # production plan { title, scenes[] } or a ScriptOutput
    mode: str = "personalised"       # "personalised" | "generic" (baseline)
    assetLibraryId: Optional[str] = None            # from /assets/upload
    sceneAssets: Optional[dict[str, Optional[str]]] = None   # reviewed: scene index → photo name | null


class VideoEditRequest(BaseModel):
    """Request body that changes one scene of a finished video."""

    jobId: str                       # the finished render to change
    scene: int                       # scene index in its timeline
    kind: str                        # "swap" | "text"
    option: Optional[str] = None     # swap: visual_options.OPTION_IDS
    description: Optional[str] = Field(default=None, max_length=400)   # swap: custom / suggestion
    voiceover: Optional[str] = Field(default=None, max_length=1200)    # text edits
    caption: Optional[str] = Field(default=None, max_length=300)
    visual: Optional[str] = Field(default=None, max_length=400)


class VisualOptionsRequest(BaseModel):
    """Request body that asks for "swap visual" choices."""

    jobId: str
    scene: int
    suggest: bool = True             # also ask the LLM for 3 scene-specific ideas


class AssetMatchRequest(BaseModel):
    """Request body that matches uploaded photos to scenes."""

    libraryId: str
    plan: dict


# ══════════════════════════════════════════════════════════════════════════════
# ROUTES
# ══════════════════════════════════════════════════════════════════════════════

@app.get("/")
def root():
    """This is the API only; the UI is the Vite app (npm run dev → localhost:5173)."""
    return {"service": "ViralHook API", "ui": "http://localhost:5173", "docs": "/docs", "health": "/health"}


@app.get("/health")
def health():
    """Is the server up, and which LLM provider does it use?"""
    return {
        "status": "ok",
        "llm_provider": os.getenv("LLM_PROVIDER", "ollama"),
        "groq_key_set": bool(os.getenv("GROQ_API_KEY")),
    }


# ── Task 1: Creator Profile ───────────────────────────────────────────────────

@app.get("/onboarding/profile")
def get_creator_profile(handle: str = "", niche: str = "", ws: Workspace = Depends(current_workspace),
                        user: User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    """
    GET /onboarding/profile?handle=@creator&niche=Tech

    Reads the real creator_profile.json produced by Module 1 pipeline
    and returns it in the shape expected by the frontend DashboardScreen.

    Called by:
      - api.js processCreatorVideos() after mock steps complete
      - Any page refresh that needs to reload the profile
    """
    paths = ws.creator
    if not paths.text_profile.exists():
        raise HTTPException(status_code=404, detail="No creator profile yet. Upload your videos to build one.")

    with open(paths.text_profile, "r", encoding="utf-8") as f:
        raw = json.load(f)
    # Module 2's measured visual/audio stats (shot length, wpm, energy) when available
    if paths.multimodal_profile.exists():
        with open(paths.multimodal_profile, "r", encoding="utf-8") as f:
            multimodal = json.load(f)
        for key in ("visual_analysis", "audio_analysis", "_analyzed_videos"):
            if key in multimodal:
                raw[key] = multimodal[key]

    analyzed = raw.get("_analyzed_videos")
    if analyzed is None and paths.input_videos.exists():
        analyzed = sum(1 for p in paths.input_videos.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS)
    profile = _raw_profile_to_frontend(raw, handle=handle, niche=niche, meta=ws.read_meta(),
                                       counts=content.status_counts(db, user.id), analyzed=analyzed or 0)
    return {"profile": profile}


DEFAULT_NEW_HOOKS = ["Curiosity Gap", "Bold Claim", "Contrarian"]


def _new_creator_profile(body: "NewCreatorRequest") -> dict:
    """creator_profile.json (Module 1 shape) for a creator with no videos yet."""
    niche = body.niche.strip()
    prefs = body.contentPreferences.strip()
    # Short phrases from what they want to make → recurring topics (research queries, creator fit)
    phrases = [p.strip(" .") for p in re.split(r"[,.;\n]| and ", prefs) if 1 <= len(p.split()) <= 6]
    return {
        "creator_niche": niche,
        "signature_hooks": DEFAULT_NEW_HOOKS,
        "dominant_tone": "",
        "avg_pacing": "",
        "typical_structure": "Hook → Context → Takeaway",
        "target_audience": f"Viewers interested in {niche}",
        "recurring_topics": list(dict.fromkeys([niche] + phrases))[:5],
        "content_style_summary": prefs or (f"New {niche} creator. Upload a few videos and scripts will "
                                           "start matching your real style."),
        "visual_style_suggestions": [],
        "_source": "new_creator",
        "_analyzed_videos": 0,
    }


@app.post("/onboarding/new-creator")
def onboarding_new_creator(body: NewCreatorRequest, ws: Workspace = Depends(current_workspace),
                           user: User = Depends(auth.get_current_user), db: Session = Depends(get_db)):
    """
    POST /onboarding/new-creator  { name, handle, niche, contentPreferences }

    For a creator with no videos yet: a starting profile from the form, so
    research and scripting work at once. An existing profile is archived
    (restorable), exactly as when videos are uploaded again.
    """
    if not body.name.strip() or not body.handle.strip() or not body.niche.strip():
        raise HTTPException(status_code=422, detail="Name, handle and niche are required.")
    with _profile_lock:
        if any(j["status"] in ("queued", "running") and j["ownerId"] == user.id for j in _profile_jobs.values()):
            raise HTTPException(status_code=409, detail="Your profile is being built from your videos.")
    handle = "@" + body.handle.strip().lstrip("@")
    ws.archive_profile(time.strftime("%Y%m%d-%H%M%S"))
    raw = _new_creator_profile(body)
    ws.creator.text_profile.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
    meta = ws.write_meta(name=body.name.strip(), handle=handle, niche=body.niche.strip(),
                         contentPreferences=body.contentPreferences.strip(), type="new")
    return {"profile": _raw_profile_to_frontend(raw, meta=meta, counts=content.status_counts(db, user.id),
                                                analyzed=0)}


# ── Profile extraction from uploaded videos ──────────────────────────────────
# mode "replace": the profile is built from the uploaded videos only. The previous
# videos, ChromaDB and profiles move to <workspace>/archive/<timestamp>/.
# mode "add": the uploaded videos join the ones already there. Only the new ones are
# analysed (--add); the profile is then built from all of them. A copy goes to archive/.
# Either way the previous profile is restored if extraction fails. Module 1
# and Module 2 run as their own CLI subprocesses with VIRALHOOK_WORKSPACE set
# to the user's folder, on the GPU worker thread shared with video renders.

MODULE1_DIR = ROOT / "module1_style_extraction"
MODULE2_DIR = ROOT / "module2_multimodal_rag"
VIDEO_EXTENSIONS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
MAX_CAPTIONS_BYTES = 1_000_000                               # captions.csv with the videos
MAX_UPLOAD_VIDEOS = int(os.getenv("MAX_UPLOAD_VIDEOS", "10"))  # per upload; env override for experiments
MAX_PROFILE_VIDEOS = 50                                      # in one profile, after adding

PROFILE_STEPS = [
    {"id": 1, "label": "Uploading videos"},
    {"id": 2, "label": "Transcribing & extracting text style (Module 1)"},
    {"id": 3, "label": "Building creator knowledge base"},
    {"id": 4, "label": "Visual & audio analysis (Module 2)"},
    {"id": 5, "label": "Generating creator profile"},
]

_profile_jobs: dict = {}
_profile_lock = threading.Lock()


def _update_profile_job(job_id: str, **fields):
    """Change fields of a profile job (thread-safe)."""
    with _profile_lock:
        _profile_jobs[job_id].update(fields)


def _owned(jobs: dict, lock, job_id: str, user: User) -> dict:
    """A copy of the user's own job; someone else's job looks exactly like a missing one."""
    with lock:
        job = jobs.get(job_id)
        return dict(job) if job and job.get("ownerId") == user.id else {}


# Module 1 prints "STAGE 2 — Profile Extraction (Video 1/3)"; Module 2 prints
# a rule "Video 1/3: name.mp4" per video and "Synthesising ..." at the end.
_M1_STAGE = re.compile(r"STAGE (\d) — ([^(\n]+?)\s*\(Video (\d+)/(\d+)\)")
_M2_VIDEO = re.compile(r"Video (\d+)/(\d+): (\S+)")


def _run_module(job_id: str, cmd: list, cwd: Path, on_line, ws: Workspace):
    """Run a module as a subprocess and pass each output line to on_line."""
    env = {**os.environ, "PYTHONUNBUFFERED": "1", "COLUMNS": "200", "NO_COLOR": "1", **ws.subprocess_env()}
    log = []
    proc = subprocess.Popen(cmd, cwd=str(cwd), env=env, text=True, encoding="utf-8",
                            errors="replace", stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        log = (log + [line])[-40:]
        _update_profile_job(job_id, log=log)
        on_line(line)
    if proc.wait() != 0:
        tail = "\n".join(log[-8:])
        raise RuntimeError(f"{cmd[2]} exited with code {proc.returncode}:\n{tail}")


def _forget_open_chroma():
    """chromadb keeps databases open by path: without this, scripts would go on using the
    replaced profile's videos until the server restarts."""
    try:
        from chromadb.api.client import SharedSystemClient
        SharedSystemClient.clear_system_cache()
    except (ImportError, AttributeError) as e:
        print(f"[Onboarding] ChromaDB cache not cleared ({e})")


def _file_hash(file) -> str:
    """SHA-256 of an open file, which is rewound afterwards."""
    file.seek(0)
    digest = hashlib.file_digest(file, "sha256").hexdigest()
    file.seek(0)
    return digest


def _without_known_videos(uploads: list, folder: Path) -> list:
    """The uploads that are not already in the folder (same content, any name)."""
    known = set()
    for path in folder.iterdir():
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            with open(path, "rb") as f:
                known.add(_file_hash(f))
    fresh = []
    for up in uploads:
        digest = _file_hash(up.file)
        if digest not in known:
            known.add(digest)
            fresh.append(up)
    return fresh


def _save_captions(folder: Path, data: bytes) -> None:
    """Save captions.csv, keeping the captions of videos that were there before."""
    from module1_style_extraction.profile_stats import load_captions

    path = folder / "captions.csv"
    old = load_captions(folder)
    path.unlink(missing_ok=True)      # the backup may share this file (hard link)
    path.write_bytes(data)
    if old:
        merged = {**old, **load_captions(folder)}
        with open(path, "w", encoding="utf-8", newline="") as f:
            csv.writer(f).writerows([("file", "caption"), *merged.items()])


def _run_profile_job(job_id: str, archive: Path, ws: Workspace, add: bool = False):
    """Background job: run Modules 1 and 2; restore the old profile if they fail."""
    _update_profile_job(job_id, status="running", step=2, stepLabel=PROFILE_STEPS[1]["label"],
                        detail="Loading Whisper + LLM…")

    def module1_line(line: str):
        """Turn a line of Module 1's output into progress."""
        m = _M1_STAGE.search(line)
        if m:
            stage, name, i, n = m.groups()
            step = 3 if stage == "3" else 2
            _update_profile_job(job_id, step=step, stepLabel=PROFILE_STEPS[step - 1]["label"],
                                detail=f"Video {i}/{n} — {name.strip()}")
        elif "STAGE 4" in line:
            _update_profile_job(job_id, step=3, stepLabel=PROFILE_STEPS[2]["label"],
                                detail="RAG synthesis of the text profile")

    def module2_line(line: str):
        """Turn a line of Module 2's output into progress."""
        m = _M2_VIDEO.search(line)
        if m:
            i, n, name = m.groups()
            _update_profile_job(job_id, step=4, stepLabel=PROFILE_STEPS[3]["label"],
                                detail=f"Video {i}/{n} — {name} (CLIP, shots, audio)")
        elif "Synthesising Multimodal" in line:
            _update_profile_job(job_id, step=5, stepLabel=PROFILE_STEPS[4]["label"],
                                detail="Merging text + visual + audio stats")

    flags = ["--add"] if add else []
    try:
        _run_module(job_id, [sys.executable, "-u", "main.py", *flags], MODULE1_DIR, module1_line, ws)
        _update_profile_job(job_id, step=4, stepLabel=PROFILE_STEPS[3]["label"],
                            detail="Loading CLIP…")
        _run_module(job_id, [sys.executable, "-u", "module2_multimodal_rag/main.py", *flags], ROOT,
                    module2_line, ws)
        if not ws.creator.text_profile.exists():
            raise RuntimeError("Module 1 finished but creator_profile.json was not written.")
        _forget_open_chroma()
        _update_profile_job(job_id, status="done", step=len(PROFILE_STEPS), detail="")
    except Exception as e:
        ws.restore_profile(archive)
        _forget_open_chroma()
        _update_profile_job(job_id, status="error",
                            error=f"{e}\n(Previous creator profile restored.)")


@app.post("/onboarding/upload")
def onboarding_upload(files: List[UploadFile] = File(...),
                      handle: str = Form(""), niche: str = Form(""), mode: str = Form("replace"),
                      user: User = Depends(auth.get_current_user),
                      ws: Workspace = Depends(current_workspace)):
    """
    POST /onboarding/upload  multipart: files[], handle, niche, mode

    mode "replace" (default) builds the profile from these videos only; "add" keeps the
    current videos and adds these (videos it already has are skipped).

    files may include one captions.csv (columns: file, caption) with the
    creator's caption for each video; Module 1 uses it as each video's title.
    Saves the videos as the user's input_videos/ and starts Module 1 +
    Module 2 in the background. Poll /onboarding/status/{job_id}; when done,
    GET /onboarding/profile returns the freshly extracted profile.
    """
    videos = [f for f in files if Path(f.filename or "").suffix.lower() in VIDEO_EXTENSIONS]
    captions = next((f for f in files if Path(f.filename or "").suffix.lower() == ".csv"), None)
    if not videos:
        raise HTTPException(status_code=400, detail="Upload at least one video "
                            f"({', '.join(sorted(VIDEO_EXTENSIONS))}).")
    if len(videos) > MAX_UPLOAD_VIDEOS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_UPLOAD_VIDEOS} videos.")
    if mode not in ("replace", "add"):
        raise HTTPException(status_code=422, detail="mode must be 'replace' or 'add'.")
    input_dir = ws.creator.input_videos
    current = [p.name for p in input_dir.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS] if input_dir.is_dir() else []
    add = mode == "add" and bool(current) and ws.has_profile()
    if add:
        videos = _without_known_videos(videos, input_dir)
        if not videos:
            raise HTTPException(status_code=400, detail="These videos are already in your profile.")
        if len(current) + len(videos) > MAX_PROFILE_VIDEOS:
            raise HTTPException(status_code=400, detail=f"A profile can have at most {MAX_PROFILE_VIDEOS} videos; "
                                f"yours has {len(current)}.")
    with _profile_lock:
        if any(j["status"] in ("queued", "running") and j["ownerId"] == user.id
               for j in _profile_jobs.values()):
            raise HTTPException(status_code=409, detail="Your profile is already being built.")
        job_id = uuid.uuid4().hex[:12]
        _profile_jobs[job_id] = {"jobId": job_id, "ownerId": user.id, "status": "queued", "step": 1,
                                 "stepLabel": PROFILE_STEPS[0]["label"], "detail": "",
                                 "steps": PROFILE_STEPS, "log": [],
                                 "handle": handle, "niche": niche}

    stamp = time.strftime("%Y%m%d-%H%M%S")
    archive = ws.backup_profile(stamp) if add else ws.archive_profile(stamp)
    # uploads are numbered; added ones continue after the highest number in use
    used = [int(m[1]) for name in current if (m := re.match(r"(\d{1,3})_", name))] if add else []
    first = max([len(current), *used]) + 1 if add else 1
    ws.write_meta(handle=("@" + handle.strip().lstrip("@")) if handle.strip() else "", niche=niche.strip(),
                  name=user.name, type="experienced")
    try:
        input_dir.mkdir(parents=True, exist_ok=add)
        for i, up in enumerate(videos, start=first):
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(up.filename).name)
            with open(input_dir / f"{i:02d}_{safe}", "wb") as out:
                shutil.copyfileobj(up.file, out)
        if captions is not None:   # read by module1_style_extraction/profile_stats.load_captions
            data = captions.file.read(MAX_CAPTIONS_BYTES + 1)
            if len(data) <= MAX_CAPTIONS_BYTES:
                _save_captions(input_dir, data)
    except Exception as e:
        ws.restore_profile(archive)
        _update_profile_job(job_id, status="error", error=f"Saving uploads failed: {e}")
        raise HTTPException(status_code=500, detail=f"Saving uploads failed: {e}")
    _update_profile_job(job_id, detail=f"{len(videos)} video(s) saved")

    _video_executor.submit(_run_profile_job, job_id, archive, ws, add)
    return {"jobId": job_id, "steps": PROFILE_STEPS}


@app.get("/onboarding/status/{job_id}")
def onboarding_status(job_id: str, user: User = Depends(auth.get_current_user)):
    """Progress (step, detail, last log lines); status done → fetch /onboarding/profile."""
    job = _owned(_profile_jobs, _profile_lock, job_id, user)
    job.pop("ownerId", None)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown profile job.")
    return job


# ── Task 2: Research (real YouTube Shorts data) ───────────────────────────────

TREND_TYPE_LABELS = {"trend": "Trending now", "emerging": "Emerging", "evergreen": "Evergreen",
                     "topic": "Popular topic"}


def _evidence_line(e: dict) -> str:
    """One evidence video as a readable signal. Views / outlier can be unknown (None)."""
    parts = [f"\"{(e.get('title') or '')[:70]}\"", f"— {e.get('channel') or 'unknown channel'}"]
    if e.get("views") is not None:
        parts.append(f"· {e['views']:,} views")
    if e.get("outlier") is not None:
        basis = "their usual" if e.get("channel_median_views") else "subs"
        parts.append(f"({e['outlier']:.1f}× {basis})")
    if e.get("url"):
        parts.append(f"· {e['url']}")
    return " ".join(parts)


def _trend_to_frontend(trend: dict, index: int, niche: str) -> dict:
    """Map a research_agent trend to the topic card shape the frontend renders."""
    summary = trend.get("data_summary") or trend.get("why_trending") or ""
    signals = ([summary] if summary else []) + [_evidence_line(e) for e in trend.get("evidence", [])[:3]]
    trend_type = trend.get("trend_type", "topic")
    return {
        "id": f"t{index + 1}",
        "topic": trend["topic"],
        "niche": niche,
        # Both scores are measured (0-1), shown as /100 in the UI
        "trendScore": round(trend["trend_score"] * 100),
        "creatorFit": round(trend["creator_fit"] * 100),
        "signals": signals,
        "whyThis": trend.get("suggested_angle") or trend.get("why_trending") or summary,
        "lowConfidence": trend.get("low_confidence", True),
        "evidence": trend.get("evidence", []),
        "trendType": trend_type,
        "trendLabel": TREND_TYPE_LABELS.get(trend_type, trend_type.replace("_", " ").title()),
        "growthRatio": trend.get("growth_ratio"),
        "videoCount": trend.get("video_count"),
        "channelCount": trend.get("channel_count"),
        "platform": trend.get("platform"),
    }


def _safe_trends(trends: list[dict]) -> list[dict]:
    """Guard rails: trends come from real posts; drop the ones a creator mustn't be offered."""
    from pipeline.safety import blocklist_check

    kept = []
    for t in trends:
        text = " ".join(str(t.get(k) or "") for k in ("topic", "why_trending", "suggested_angle", "data_summary"))
        verdict = blocklist_check(text)
        if verdict.ok:
            kept.append(t)
        else:
            print(f"[Safety] trend dropped ({verdict.category}): {t.get('topic')!r}")
    return kept


def _research_languages(ws: Workspace) -> list[str] | None:
    """("en", "ur") when the creator speaks Urdu (Module 1 stored Roman Urdu transcripts), else None."""
    try:
        from pipeline.agents.scripting_agent import load_creator_examples
        if any(e.get("transcript_roman") for e in load_creator_examples(ws.creator)):
            return ["en", "ur"]
    except Exception as e:       # research must not fail because ChromaDB could not be read
        print(f"[research] creator language check skipped: {e}")
    return None


@app.post("/research/trends")
def research_trends(body: ResearchRequest, ws: Workspace = Depends(current_workspace),
                    meter: Meter = Depends(metered("research"))):
    """
    POST /research/trends  { niche: string }

    Runs the Research Agent: real YouTube Shorts → outlier/velocity scoring →
    MiniLM clustering → local-LLM labels. Scores come from measured data only.

    Returns: { topics: [ { id, topic, niche, trendScore, creatorFit, signals,
                           whyThis, lowConfidence, evidence } ], queries }
    """
    from pipeline.agents.research_agent import run_research

    creator_profile = {}
    if ws.creator.text_profile.exists():
        with open(ws.creator.text_profile, "r", encoding="utf-8") as f:
            creator_profile = json.load(f)

    try:
        from pipeline.agents.scripting_agent import load_video_topics
        creator_profile["video_topics"] = load_video_topics(ws.creator)
    except Exception as e:       # research still works from recurring_topics
        print(f"[research] past video topics not loaded: {e}")

    languages = body.languages or _research_languages(ws)
    try:
        result = run_research(creator_profile, body.niche, languages=languages)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Research failed: {e}")

    if not result["trends"]:
        raise HTTPException(status_code=503, detail=result["error"] or "No trends found.")

    meter.charge(note=body.niche or "")   # only successful research uses a credit
    return {
        "topics": [_trend_to_frontend(t, i, body.niche) for i, t in enumerate(_safe_trends(result["trends"]))],
        "queries": result["queries"],
        "source": result.get("source"),
        "languages": languages or None,
    }


# ── Script Generation ─────────────────────────────────────────────────────────

def _guard_text(text: str, use_llm: bool = True):
    """Guard rail layer 1 (pipeline/safety.py): 422 with the reason when the text is refused."""
    from pipeline.safety import check_text

    verdict = check_text(text, use_llm=use_llm)
    if not verdict.ok:
        print(f"[Safety] request blocked ({verdict.source}, {verdict.category}): {verdict.reason}")
        raise HTTPException(status_code=422, detail=verdict.message)
    return verdict


@app.post("/script/generate")
def generate_scripts(body: ScriptRequest, ws: Workspace = Depends(current_workspace),
                     meter: Meter = Depends(metered("script"))):
    """POST /script/generate  { topic, niche, trend? } — see _generate_scripts"""
    return _generate_scripts(body, ws, meter)


def _generate_scripts(body: ScriptRequest, ws: Workspace, meter: Meter, on_progress=None) -> dict:
    """
    Runs the content graph (pipeline/graph.py) for the chosen topic: the Fact
    Agent when the topic is factual, then the Scripting Agent's full pipeline once per creator signature hook
    → 3 variants. Each is written in the creator's voice (real transcripts as
    examples), scored by the measured evaluator (style, timing, structure,
    hook rubric) and rewritten with concrete feedback when below threshold.

    `trend` is an optional research topic card (why_trending, suggested_angle,
    evidence) that gives the writer trend context.

    `mode` "retrieval_only" or "no_history" writes the same variants with less
    knowledge of the creator, for comparison. Facts, safety and scoring stay the same.
    """
    from pipeline.agents.scripting_agent import REGEN_THRESHOLD
    from pipeline.graph import run_content_graph
    from pipeline.local_llm import LocalLLMError
    from pipeline.safety import SafetyBlocked

    if not ws.creator.text_profile.exists():
        raise HTTPException(status_code=400,
                            detail="No creator profile yet. Upload your videos to build one.")
    with open(ws.creator.text_profile, "r", encoding="utf-8") as f:
        creator_profile = json.load(f)

    trend = body.trend or {}
    _guard_text("\n".join(str(x) for x in (body.topic, trend.get("title"), trend.get("suggested_angle")) if x))
    try:
        results = run_content_graph(creator_profile, body.topic, body.trend, niche=body.niche or "",
                                    paths=ws.creator, on_progress=on_progress, mode=body.mode)["scripts"]
    except SafetyBlocked as e:
        raise HTTPException(status_code=422, detail=str(e))
    except LocalLLMError as e:
        raise HTTPException(status_code=503, detail=f"LLM unavailable: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Script generation failed: {e}")

    variants = [_script_to_variant(script, meta, body.topic, i)
                for i, (script, meta) in enumerate(results)]
    meter.charge(note=body.topic)   # only a successful generation uses a credit
    passing = REGEN_THRESHOLD * 10
    return {
        "failed": all(v["overall"] is not None and v["overall"] < passing for v in variants),
        "variants": variants,
    }


# ── Research / scripts as background jobs ─────────────────────────────────────
# Both take minutes. As one long silent request the browser drops them when the
# network changes (Firefox does, even for localhost, when the Wi-Fi reconnects)
# and the finished result is lost. So the UI starts a job and polls /jobs/{id}.

AGENT_JOB_KEEP_S = 3600                # finished jobs stay readable this long
_agent_jobs: dict = {}
_agent_lock = threading.Lock()
_agent_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent")


def _run_agent_job(job_id: str, run, body: BaseModel, ws: Workspace, user_id: str, kind: str, bind):
    """Background job: run an agent and keep its result or error for polling."""
    def on_progress(step: int, detail: str = ""):
        """Save the current step for polling."""
        with _agent_lock:
            _agent_jobs[job_id].update(step=step, detail=detail)

    try:
        with Session(bind=bind) as db:   # the request's own session is closed by now
            outcome = {"status": "done", "result": run(body, ws, Meter(db, user_id, kind), on_progress)}
    except HTTPException as e:
        outcome = {"status": "error", "error": e.detail, "httpStatus": e.status_code}
    except Exception as e:
        outcome = {"status": "error", "error": f"{kind.capitalize()} failed: {e}", "httpStatus": 500}
    with _agent_lock:
        _agent_jobs[job_id].update(outcome, finishedAt=time.time())


def _start_agent_job(run, body: BaseModel, ws: Workspace, meter: Meter) -> dict:
    """run(body, ws, meter, on_progress) in the background. Asking again while the same
    request is still running returns that job, so a retry never pays twice."""
    request_key = (meter.user_id, meter.meter, body.model_dump_json())
    with _agent_lock:
        for old_id, job in list(_agent_jobs.items()):
            if job["status"] == "running" and job["requestKey"] == request_key:
                return {"jobId": old_id}
            if job["status"] != "running" and time.time() - job["finishedAt"] > AGENT_JOB_KEEP_S:
                del _agent_jobs[old_id]
        job_id = uuid.uuid4().hex[:12]
        _agent_jobs[job_id] = {"ownerId": meter.user_id, "requestKey": request_key, "status": "running"}
    _agent_executor.submit(_run_agent_job, job_id, run, body, ws, meter.user_id, meter.meter,
                           meter.db.get_bind())
    return {"jobId": job_id}


@app.post("/research/start")
def research_start(body: ResearchRequest, ws: Workspace = Depends(current_workspace),
                   meter: Meter = Depends(metered("research"))):
    """POST /research/trends as a background job → { jobId }"""
    return _start_agent_job(lambda b, w, m, _progress: research_trends(b, w, m), body, ws, meter)


@app.post("/script/start")
def script_start(body: ScriptRequest, ws: Workspace = Depends(current_workspace),
                 meter: Meter = Depends(metered("script"))):
    """POST /script/generate as a background job → { jobId }"""
    return _start_agent_job(_generate_scripts, body, ws, meter)


@app.get("/jobs/{job_id}")
def agent_job(job_id: str, user: User = Depends(auth.get_current_user)):
    """→ { status: running | done | error, step?, detail?, result?, error?, httpStatus? }"""
    job = _owned(_agent_jobs, _agent_lock, job_id, user)
    if not job:
        raise HTTPException(status_code=404, detail="The server restarted and lost this request. Please try again.")
    return {k: job[k] for k in ("status", "step", "detail", "result", "error", "httpStatus") if k in job}


# ── XML Export ────────────────────────────────────────────────────────────────

@app.post("/export/xml")
def export_xml(body: ExportXMLRequest, user: User = Depends(auth.get_current_user)):
    """
    POST /export/xml  { plan: { title, scenes[] } }

    Converts the production plan into a real Adobe Premiere Pro XMEML file
    using the existing json_to_premiere_xml.py pipeline module.
    """
    try:
        from pipeline.json_to_premiere_xml import build_xml, prettify_xml

        plan   = body.plan
        title  = plan.get("title", "ViralHook_Script")
        scenes = plan.get("scenes", [])

        if not scenes:
            raise HTTPException(status_code=400, detail="No scenes in production plan.")

        xml_scenes = [
            {
                "timecode":  f"{sc.get('startTime', '0:00')}-{sc.get('endTime', '0:05')}",
                "clip_idea": sc.get("visual", ""),
                "caption":   sc.get("caption", ""),
                "voiceover": sc.get("voiceover", ""),
            }
            for sc in scenes
        ]

        root    = build_xml(project_name=title, scenes=xml_scenes)
        xml_str = prettify_xml(root)
        return {"xml": xml_str}

    except HTTPException:
        raise
    except ImportError as e:
        raise HTTPException(status_code=500, detail=f"Pipeline import error: {e}")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


# ── Video Generation ──────────────────────────────────────────────────────────
# Renders take minutes and share one GPU, so jobs run one at a time on a
# single worker thread and the frontend polls /video/status/{job_id}.

_video_jobs: dict = {}
_video_lock = threading.Lock()
_video_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video")


def _update_job(job_id: str, **fields):
    """Change fields of a video job (thread-safe)."""
    with _video_lock:
        _video_jobs[job_id].update(fields)


# ── Creator photos (E3): upload → SigLIP suggestions → creator review ─────────

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".jfif", ".bmp"}
MAX_UPLOAD_PHOTOS = 40
_asset_libraries: dict = {}            # library folder → CreatorAssetLibrary (embeddings stay in memory)
_asset_lock = threading.Lock()
_siglip = None                         # one SigLIP encoder shared by all libraries


def _library_dir(ws: Workspace, library_id: str) -> Path:
    """The user's own photo library; another user's id is simply unknown."""
    if not re.fullmatch(r"[0-9a-f]{12}", library_id or ""):
        raise HTTPException(status_code=400, detail="Bad asset library id.")
    folder = child_dir(ws.assets_dir, library_id)
    if folder is None:
        raise HTTPException(status_code=404, detail="Unknown asset library.")
    return folder


def _get_library(ws: Workspace, library_id: str):
    """CreatorAssetLibrary for an uploaded set (cached, so photos are embedded once)."""
    global _siglip
    from pipeline.agents.video_agent import CACHE_DIR
    from pipeline.video.creator_assets import CreatorAssetLibrary, SiglipEncoder

    folder = _library_dir(ws, library_id)
    key = str(folder)
    with _asset_lock:
        if key not in _asset_libraries:
            _siglip = _siglip or SiglipEncoder()
            _asset_libraries[key] = CreatorAssetLibrary(folder, CACHE_DIR, encoder=_siglip)
        return _asset_libraries[key]


def _photo_list(library_id: str, folder: Path) -> list[dict]:
    """Name and URL of every photo in a library."""
    return [{"name": p.name, "url": f"/assets/{library_id}/file/{p.name}"}
            for p in sorted(folder.iterdir()) if p.suffix.lower() in IMAGE_EXTENSIONS]


@app.post("/assets/upload")
def assets_upload(files: List[UploadFile] = File(...), ws: Workspace = Depends(current_workspace)):
    """
    POST /assets/upload  multipart: files[]  (the creator's photos for this video)
    → { libraryId, photos: [{name, url}] }
    """
    photos = [f for f in files if Path(f.filename or "").suffix.lower() in IMAGE_EXTENSIONS]
    if not photos:
        raise HTTPException(status_code=400, detail="Upload at least one photo "
                            f"({', '.join(sorted(IMAGE_EXTENSIONS))}).")
    if len(photos) > MAX_UPLOAD_PHOTOS:
        raise HTTPException(status_code=400, detail=f"At most {MAX_UPLOAD_PHOTOS} photos.")
    library_id = uuid.uuid4().hex[:12]
    folder = ws.assets_dir / library_id
    folder.mkdir(parents=True)
    for i, up in enumerate(photos, start=1):
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", Path(up.filename).name)
        with open(folder / f"{i:02d}_{safe}", "wb") as out:
            shutil.copyfileobj(up.file, out)
    return {"libraryId": library_id, "photos": _photo_list(library_id, folder)}


@app.get("/assets/{library_id}/file/{name}")
def assets_file(library_id: str, name: str, ws: Workspace = Depends(current_workspace)):
    """Serve one of the user's uploaded photos."""
    folder = _library_dir(ws, library_id)
    path = folder / Path(name).name
    if not path.is_file() or path.suffix.lower() not in IMAGE_EXTENSIONS:
        raise HTTPException(status_code=404, detail="Photo not found.")
    return FileResponse(path)


@app.post("/assets/match")
def assets_match(body: AssetMatchRequest, ws: Workspace = Depends(current_workspace)):
    """
    POST /assets/match { libraryId, plan }
    → { threshold, photos, scenes: [{index, segment, clipIdea, ranked[{name, score}], suggested}] }
    Scene indices match the Video Agent's (scenes without voiceover are skipped).
    """
    from pipeline.video.timeline import normalize_scenes

    library = _get_library(ws, body.libraryId)
    try:
        scenes = normalize_scenes(body.plan)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    try:
        suggestions = library.suggest([sc["clip_idea"] or sc["voiceover"] for sc in scenes])
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Photo matching failed: {e}")
    return {
        "threshold": library.threshold,
        "photos": _photo_list(body.libraryId, library.folder),
        "scenes": [{"index": i, "segment": sc["segment"], "clipIdea": sc["clip_idea"], **sug}
                   for i, (sc, sug) in enumerate(zip(scenes, suggestions))],
    }


# The app venv (torch 2.2) can't run LTX-Video / Kokoro; the video venv
# (torch 2.8, diffusers 0.35) can. With VIDEO_PYTHON set, each render runs the
# Video Agent as a subprocess in that interpreter (like Module 1 / 2 above);
# unset, it runs in-process as before.
VIDEO_PYTHON = os.getenv("VIDEO_PYTHON", "").strip()
# Wan moves two 10 GB models between RAM and GPU for every clip. Without these, freed
# RAM stays with the process and grows until Linux kills the render (30 GB PC).
VIDEO_MEMORY_ENV = {"MALLOC_MMAP_THRESHOLD_": "1048576", "MALLOC_TRIM_THRESHOLD_": "1048576",
                    "MALLOC_ARENA_MAX": "2"}
_VIDEO_STEP = re.compile(r"\[VideoAgent\] (\d+)/\d+ (.*)")


def _render_subprocess(job_id: str, plan: dict, mode: str, ws: Workspace, library_id: str | None,
                       scene_assets: dict | None):
    """Render a video in the separate video environment (VIDEO_PYTHON)."""
    out_dir = ws.videos_dir / job_id
    return _video_subprocess(job_id, ws, {
        "job_id": job_id, "plan": plan, "mode": mode, "out_dir": str(out_dir),
        "title": plan.get("title", "ViralHook"),
        "library_dir": str(_library_dir(ws, library_id)) if library_id else None,
        "scene_assets": scene_assets,
    })


def _video_subprocess(job_id: str, ws: Workspace, payload: dict):
    """Run one Video Agent job file in the video venv; progress lines update the job."""
    from pipeline.agents.video_agent import STEPS
    from pipeline.video.timeline import Timeline

    out_dir = Path(payload["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    job_file = out_dir / "job.json"
    job_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "NO_COLOR": "1", **VIDEO_MEMORY_ENV, **ws.subprocess_env()}
    proc = subprocess.Popen([VIDEO_PYTHON, "-u", "-m", "pipeline.agents.video_agent", "--job", str(job_file)],
                            cwd=str(ROOT), env=env, text=True, encoding="utf-8", errors="replace",
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    log = []
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        log = (log + [line])[-40:]
        m = _VIDEO_STEP.match(line)
        if m and 1 <= int(m.group(1)) <= len(STEPS):
            n, rest = int(m.group(1)), m.group(2)
            label = STEPS[n - 1]
            detail = rest[len(label):].strip() if rest.startswith(label) else rest
            _update_job(job_id, step=n, stepLabel=label, detail=detail)
    if proc.wait() == -signal.SIGKILL:
        raise RuntimeError("The PC ran out of memory during the render. Close other programs on it and try again.")
    if proc.returncode != 0:
        raise RuntimeError("Video render failed:\n" + "\n".join(log[-8:]))
    result = json.loads((out_dir / "result.json").read_text(encoding="utf-8"))
    result["timeline"] = Timeline.load(result["timeline_path"])
    return result


def _run_video_job(job_id: str, plan: dict, mode: str, ws: Workspace, library_id: str | None = None,
                   scene_assets: dict | None = None, refund=None):
    """Background job: render a video and keep its result or error for polling."""
    from pipeline.video.timeline import to_frontend

    _update_job(job_id, status="running")
    try:
        if VIDEO_PYTHON:
            result = _render_subprocess(job_id, plan, mode, ws, library_id, scene_assets)
        else:
            from pipeline.agents.video_agent import generate_video, load_profile
            from pipeline.video.creator_visual import load_creator_visual

            result = generate_video(
                plan, load_profile(ws.creator), mode=mode, job_id=job_id,
                out_dir=ws.videos_dir / job_id,
                title=plan.get("title", "ViralHook"),
                on_step=lambda n, label, detail: _update_job(job_id, step=n, stepLabel=label, detail=detail),
                creator=load_creator_visual(ws.creator.qdrant_snapshot),
                assets=_get_library(ws, library_id) if library_id else None,
                scene_assets={int(k): v for k, v in scene_assets.items()} if scene_assets is not None else None,
            )
        _update_job(job_id, status="done", videoPath=result["video_path"],
                    timeline=to_frontend(result["timeline"]), evaluation=result["evaluation"],
                    safety=result.get("safety"), seconds=result["seconds"])
    except Exception as e:
        _update_job(job_id, status="error", error=str(e))
        if refund:
            try:
                refund()   # a failed render doesn't cost a credit
            except Exception as refund_error:  # never hide the render error behind a refund problem
                print(f"[billing] refund for video job {job_id} failed: {refund_error}")


@app.post("/video/generate")
def video_generate(body: VideoRequest, user: User = Depends(auth.get_current_user),
                   ws: Workspace = Depends(current_workspace), meter: Meter = Depends(metered("render"))):
    """
    POST /video/generate  { plan: { title, scenes[] }, mode? }

    Starts the Video Agent (voiceover → shots → assets → FFmpeg render →
    measured evaluation) in the background. Poll /video/status/{job_id}.
    """
    from pipeline.agents.video_agent import STEPS

    if body.mode not in ("personalised", "generic"):
        raise HTTPException(status_code=400, detail="mode must be 'personalised' or 'generic'")
    if not body.plan.get("scenes"):
        raise HTTPException(status_code=400, detail="No scenes in production plan.")

    if body.assetLibraryId:
        _library_dir(ws, body.assetLibraryId)   # 400/404 now rather than inside the job
    from pipeline.safety import plan_text
    _guard_text(plan_text(body.plan))           # the creator may have edited the plan in Production
    job_id = uuid.uuid4().hex[:12]
    with _video_lock:
        _video_jobs[job_id] = {"jobId": job_id, "ownerId": user.id, "status": "queued", "mode": body.mode,
                               "step": 0, "stepLabel": "", "detail": "", "steps": STEPS}
    meter.charge(note=f"{body.mode} render {job_id}")
    _video_executor.submit(_run_video_job, job_id, body.plan, body.mode, ws,
                           body.assetLibraryId, body.sceneAssets, meter.refund_later())
    return {"jobId": job_id, "steps": STEPS}


def _finished_render(ws: Workspace, job_id: str) -> Path:
    """The user's own finished render folder (it has a timeline.json)."""
    if not re.fullmatch(r"[0-9a-f]{12}", job_id or ""):
        raise HTTPException(status_code=400, detail="Bad video job id.")
    folder = child_dir(ws.videos_dir, job_id)
    if folder is None or not (folder / "timeline.json").is_file():
        raise HTTPException(status_code=404, detail="That video is not finished or no longer exists. Render it again.")
    return folder


def _run_video_edit(job_id: str, source_dir: Path, edit: dict, ws: Workspace):
    """Background job: re-render a video with one scene changed."""
    from pipeline.video.timeline import to_frontend

    _update_job(job_id, status="running")
    try:
        out_dir = ws.videos_dir / job_id
        if VIDEO_PYTHON:
            result = _video_subprocess(job_id, ws, {"job_id": job_id, "edit": edit,
                                                    "source_dir": str(source_dir), "out_dir": str(out_dir)})
        else:
            from pipeline.agents.video_agent import edit_video, load_profile
            from pipeline.video.creator_visual import load_creator_visual

            result = edit_video(source_dir, edit, load_profile(ws.creator), job_id=job_id, out_dir=out_dir,
                                creator=load_creator_visual(ws.creator.qdrant_snapshot),
                                on_step=lambda n, label, detail: _update_job(job_id, step=n, stepLabel=label,
                                                                             detail=detail))
        _update_job(job_id, status="done", videoPath=result["video_path"],
                    timeline=to_frontend(result["timeline"]), evaluation=result["evaluation"],
                    safety=result.get("safety"), seconds=result["seconds"])
    except Exception as e:
        _update_job(job_id, status="error", error=str(e))


@app.post("/video/edit")
def video_edit(body: VideoEditRequest, user: User = Depends(auth.get_current_user),
               ws: Workspace = Depends(current_workspace)):
    """
    POST /video/edit { jobId, scene, kind: "swap"|"text", option?, description?, voiceover?, caption?, visual? }

    Changes one scene of a finished render (swap its visual, or edit its
    voiceover / caption / visual idea) and renders a new version; the other
    scenes are reused. Poll /video/status/{newJobId} like a render. Free:
    edits don't use a render credit.
    """
    from pipeline.agents.video_agent import STEPS
    from pipeline.video.timeline import Timeline
    from pipeline.video.visual_options import DESCRIBED, OPTION_IDS

    source = _finished_render(ws, body.jobId)
    scenes = Timeline.load(source / "timeline.json").scenes
    if not 0 <= body.scene < len(scenes):
        raise HTTPException(status_code=400, detail=f"Scene {body.scene + 1} is not in this video.")
    if body.kind == "swap":
        if body.option not in OPTION_IDS:
            raise HTTPException(status_code=400, detail="Unknown visual option.")
        if body.option in DESCRIBED and not (body.description or "").strip():
            raise HTTPException(status_code=400, detail="Describe the visual you want.")
        edit = {"scene": body.scene, "kind": "swap", "option": body.option, "description": body.description}
    elif body.kind == "text":
        sc = scenes[body.scene]
        changed = {k: v for k, v in (("voiceover", body.voiceover), ("caption", body.caption),
                                      ("visual", body.visual))
                   if v is not None and v.strip() != (getattr(sc, "clip_idea" if k == "visual" else k) or "").strip()}
        if "voiceover" in changed and not changed["voiceover"].strip():
            raise HTTPException(status_code=400, detail="The voiceover can't be empty.")
        if not changed:
            raise HTTPException(status_code=400, detail="Nothing changed in this scene.")
        edit = {"scene": body.scene, "kind": "text", **changed}
    else:
        raise HTTPException(status_code=400, detail="kind must be 'swap' or 'text'")
    _guard_text("\n".join(str(v) for k, v in edit.items() if k in ("description", "voiceover", "caption", "visual")
                          and v))

    job_id = uuid.uuid4().hex[:12]
    mode = json.loads((source / "timeline.json").read_text(encoding="utf-8"))["style"]["mode"]
    with _video_lock:
        _video_jobs[job_id] = {"jobId": job_id, "ownerId": user.id, "status": "queued", "mode": mode,
                               "step": 0, "stepLabel": "", "detail": "", "steps": STEPS,
                               "editOf": body.jobId, "scene": body.scene}
    _video_executor.submit(_run_video_edit, job_id, source, edit, ws)
    return {"jobId": job_id, "steps": STEPS}


@app.post("/video/visual-options")
def video_visual_options(body: VisualOptionsRequest, ws: Workspace = Depends(current_workspace)):
    """
    POST /video/visual-options { jobId, scene, suggest? }
    → { scene, current, options: [{id, label, hint, available, slow, reason?}], suggestions: [str] }
    The options are the same for every creator; their hints name the scene's
    subject. Suggestions are three LLM ideas for this scene ([] if Ollama is down).
    """
    from pipeline.agents.video_agent import load_profile
    from pipeline.video.clip_gen import clip_gen_enabled
    from pipeline.video.visual_options import build_options, suggest_visuals

    source = _finished_render(ws, body.jobId)
    data = json.loads((source / "timeline.json").read_text(encoding="utf-8"))
    scenes = data.get("scenes") or []
    if not 0 <= body.scene < len(scenes):
        raise HTTPException(status_code=400, detail=f"Scene {body.scene + 1} is not in this video.")
    scene, style = scenes[body.scene], data.get("style") or {}
    # clip generation runs in the video venv; the app venv only knows if it is switched off
    clips_on = bool(VIDEO_PYTHON) or clip_gen_enabled()
    if os.getenv("VIDEO_CLIP_GEN", "auto").strip().lower() in ("off", "none", "0", "false"):
        clips_on = False
    niche = load_profile(ws.creator).get("creator_niche", "")
    return {
        "scene": body.scene,
        "current": scene.get("clip_idea", ""),
        "options": build_options(scene, style, style.get("mode", "personalised"), clips_on=clips_on),
        "suggestions": suggest_visuals(scene, data.get("title", ""), niche, style.get("visual_look"))
        if body.suggest else [],
    }


def _saved_video_job(ws: Workspace, job_id: str) -> dict:
    """A finished render read from the user's folder ({} if none): jobs in memory are lost on a restart."""
    from pipeline.video.timeline import Timeline, to_frontend

    folder = child_dir(ws.videos_dir, job_id)
    if folder is None or not all((folder / f).is_file() for f in ("final.mp4", "timeline.json", "evaluation.json")):
        return {}
    evaluation = json.loads((folder / "evaluation.json").read_text(encoding="utf-8"))
    return {"jobId": job_id, "status": "done", "mode": evaluation.get("mode", "personalised"),
            "videoPath": str(folder / "final.mp4"), "evaluation": evaluation, "safety": evaluation.get("safety"),
            "timeline": to_frontend(Timeline.load(folder / "timeline.json"))}


@app.get("/video/status/{job_id}")
def video_status(job_id: str, user: User = Depends(auth.get_current_user),
                 ws: Workspace = Depends(current_workspace)):
    """Progress while running; timeline + evaluation + videoUrl once done."""
    job = _owned(_video_jobs, _video_lock, job_id, user) or _saved_video_job(ws, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Unknown video job.")
    job.pop("videoPath", None)
    job.pop("ownerId", None)
    if job["status"] == "done":
        job["videoUrl"] = f"/video/file/{job_id}"
    return job


@app.get("/video/file/{job_id}")
def video_file(job_id: str, user: User = Depends(auth.get_current_user),
               ws: Workspace = Depends(current_workspace)):
    """Serve a finished video to its owner."""
    job = _owned(_video_jobs, _video_lock, job_id, user) or _saved_video_job(ws, job_id)
    path = job.get("videoPath")
    if not path or not Path(path).exists():
        raise HTTPException(status_code=404, detail="Video not ready.")
    return FileResponse(path, media_type="video/mp4", filename=f"viralhook_{job_id}.mp4")
