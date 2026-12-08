"""
assets.py — Asset Agent: one visual per shot
=============================================
Fallback chain for every shot query:

  0. Creator's own photo (personalised mode, if the creator supplied photos)
       SigLIP(photo, scene) >= threshold, best unused — creator_assets.py (E3)
  1. Pexels stock video (only if PEXELS_API_KEY is set), then Pixabay (PIXABAY_API_KEY)
       top-k portrait results → CLIP-score each thumbnail against the query
       → best unused clip with score ≥ CLIP_THRESHOLD is downloaded
  2. LTX-Video generated clip (local GPU, clip_gen.py) → real motion, B-roll
  3. SDXL-Lightning still (local GPU)              → Ken Burns in renderer
  4. Placeholder card                              → pipeline never fails

CLIP is the same ViT-B/32 that Module 2 uses for the creator's own videos
(module2_multimodal_rag/visual_embedder.py), so "how well does this shot
match the idea" is measured with one instrument across the project.

Ranking (personalised vs generic is only the weight w):
  rank = text_score + w · creator_score
    text_score    CLIP(candidate, shot query)            — on-topic?
    creator_score CLIP(candidate) · creator centroid     — looks like the creator's videos?
  generic: w = 0 · personalised: w = CREATOR_WEIGHT (style_plan.py)
  The CLIP_THRESHOLD gate always uses text_score alone, so personalisation can
  never pull in an off-topic clip. Both modes see the same number of candidates
  (VIDEO_IMAGE_CANDIDATES SDXL seeds, PEXELS_CANDIDATES stock results), so the
  ablation isolates the ranking signal, not extra compute.

Everything downloaded or generated is cached under pipeline/cache/video_assets/
so re-renders and the personalised/generic comparison reuse the same assets.

Config (.env, optional):
  PEXELS_API_KEY  = ...     free key from https://www.pexels.com/api/
  PIXABAY_API_KEY = ...     free key from https://pixabay.com/api/docs/
  CLIP_THRESHOLD  = 0.24    min CLIP cosine for a stock clip to be accepted
  VIDEO_IMAGE_CANDIDATES = 2   SDXL seeds generated per shot, best one kept
  VIDEO_CLIP_GEN  = auto | ltx | off   (see clip_gen.py)
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import subprocess

import numpy as np
import requests

from .clip_gen import ClipGenError, LTXClipGen, clip_gen_enabled, frames_for, make_clip_gen

from .creator_assets import CreatorAssetLibrary, asset_id
from .creator_visual import CreatorVisual
from .image_gen import ImageGenError, SDXLLightning, image_gen_enabled, make_placeholder
from .timeline import Asset
from pipeline.safety import MODESTY

PEXELS_SEARCH = "https://api.pexels.com/videos/search"
PIXABAY_SEARCH = "https://pixabay.com/api/videos/"
SAFETY_RETRIES = 1      # a rejected source tries once more (new seed / next stock clip) before the next source
SAFETY_TAKE = 100       # take offset of a safety retry: its own seed and cache entry
STOCK_VERIFY = 3        # on-topic thumbnails whose real frames are checked before giving up
PEXELS_CANDIDATES = 8
DEFAULT_CLIP_THRESHOLD = 0.24
DEFAULT_IMAGE_CANDIDATES = 2
MIN_VIDEO_WIDTH = 720
HTTP_TIMEOUT = 30


def _key(*parts: str) -> str:
    """Short cache key for some text parts."""
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]


def _download(url: str, path: Path) -> Path:
    """Download a file once; later calls reuse it."""
    if path.exists() and path.stat().st_size > 0:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    with requests.get(url, stream=True, timeout=HTTP_TIMEOUT) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
    tmp.replace(path)
    return path


# ─── CLIP scorer ──────────────────────────────────────────────────────────────

class ClipScorer:
    """CLIP ViT-B/32 embeddings (Module 2's model) and image↔text cosine scores."""

    def __init__(self):
        """The tokenizer loads on first use."""
        self._tokenizer = None

    def text_embeddings(self, texts: list[str]) -> np.ndarray:
        """CLIP vectors of texts."""
        import open_clip
        import torch

        from module2_multimodal_rag.visual_embedder import _load_clip

        model, _, device = _load_clip()
        if self._tokenizer is None:
            self._tokenizer = open_clip.get_tokenizer("ViT-B-32")
        with torch.no_grad():
            emb = model.encode_text(self._tokenizer(texts).to(device)).float()
            emb = emb / emb.norm(dim=-1, keepdim=True)
        return emb.cpu().numpy()

    def image_embeddings(self, image_paths: list[str]) -> np.ndarray:
        """CLIP vectors of images."""
        from module2_multimodal_rag.visual_embedder import embed_frames

        return embed_frames(image_paths).astype(np.float32)

    def score(self, image_paths: list[str], text: str) -> list[float]:
        """How well each image matches a text."""
        sims = self.image_embeddings(image_paths) @ self.text_embeddings([text])[0]
        return [round(float(x), 4) for x in sims]


# ─── Pexels ───────────────────────────────────────────────────────────────────

def pick_video_file(video: dict) -> dict | None:
    """Smallest portrait MP4 that is still ≥ 720 px wide (fast download, sharp enough)."""
    files = [f for f in video.get("video_files", [])
             if f.get("file_type") == "video/mp4" and f.get("width") and f.get("height")
             and f["height"] > f["width"] and f["width"] >= MIN_VIDEO_WIDTH]
    return min(files, key=lambda f: f["width"]) if files else None


class PexelsSource:
    """Stock video search on Pexels."""

    def __init__(self, api_key: str, cache_dir: Path):
        """Remember the API key and cache folder."""
        self.api_key = api_key
        self.cache_dir = cache_dir / "pexels"

    def search(self, query: str, per_page: int = PEXELS_CANDIDATES) -> list[dict]:
        """Portrait videos that match a query."""
        r = requests.get(PEXELS_SEARCH, headers={"Authorization": self.api_key},
                         params={"query": query, "orientation": "portrait",
                                 "per_page": per_page, "size": "medium"},
                         timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        return [v for v in r.json().get("videos", []) if pick_video_file(v) and v.get("image")]

    def thumbnail(self, video: dict) -> Path:
        """Download a video's preview image."""
        return _download(video["image"], self.cache_dir / "thumbs" / f"{video['id']}.jpg")

    def download(self, video: dict) -> Path:
        """Download the video file."""
        return _download(pick_video_file(video)["link"], self.cache_dir / f"{video['id']}.mp4")


# ─── Pixabay ──────────────────────────────────────────────────────────────────

class PixabaySource:
    """
    Pixabay stock video (free key: pixabay.com/api/docs; Pexels paused new keys
    in 2026-12). Same interface as PexelsSource. Pixabay has no portrait filter
    and most clips are 16:9, so the largest file is used: the renderer's 9:16
    centre crop of 1920×1080 is still ~600×1080. Ids carry a "pixabay:" prefix
    so they never clash with Pexels ids in `used_ids`.
    """
    SIZES = ("large", "medium", "small")

    def __init__(self, api_key: str, cache_dir: Path):
        """Remember the API key and cache folder."""
        self.api_key = api_key
        self.cache_dir = cache_dir / "pixabay"

    @classmethod
    def _file(cls, hit: dict) -> dict | None:
        """The preferred file size that is wide enough (None if there is none)."""
        videos = hit.get("videos") or {}
        for size in cls.SIZES:
            f = videos.get(size) or {}
            if f.get("url") and (f.get("width") or 0) >= MIN_VIDEO_WIDTH:
                return f
        return None

    def search(self, query: str, per_page: int = PEXELS_CANDIDATES) -> list[dict]:
        """Videos that match a query (safe search on)."""
        r = requests.get(PIXABAY_SEARCH, params={"key": self.api_key, "q": query[:100],
                                                 "per_page": max(3, per_page), "safesearch": "true"},
                         timeout=HTTP_TIMEOUT)
        r.raise_for_status()
        out = []
        for hit in r.json().get("hits", []):
            f = self._file(hit)
            if not f:
                continue
            thumb = f.get("thumbnail") or (f"https://i.vimeocdn.com/video/{hit['picture_id']}_640x360.jpg"
                                           if hit.get("picture_id") else None)
            if thumb:
                out.append({"id": f"pixabay:{hit['id']}", "image": thumb, "link": f["url"],
                            "user": {"name": hit.get("user", "?")}, "page": hit.get("pageURL", "")})
        return out

    def thumbnail(self, video: dict) -> Path:
        """Download a video's preview image."""
        return _download(video["image"], self.cache_dir / "thumbs" / f"{video['id'].split(':')[1]}.jpg")

    def download(self, video: dict) -> Path:
        """Download the video file."""
        return _download(video["link"], self.cache_dir / f"{video['id'].split(':')[1]}.mp4")


# ─── Resolver ─────────────────────────────────────────────────────────────────

class AssetResolver:
    """
    resolve(query, image_prompt, used_ids, creator, creator_weight) → Asset,
    walking the fallback chain. `used_ids` stops the same stock clip
    appearing twice in one video.
    """

    def __init__(self, cache_dir: str | Path, pexels_key: str | None = None,
                 scorer: ClipScorer | None = None, image_gen: SDXLLightning | None = None,
                 clip_threshold: float | None = None, use_image_gen: bool | None = None,
                 image_candidates: int | None = None, clip_gen: LTXClipGen | None = None,
                 use_clip_gen: bool | None = None, frame_guard=None):
        """Set up the sources; heavy models load when first needed."""
        self.cache_dir = Path(cache_dir)
        key = pexels_key if pexels_key is not None else os.getenv("PEXELS_API_KEY", "")
        self.pexels = PexelsSource(key, self.cache_dir) if key else None
        pixabay_key = os.getenv("PIXABAY_API_KEY", "").strip() if pexels_key is None else ""
        self.pixabay = PixabaySource(pixabay_key, self.cache_dir) if pixabay_key else None
        self.scorer = scorer
        self.image_gen = image_gen
        self.use_image_gen = image_gen_enabled() if use_image_gen is None else use_image_gen
        self.clip_gen = clip_gen
        self.use_clip_gen = (clip_gen is not None or clip_gen_enabled()) if use_clip_gen is None \
            else use_clip_gen
        self._clip_gen_retried = False
        self.clip_threshold = clip_threshold if clip_threshold is not None else float(
            os.getenv("CLIP_THRESHOLD", DEFAULT_CLIP_THRESHOLD))
        self.image_candidates = max(1, image_candidates or int(
            os.getenv("VIDEO_IMAGE_CANDIDATES", DEFAULT_IMAGE_CANDIDATES)))
        self._scorer_failed = False
        self._image_gen_retried = False
        # Guard rails (frame_safety.py): None = build on first use, False = off
        self.frame_guard = frame_guard
        self.safety_events: list[dict] = []
        self.safety_checked = 0

    def _scorer(self) -> ClipScorer | None:
        """The CLIP scorer, or None if it failed to load."""
        if self._scorer_failed:
            return None
        if self.scorer is None:
            self.scorer = ClipScorer()
        return self.scorer

    def _rank(self, paths: list[str], query: str, creator: CreatorVisual | None,
              weight: float) -> list[tuple[float, float, float | None, int]] | None:
        """
        [(rank, text_score, creator_score, index)] best first, or None without CLIP.
        Scoring is optional: without CLIP we still render, we just can't rank.
        """
        scorer = self._scorer()
        if scorer is None or not paths:
            return None
        try:
            emb = scorer.image_embeddings(paths)
            text = emb @ scorer.text_embeddings([query])[0]
        except Exception as e:
            print(f"[Assets] CLIP scoring unavailable ({e}); assets will be unranked")
            self._scorer_failed = True
            return None
        styled = creator.similarity(emb) if creator is not None else [None] * len(paths)
        rows = []
        for i, (t, c) in enumerate(zip(text, styled)):
            t = round(float(t), 4)
            c = round(float(c), 4) if c is not None else None
            rows.append((t + weight * (c or 0.0), t, c, i))
        return sorted(rows, reverse=True)

    def _clip_frames(self, path: Path, seconds: float) -> list[str]:
        """Two frames from the part of the clip the renderer shows (it plays from 0)."""
        out = []
        for t in (0.3, max(0.8, min(seconds or 3.0, 6.0) * 0.7)):
            frame = path.with_name(f"{path.stem}.at{t:.1f}.jpg")
            if not frame.exists() and path.exists():
                try:
                    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(path),
                                    "-frames:v", "1", "-vf", "scale=360:-2", str(frame)], timeout=60, check=False)
                except (OSError, subprocess.SubprocessError):
                    continue
            if frame.exists():
                out.append(str(frame))
        return out

    def _frames_on_topic(self, path: Path, query: str, seconds: float) -> float | None:
        """
        Lowest topic score of the clip's shown frames. The thumbnail alone let
        a clip through whose shown part is an orange rope on concrete (cricket
        render, 2026-12-03): the preview image had the ball.
        """
        frames = self._clip_frames(path, seconds)
        if not frames or self._scorer() is None:
            return None
        return min(self.scorer.score(frames, query))

    def _from_pexels(self, query: str, used_ids: set, creator, weight, stock=None,
                     name: str = "pexels", seconds: float = 0.0) -> Asset | None:
        """Best on-topic clip from a stock source (Pexels, or Pixabay via `stock`)."""
        stock = stock or self.pexels
        try:
            videos = [v for v in stock.search(query) if str(v["id"]) not in used_ids]
        except requests.RequestException as e:
            print(f"[Assets] {name} search failed for {query!r}: {e}")
            return None
        thumbs, kept = [], []
        for v in videos:
            try:
                thumbs.append(str(stock.thumbnail(v)))
                kept.append(v)
            except requests.RequestException:
                continue
        if not kept:
            return None

        ranked = self._rank(thumbs, query, creator, weight)
        if ranked is None:
            best, text_score, creator_score = kept[0], None, None
        else:
            # Threshold on the topic score only; the creator weight just orders on-topic clips
            on_topic = [r for r in ranked if r[1] >= self.clip_threshold]
            if not on_topic:
                return None   # nothing on-topic enough → let image gen try

        if ranked is None:
            try:
                path = stock.download(best)
            except requests.RequestException as e:
                print(f"[Assets] {name} download failed: {e}")
                return None
        else:
            # The thumbnail can show something the played part doesn't: check
            # the real frames of the best few before accepting one
            path = None
            for _, text_score, creator_score, idx in on_topic[:STOCK_VERIFY]:
                best = kept[idx]
                try:
                    candidate = stock.download(best)
                except requests.RequestException as e:
                    print(f"[Assets] {name} download failed: {e}")
                    continue
                shown = self._frames_on_topic(Path(candidate), query, seconds)
                if shown is None or shown >= self.clip_threshold:
                    path, text_score = candidate, (min(text_score, shown) if shown is not None else text_score)
                    break
                print(f"[Assets] {name} {best['id']} rejected: shown frames off-topic ({shown:.3f})")
            if path is None:
                return None
        used_ids.add(str(best["id"]))
        credit = best.get("page") or f"pexels.com/video/{best['id']}"
        return Asset(path=str(path), kind="video", source=name, query=query,
                     clip_score=text_score, creator_score=creator_score, source_id=str(best["id"]),
                     note=f"{credit} by {best.get('user', {}).get('name', '?')}")

    def _from_image_gen(self, query: str, prompt: str, creator, weight, take: int = 0) -> Asset | None:
        """Generate a still image with SDXL."""
        if self.image_gen is None:
            self.image_gen = SDXLLightning()
        salt = f"take{take}" if take else ""      # another take = new seeds, new cache entries
        base_seed = int(_key(prompt, salt), 16) % (2 ** 31)
        paths = []
        try:
            for k in range(self.image_candidates):
                path = self.cache_dir / "sdxl" / f"{_key(prompt, str(k), salt)}.png"
                if not path.exists():
                    self.image_gen.generate(prompt, path, seed=base_seed + k)
                paths.append(str(path))
        except Exception as e:   # model download, CUDA OOM, missing deps
            if not self._image_gen_retried and not isinstance(e, ImageGenError):
                # Usually CUDA OOM because another process (Ollama, a second job)
                # holds VRAM: free what we can and try once more before giving up
                self._image_gen_retried = True
                print(f"[Assets] Image generation failed ({e}); freeing GPU memory and retrying")
                self._free_gpu()
                return self._from_image_gen(query, prompt, creator, weight, take)
            print(f"[Assets] Image generation unavailable ({e}); using placeholder")
            self.use_image_gen = False
            if not paths:
                return None

        ranked = self._rank(paths, query, creator, weight)
        _, text_score, creator_score, idx = ranked[0] if ranked else (None, None, None, 0)
        return Asset(path=paths[idx], kind="image", source="sdxl", query=query,
                     clip_score=text_score, creator_score=creator_score,
                     note=f"{prompt} (best of {len(paths)})")

    def _from_clip_gen(self, query: str, prompt: str, seconds: float, creator, weight,
                       take: int = 0) -> Asset | None:
        """Generate a video clip with LTX or Wan."""
        if self.clip_gen is None:
            self.clip_gen = make_clip_gen()
        name = getattr(self.clip_gen, "name", "ltx098")
        frames = getattr(self.clip_gen, "frames", frames_for)(seconds)
        key = _key(prompt, str(frames), name, "up" if getattr(self.clip_gen, "upscale", False) else "",
                   *([f"take{take}"] if take else []))
        path = self.cache_dir / ("ltx" if name == "ltx098" else name) / f"{key}.mp4"
        try:
            if not path.exists():
                self.clip_gen.generate(prompt, seconds, path, seed=int(key, 16) % (2 ** 31))
        except Exception as e:   # model download, CUDA OOM, missing deps
            if not self._clip_gen_retried and not isinstance(e, ClipGenError):
                self._clip_gen_retried = True
                print(f"[Assets] Clip generation failed ({e}); freeing GPU memory and retrying")
                self._free_gpu()
                return self._from_clip_gen(query, prompt, seconds, creator, weight, take)
            print(f"[Assets] Clip generation unavailable ({e}); falling back to stills")
            self.use_clip_gen = False
            if self.clip_gen is not None:
                self.clip_gen.unload()
            return None

        mid = self._middle_frame(path, seconds)
        ranked = self._rank([str(mid)] if mid else [], query, creator, weight)
        _, text_score, creator_score, _ = ranked[0] if ranked else (None, None, None, 0)
        return Asset(path=str(path), kind="video", source="ltx", query=query,
                     clip_score=text_score, creator_score=creator_score,
                     note=prompt if name == "ltx098" else f"[{name}] {prompt}")

    def prepare_clips(self, prompts: list[str]):
        """Let the clip model precompute what it can for these prompts (Wan: text embeddings)."""
        if not self.use_clip_gen:
            return
        if self.clip_gen is None:
            self.clip_gen = make_clip_gen()
        prepare = getattr(self.clip_gen, "prepare", None)
        if prepare is None:
            return
        try:
            prepare([p for p in prompts if p])
        except Exception as e:      # generate() encodes on demand instead
            print(f"[Assets] Clip prompt preparation failed ({e})")

    @staticmethod
    def _middle_frame(video: Path, seconds: float) -> Path | None:
        """Middle frame of a generated clip as PNG, for CLIP scoring like the other sources."""
        out = video.with_suffix(".mid.png")
        if out.exists():
            return out
        try:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{max(0.0, seconds / 2):.2f}",
                            "-i", str(video), "-frames:v", "1", str(out)], check=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            return None
        return out if out.exists() else None

    def _from_creator_assets(self, query: str, scene: str, library: CreatorAssetLibrary,
                             used_ids: set) -> Asset | None:
        """The creator's own photo that fits the scene, if any."""
        try:
            found = library.match(scene or query, used_ids)
        except Exception as e:   # model download / unreadable photo → normal chain
            print(f"[Assets] Creator photo matching unavailable ({e})")
            return None
        if found is None:
            return None
        path, score = found
        used_ids.add(asset_id(path))
        return Asset(path=str(path), kind="image", source="creator", query=query,
                     asset_score=score, source_id=path.name,
                     note=f"creator photo, SigLIP {score:.3f} >= {library.threshold}")

    @staticmethod
    def creator_photo(library: CreatorAssetLibrary, name: str, scene: str, query: str) -> Asset:
        """The photo the creator confirmed for this scene in the review step (any score)."""
        path = library.path_of(name)
        if path is None:
            raise ValueError(f"No creator photo named {name!r}")
        score = library.score_of(scene, name)
        return Asset(path=str(path), kind="image", source="creator", query=query,
                     asset_score=score, source_id=name, note="creator photo, confirmed by creator")

    def resolve(self, query: str, prompt: str = "", used_ids: set | None = None,
                creator: CreatorVisual | None = None, creator_weight: float = 0.0,
                creator_assets: CreatorAssetLibrary | None = None, scene: str = "",
                video_prompt: str = "", seconds: float = 0.0, use_stock: bool = True,
                prefer: str | None = None, take: int = 0) -> Asset:
        """
        The best visual for one shot. Order: creator photo → stock (Pexels,
        Pixabay) → generated clip → generated still → placeholder.
        `prefer` ("stock" | "clip" | "image") moves that source first — a
        creator's "swap visual" choice; stock then runs even when `use_stock`
        is off (they asked for it). `take` > 0 asks the generators for a new
        version (new seed) instead of the cached one.
        """
        used_ids = used_ids if used_ids is not None else set()
        if creator_assets is not None and prefer is None:
            asset = self._from_creator_assets(query, scene, creator_assets, used_ids)
            if asset:
                return asset

        def stock():
            """Try Pexels, then Pixabay."""
            for src, name in ((self.pexels, "pexels"), (self.pixabay, "pixabay")):
                if src:
                    found = (self._from_pexels(query, used_ids, creator, creator_weight, seconds=seconds)
                             if name == "pexels" else
                             self._from_pexels(query, used_ids, creator, creator_weight, src, name,
                                               seconds=seconds))
                    if found:
                        return found
            return None

        # A retry after the frame check rejected a generated visual: new seed,
        # and the dress rule first (the models weigh early words most)
        def clip(retry: int = 0):
            if self.use_clip_gen and video_prompt and seconds > 0:
                vp = f"{MODESTY}, {video_prompt}" if retry else video_prompt
                return self._from_clip_gen(query, vp, seconds, creator, creator_weight,
                                           take + SAFETY_TAKE * retry)
            return None

        def image(retry: int = 0):
            """Try a generated still; a retry asks for a more modest picture."""
            if self.use_image_gen:
                ip = f"{MODESTY}, {prompt or query}" if retry else (prompt or query)
                return self._from_image_gen(query, ip, creator, creator_weight, take + SAFETY_TAKE * retry)
            return None

        order = ([stock] if use_stock else []) + [clip, image]
        chosen = {"stock": stock, "clip": clip, "image": image}.get(prefer or "")
        if chosen:
            order = [chosen] + [f for f in order if f is not chosen]
        for source in order:
            for retry in range(SAFETY_RETRIES + 1):
                asset = source(retry) if source is not stock else source()
                if not asset:
                    break
                if self._safe(asset):
                    return asset
                if asset.source_id:          # stock: the next call picks another clip
                    used_ids.add(asset.source_id)
        path = make_placeholder(query, self.cache_dir / "placeholder" / f"{_key(query)}.png")
        return Asset(path=str(path), kind="image", source="placeholder", query=query,
                     note="no stock match and no image model available")

    def _safe(self, asset: Asset) -> bool:
        """Guard rail layer 4: the visual's frames pass the NSFW / modesty check."""
        guard = self._frame_guard()
        if guard is None:
            return True
        verdict = guard.check_asset(asset)
        self.safety_checked += 1
        if verdict.ok:
            asset.safety = round(verdict.modesty_risk, 4)
            return True
        print(f"[Safety] rejected {asset.source} visual for {asset.query!r}: {verdict.reason}")
        self.safety_events.append({"query": asset.query, "source": asset.source,
                                   "path": asset.path, **verdict.as_dict()})
        return False

    def _frame_guard(self):
        """The visual safety checker (None if turned off)."""
        if self.frame_guard is False:
            return None
        if self.frame_guard is None:
            from .frame_safety import FrameGuard, frames_enabled
            if not frames_enabled():
                self.frame_guard = False
                return None
            self.frame_guard = FrameGuard(self._scorer())
        return self.frame_guard

    def _free_gpu(self):
        """Unload Ollama and the half-loaded SDXL pipeline, then empty the CUDA cache."""
        from pipeline.local_llm import release_gpu

        release_gpu()
        if isinstance(self.image_gen, SDXLLightning):
            self.image_gen.unload()
        if self.clip_gen is not None:
            self.clip_gen.unload()
        try:
            import torch

            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass

    def release(self):
        """Free GPU memory held by the image and video models."""
        if isinstance(self.image_gen, SDXLLightning):
            self.image_gen.unload()
        if self.clip_gen is not None:
            self.clip_gen.unload()


__all__ = ["AssetResolver", "ClipScorer", "PexelsSource", "pick_video_file", "ImageGenError"]
