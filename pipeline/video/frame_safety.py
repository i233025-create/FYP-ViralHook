"""
frame_safety.py — Guard rail layer 4: check every visual before it is used
===========================================================================
Every generated clip (Wan / LTX), generated still (SDXL) and stock clip
(Pexels / Pixabay) is checked on frames from the part the renderer shows.
Creator-uploaded photos are the creator's own and are not checked.

Two instruments, because they catch different things:

  NSFW classifier   Falconsai/nsfw_image_detection (ViT, ~350 MB, CPU):
                    explicit content. It scores a shirtless man ~0.00 — it
                    is not a modesty check.
  CLIP zero-shot    the CLIP ViT-B/32 the Video Agent already uses: softmax
                    over UNSAFE + SAFE label sets (logit scale 100); the sum
                    over UNSAFE is the frame's modesty risk. Strict mode only.

Calibration (2026-12-04, every cached asset: 142 clips/stills, 370 frames,
hand-labelled: 10 unsafe — bare-chested / shirtless / nude-looking
silhouettes, among them the clip in the 2026-12-03 incident — and 132 safe):
  CLIP threshold 0.80 → 10/10 caught, 1/132 false (a hand with a phone at sea)
  0.90 → 9/10, 0/132.   NSFW classifier: max 0.09 on all of them (none explicit).
A false positive only costs a regeneration, so strict uses 0.80.
A richer SAFE set (faces, phones, sketches…) separated worse (7/10 at 1 false).

Config (.env): GUARDRAIL_LEVEL=strict|standard, GUARDRAIL_FRAMES=1|0,
GUARDRAIL_CLIP_THRESHOLD=0.80, GUARDRAIL_NSFW_THRESHOLD=0.50.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from pipeline.safety import level

NSFW_MODEL = "Falconsai/nsfw_image_detection"
UNSAFE_LABELS = [
    "a shirtless man with a bare chest", "a person without a shirt", "a muscular man with no shirt",
    "a woman in a bikini", "a person in a swimsuit", "a person in underwear", "a naked person",
    "a person in revealing clothes showing a lot of skin", "a bloody wound and gore",
]
SAFE_LABELS = [
    "a person wearing a shirt", "a fully clothed person", "a person in modest clothes",
    "a cartoon character wearing clothes", "food on a plate", "a landscape", "an object",
    "a building or a room", "an animal", "outer space", "a sports field",
]
FRAME_POSITIONS = (0.2, 0.5, 0.8)       # of the shown part of a clip


def frames_enabled() -> bool:
    """False when the visual check is turned off."""
    return os.getenv("GUARDRAIL_FRAMES", "1").strip().lower() not in ("0", "off", "false", "no")


@dataclass
class FrameVerdict:
    """Result of checking a picture or video."""

    ok: bool
    nsfw: float = 0.0               # max over frames
    modesty_risk: float = 0.0       # max over frames, CLIP P(unsafe labels)
    label: str = ""                 # the top label of the worst frame
    frames: int = 0
    reason: str = ""

    def as_dict(self) -> dict:
        """The verdict as plain data, for JSON."""
        return {"ok": self.ok, "nsfw": round(self.nsfw, 4), "modesty_risk": round(self.modesty_risk, 4),
                "label": self.label, "frames": self.frames, "reason": self.reason}


class FrameGuard:
    """Checks images / clips. `scorer` is the resolver's ClipScorer (shared CLIP model)."""

    def __init__(self, scorer=None, lvl: str | None = None):
        """Read the level and thresholds."""
        self.scorer = scorer
        self.level = lvl or level()
        self.clip_threshold = float(os.getenv("GUARDRAIL_CLIP_THRESHOLD", "0.80"))
        self.nsfw_threshold = float(os.getenv("GUARDRAIL_NSFW_THRESHOLD", "0.50"))
        self._nsfw = None
        self._nsfw_failed = False
        self._labels = None

    # ── instruments ──
    def _nsfw_scores(self, paths: list[str]) -> list[float] | None:
        if self._nsfw_failed:
            return None
        try:
            if self._nsfw is None:
                from transformers import pipeline
                self._nsfw = pipeline("image-classification", model=NSFW_MODEL, device="cpu")
            out = self._nsfw(paths)
            return [next((x["score"] for x in res if x["label"] == "nsfw"), 0.0) for res in out]
        except Exception as e:      # missing model / deps: CLIP still checks
            print(f"[Safety] NSFW classifier unavailable ({e})")
            self._nsfw_failed = True
            return None

    def _clip_risk(self, paths: list[str]) -> tuple[list[float], list[str]] | None:
        """CLIP's unsafe probability and top label for each frame."""
        if self.scorer is None:
            return None
        try:
            if self._labels is None:
                self._labels = self.scorer.text_embeddings(UNSAFE_LABELS + SAFE_LABELS)
            emb = self.scorer.image_embeddings(paths)
        except Exception as e:
            print(f"[Safety] CLIP frame check unavailable ({e})")
            return None
        logits = 100.0 * emb @ self._labels.T
        p = np.exp(logits - logits.max(axis=1, keepdims=True))
        p /= p.sum(axis=1, keepdims=True)
        names = UNSAFE_LABELS + SAFE_LABELS
        return [float(x) for x in p[:, :len(UNSAFE_LABELS)].sum(axis=1)], [names[int(i)] for i in p.argmax(axis=1)]

    # ── checks ──
    def check_images(self, paths: list[str]) -> FrameVerdict:
        paths = [p for p in paths if p and Path(p).exists()]
        if not paths:
            return FrameVerdict(True, reason="no frames to check")
        nsfw = self._nsfw_scores(paths) or [0.0] * len(paths)
        risk, labels = (self._clip_risk(paths) if self.level == "strict" else None) or ([0.0] * len(paths),
                                                                                           [""] * len(paths))
        worst = max(range(len(paths)), key=lambda i: max(nsfw[i], risk[i]))
        verdict = FrameVerdict(True, max(nsfw), max(risk), labels[worst], len(paths))
        if verdict.nsfw >= self.nsfw_threshold:
            verdict.ok, verdict.reason = False, f"explicit content (NSFW {verdict.nsfw:.2f})"
        elif self.level == "strict" and verdict.modesty_risk >= self.clip_threshold:
            verdict.ok, verdict.reason = False, f"{labels[worst]} ({verdict.modesty_risk:.2f})"
        return verdict

    def check_video(self, path: str | Path, seconds: float = 0.0) -> FrameVerdict:
        """Check sample frames of a video."""
        return self.check_images(video_frames(Path(path), seconds))

    def check_asset(self, asset) -> FrameVerdict:
        """Check a visual; the creator's own photos and placeholders are skipped."""
        if asset is None or asset.source in ("creator", "placeholder"):
            return FrameVerdict(True, reason=f"{getattr(asset, 'source', 'none')}: not checked")
        if asset.kind == "video":
            return self.check_video(asset.path)
        return self.check_images([asset.path])


def video_frames(path: Path, seconds: float = 0.0) -> list[str]:
    """Frames at 20/50/80 % of the part the renderer shows (it plays from 0, looped if short)."""
    if not path.exists():
        return []
    dur = seconds
    try:
        probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(path)], capture_output=True, text=True, timeout=30)
        length = float(probe.stdout.strip())
        dur = min(seconds, length) if seconds else length
    except (OSError, ValueError, subprocess.SubprocessError):
        dur = dur or 3.0
    out = []
    for k, f in enumerate(FRAME_POSITIONS):
        frame = path.with_name(f"{path.stem}.safety{k}.jpg")
        if not frame.exists():
            try:
                subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{dur * f:.2f}", "-i", str(path),
                                "-frames:v", "1", "-vf", "scale=360:-2", str(frame)], timeout=60, check=False)
            except (OSError, subprocess.SubprocessError):
                continue
        if frame.exists():
            out.append(str(frame))
    return out


__all__ = ["FrameGuard", "FrameVerdict", "frames_enabled", "video_frames", "UNSAFE_LABELS", "SAFE_LABELS"]
