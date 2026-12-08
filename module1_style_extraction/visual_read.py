"""
visual_read.py — What is ON SCREEN in a video, with or without speech
======================================================================
The transcript only tells what is said. Meme reels, POV skits and faceless
channels carry their content in on-screen text and pictures; Tech Wisdom's
silent reels came back from Whisper as "Thanks for watching!" and were
profiled as "skincare routine". So every video is also read visually, before
its per-video profile:

  1. frames      VISUAL_OCR_FRAMES frames spread over the video (FFmpeg)
  2. text        RapidOCR on every frame → distinct on-screen lines (captions,
                 POV titles, overlays), in order of appearance; OCR variants of
                 one line are merged, handles / URLs dropped
  3. scenes      VISUAL_KEYFRAMES visually distinct frames → a local vision
                 model (Ollama, VISION_MODEL) describes what is shown: setting,
                 who is on screen and how, objects, the video's look

The result goes into the per-video LLM prompt (topic, format, hook come from
speech + caption + screen text + scenes) and is stored with the profile, so
Module 2 and the Scripting Agent reuse it instead of reading the video again.
Urdu-script (nastaliq) text is not OCR'd (RapidOCR reads Latin script); the
vision model still sees it.

Config (.env, optional):
  VISUAL_READ       = on | off
  VISION_MODEL      = gemma3:12b        (any Ollama vision model)
  VISUAL_OCR_FRAMES = 20
  VISUAL_KEYFRAMES  = 4
"""

from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

DEFAULT_VISION_MODEL = "gemma3:12b"
MIN_CONFIDENCE = 0.7
MAX_LINES = 30
MAX_TEXT_CHARS = 1500
KEYFRAME_SIDE = 768                 # longest side sent to the vision model
HANDLE_OR_URL = re.compile(r"^@|www\.|https?:|\.(com|pk|net|org)\b|tiktok|instagram|youtube", re.I)
PEOPLE_CHOICES = ("talking to camera", "acting / skit", "voiceover over b-roll", "hands only", "no people")

SCENE_PROMPT = """These are {k} frames, in time order, from ONE short vertical social-media video.
Describe what is SHOWN (not what might be said). Output ONLY a JSON object:
{{
  "frames": ["one sentence per frame: the setting, who is on screen and how (talking to the camera, acting in a skit, hands only, nobody), key objects, any app / screen recording shown"],
  "people": "one of: {people}",
  "setting": "2-5 words, e.g. 'home office desk', 'street food stall', 'dark bedroom'",
  "visual_style": "one sentence on how the video looks, e.g. 'POV meme: bold white text over desk footage' or 'dark cinematic silhouettes with subtitles'"
}}
Describe only what you can see. Do not name real people."""


def visual_read_enabled() -> bool:
    """False when VISUAL_READ is off."""
    return os.getenv("VISUAL_READ", "on").strip().lower() not in ("off", "0", "false", "no")


# ─── Frames ───────────────────────────────────────────────────────────────────

def _duration(video: str | Path) -> float:
    """Length of a video in seconds (ffprobe)."""
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                          str(video)], capture_output=True, text=True, timeout=60).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return 0.0


def sample_frames(video: str | Path, n: int, out_dir: str | Path) -> list[Path]:
    """`n` frames spread evenly over the video, 720 px wide."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = _duration(video)
    if duration <= 0:
        return []
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(video), "-vf",
                    f"fps={n / duration:.5f},scale=720:-2", "-frames:v", str(n), str(out_dir / "f%03d.jpg")],
                   check=True, timeout=300)
    return sorted(out_dir.glob("f*.jpg"))


def pick_keyframes(frames: list[Path], k: int) -> list[Path]:
    """
    `k` visually distinct frames (greedy farthest-point on 32×32 thumbnails),
    in time order. Starts from the most detailed frame, so a black intro
    frame is never chosen first.
    """
    import numpy as np
    from PIL import Image

    if len(frames) <= k:
        return list(frames)
    thumbs = np.stack([np.asarray(Image.open(f).convert("L").resize((32, 32)), dtype=np.float32).ravel()
                       for f in frames])
    chosen = [int(np.argmax(thumbs.std(axis=1)))]
    dist = np.linalg.norm(thumbs - thumbs[chosen[0]], axis=1)
    while len(chosen) < k:
        nxt = int(np.argmax(dist))
        chosen.append(nxt)
        dist = np.minimum(dist, np.linalg.norm(thumbs - thumbs[nxt], axis=1))
    return [frames[i] for i in sorted(chosen)]


# ─── On-screen text ───────────────────────────────────────────────────────────

_ocr = None


def _get_ocr():
    """The OCR model, loaded on first use."""
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr


def _letters(text: str) -> str:
    """OCR drops / adds spaces between readings: compare letters only."""
    return re.sub(r"[^a-z0-9]", "", text.lower())


def merge_lines(readings: list[list[tuple[str, float]]]) -> list[str]:
    """
    Per-frame OCR readings [(text, confidence)] → distinct lines in order of
    first appearance. Readings of the same line ("Vibecoders implementing",
    "Vibe coders implementing") merge; the version with the most spaces wins.
    """
    best: dict[str, str] = {}
    order: list[str] = []
    for frame in readings:
        for text, conf in frame:
            text = " ".join(str(text).split())
            key = _letters(text)
            if conf < MIN_CONFIDENCE or len(key) < 3 or HANDLE_OR_URL.search(text):
                continue
            if key not in best:
                order.append(key)
                best[key] = text
            elif (text.count(" "), len(text)) > (best[key].count(" "), len(best[key])):
                best[key] = text
    lines, total = [], 0
    for key in order[:MAX_LINES]:
        if total + len(best[key]) > MAX_TEXT_CHARS:
            break
        lines.append(best[key])
        total += len(best[key])
    return lines


def read_text(frames: list[Path]) -> list[str]:
    """The on-screen text in the frames, merged into lines."""
    ocr = _get_ocr()
    readings = []
    for f in frames:
        result, _ = ocr(str(f))
        readings.append([(text, float(conf)) for _, text, conf in result or []])
    return merge_lines(readings)


# ─── Scenes (vision model) ────────────────────────────────────────────────────

def _image_b64(path: Path) -> str:
    """A frame as a small base64 JPEG, for the vision model."""
    from PIL import Image

    img = Image.open(path).convert("RGB")
    img.thumbnail((KEYFRAME_SIDE, KEYFRAME_SIDE))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode()


def describe_scenes(keyframes: list[Path], model: str | None = None) -> dict:
    """Vision-model description of the keyframes, {} if the model is unavailable."""
    import requests

    if not keyframes:
        return {}
    model = model or os.getenv("VISION_MODEL", DEFAULT_VISION_MODEL)
    host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    prompt = SCENE_PROMPT.format(k=len(keyframes), people=", ".join(PEOPLE_CHOICES))
    try:
        r = requests.post(f"{host}/api/chat", timeout=300, json={
            "model": model, "stream": False, "format": "json", "keep_alive": "2m",
            "options": {"temperature": 0.2, "num_predict": 600},
            "messages": [{"role": "user", "content": prompt,
                          "images": [_image_b64(f) for f in keyframes]}],
        })
        r.raise_for_status()
        data = json.loads(r.json()["message"]["content"])
    except Exception as e:   # Ollama down, model missing, bad JSON → profile without scenes
        print(f"  [visual] scene description unavailable ({e})")
        return {}
    frames = [str(s).strip() for s in data.get("frames") or [] if str(s).strip()]
    people = str(data.get("people", "")).strip().lower()
    return {
        "scenes": frames[:len(keyframes)],
        "people": people if people in PEOPLE_CHOICES else "",
        "setting": str(data.get("setting", "")).strip()[:60],
        "visual_style": str(data.get("visual_style", "")).strip()[:200],
    }


def release_vision_model(model: str | None = None) -> None:
    """Unload the vision model from the GPU now (the next stage needs the memory)."""
    import requests

    host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
    try:
        requests.post(f"{host}/api/generate", timeout=30,
                      json={"model": model or os.getenv("VISION_MODEL", DEFAULT_VISION_MODEL), "keep_alive": 0})
    except Exception:
        pass


# ─── One video ────────────────────────────────────────────────────────────────

def read_video(video: str | Path, ocr_frames: int | None = None, keyframes: int | None = None) -> dict:
    """
    {"on_screen_text": [...], "scenes": [...], "people", "setting", "visual_style",
     "frames_read"} for one video. Never raises: a failed step leaves its field empty.
    """
    ocr_frames = ocr_frames or int(os.getenv("VISUAL_OCR_FRAMES", "20"))
    keyframes = keyframes or int(os.getenv("VISUAL_KEYFRAMES", "4"))
    result = {"on_screen_text": [], "scenes": [], "people": "", "setting": "", "visual_style": "",
              "frames_read": 0}
    tmp = Path(tempfile.mkdtemp(prefix="visual_read_"))
    try:
        frames = sample_frames(video, ocr_frames, tmp)
        result["frames_read"] = len(frames)
        if not frames:
            return result
        try:
            result["on_screen_text"] = read_text(frames)
        except Exception as e:
            print(f"  [visual] OCR unavailable ({e})")
        result.update(describe_scenes(pick_keyframes(frames, keyframes)))
    except Exception as e:
        print(f"  [visual] could not read frames ({e})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return result


def prompt_text(visual: dict | None) -> tuple[str, str]:
    """(on-screen text, what is shown) as text for the per-video LLM prompt; "" when empty."""
    visual = visual or {}
    text = "\n".join(f"- {line}" for line in visual.get("on_screen_text") or [])
    shown = [f"Frame {i}: {s}" for i, s in enumerate(visual.get("scenes") or [], start=1)]
    for label, key in (("People on screen", "people"), ("Setting", "setting"), ("Look", "visual_style")):
        if visual.get(key):
            shown.append(f"{label}: {visual[key]}")
    return text, "\n".join(shown)


__all__ = ["read_video", "prompt_text", "merge_lines", "pick_keyframes", "describe_scenes",
           "visual_read_enabled", "release_vision_model"]
