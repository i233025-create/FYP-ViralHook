"""
clip_gen.py — Local text-to-video clips for shots with no stock match
======================================================================
LTX-Video 0.9.8 2B distilled (Lightricks) makes a moving 480×832 clip for a
shot in seconds on the lab GPU (RTX 4000 Ada, 20 GB): ~7 s for 4 s of video,
~13–20 s with CPU offload for longer clips (experiments/video_e5, E5).
The renderer crops/scales it to 1080×1920 like a stock clip.

Why text-to-video and not image-to-video on creator photos: E5 showed small
open models break real footage (food melts, hands dissolve), so creator photos
keep the Ken Burns move and generated clips are B-roll for illustrative
shots (landscapes, silhouettes, slow motion), which the model does well.

The model is one single-file checkpoint with the 0.9.5 layout: its transformer
and VAE load from the file, the T5 text encoder / tokenizer / scheduler from
the cached Lightricks/LTX-Video-0.9.5 repo. Sampling follows Lightricks'
distilled config (configs/ltxv-2b-0.9.8-distilled.yaml): fixed timesteps, no
CFG. VIDEO_CLIP_UPSCALE=1 adds their multi-scale pass (2/3-size pass →
latent upscaler → short refine at full size): sharper, ~3× slower.

Needs torch ≥ 2.4 + diffusers ≥ 0.35 (the video venv, ~/.venvs/viralhook-video).
Without them, or without CUDA, `clip_gen_enabled()` is False and the asset
chain falls through to SDXL stills.

VIDEO_CLIP_MODEL=wan14 swaps in Wan 2.2 T2V A14B, 4-bit GGUF (Q4_K_M) with the
lightx2v Lightning LoRA (4 steps, no CFG): far better motion, physics and
detail than LTX on every E5b prompt (black hole, Saturn, cricket ball seam,
biryani), but ~2.8 min per 5 s clip (LTX: ~16 s). For pre-rendered demo
videos, not live ones. See WanClipGen.

Config (.env, optional):
  VIDEO_CLIP_GEN     = auto | ltx | off     (auto = on when diffusers + CUDA exist)
  VIDEO_CLIP_MODEL   = ltx | wan14          (default ltx)
  VIDEO_CLIP_UPSCALE = 0 | 1                (LTX only)
"""

from __future__ import annotations

import gc
import importlib.util
import math
import os
from pathlib import Path

LTX_REPO = "Lightricks/LTX-Video"
LTX_FILE = "ltxv-2b-0.9.8-distilled.safetensors"
LTX_BASE = "Lightricks/LTX-Video-0.9.5"            # T5, tokenizer, scheduler, configs
UPSCALER = "Lightricks/ltxv-spatial-upscaler-0.9.7"
WIDTH, HEIGHT, FPS = 480, 832, 24
LOW_W, LOW_H = 448, 800                            # upscale path: 448×800 → 896×1600
MAX_FRAMES = 161                                   # ~6.7 s; the renderer loops a shorter clip
DISTILLED_TIMESTEPS = [1000, 993, 987, 981, 975, 909, 725, 0.03]
REFINE_TIMESTEPS = [1000, 909, 725, 421, 0]
NEGATIVE = "worst quality, blurry, jittery, distorted, deformed, text, watermark"
# No "vertical phone video": LTX drew phones in the frame (agentpoly render,
# 2026-12-03). The 480×832 size already makes the clip vertical.
VIDEO_STYLE = "slow cinematic camera movement, natural motion, realistic lighting"
PEOPLE_HINT = "people fully dressed in everyday clothes, seen from behind or in silhouette, faces not visible"
# Creators whose footage is animation: the medium leads the prompt (LTX weighs
# early words most), there is no "realistic", and characters are allowed
# (cartoon faces don't break the way real ones do).
STYLISED_MEDIUM = {
    "3D animated render": "3D animated cartoon scene, stylised CGI characters, animated film render",
    "flat 2D illustration": "2D animated cartoon, flat vector illustration style",
    "anime illustration": "anime style animation, cel shaded",
}
STYLISED_MOTION = ("characters fully dressed in casual clothes with sleeves, smooth character animation, "
                   "slow camera movement")


class ClipGenError(RuntimeError):
    """A clip could not be generated."""

    pass


def _available() -> bool:
    """True if the needed packages and a GPU are present."""
    if importlib.util.find_spec("diffusers") is None or importlib.util.find_spec("torch") is None:
        return False
    try:
        import diffusers
        import torch
        major, minor = (int(x) for x in diffusers.__version__.split(".")[:2])
        return torch.cuda.is_available() and (major, minor) >= (0, 35)
    except Exception:
        return False


def clip_gen_enabled() -> bool:
    """True if AI clips are turned on and can run here."""
    mode = os.getenv("VIDEO_CLIP_GEN", "auto").strip().lower()
    if mode in ("off", "none", "0", "false"):
        return False
    return _available()


def frames_for(seconds: float) -> int:
    """Smallest LTX length (8k+1 frames) covering `seconds`, capped at MAX_FRAMES."""
    n = max(9, math.ceil(seconds * FPS))
    return min(MAX_FRAMES, 8 * math.ceil((n - 1) / 8) + 1)


def video_prompt(query: str, scene_words: list[str] | None = None, look: list[str] | None = None,
                 people: bool = True) -> str:
    """
    Prompt for the video model: shot query, scene keywords, creator look, motion/style.
    Unlike SDXL (image_prompt), people are allowed but steered to silhouettes /
    backs, where the model doesn't break faces and hands.
    The creator's lighting / colour carry over; their usual *setting* does not
    (a desk-workspace creator's cliff shot must stay a cliff), nor "photo".
    Animated creators (STYLISED_MEDIUM) get the medium first, keep their
    setting, and get no "realistic" / silhouette wording.
    """
    from .creator_visual import LOOK_VOCAB

    look = list(look or [])
    medium = next((t for t in look if t in STYLISED_MEDIUM), None)
    if medium:
        # An animated creator's world (their room, their office) is part of the
        # brand, so the setting stays; the medium goes first.
        rest = [t for t in look if t not in LOOK_VOCAB["medium"]]
        parts = [STYLISED_MEDIUM[medium], query, " ".join(scene_words or []), ", ".join(rest),
                 STYLISED_MOTION]
        return ", ".join(p for p in parts if p)

    drop = set(LOOK_VOCAB["setting"]) | {"photorealistic photo"}
    look = [t for t in look if t not in drop]
    parts = [query, " ".join(scene_words or []), ", ".join(look), VIDEO_STYLE]
    if people:
        parts.append(PEOPLE_HINT)
    return ", ".join(p for p in parts if p)


class LTXClipGen:
    """Lazy-loaded LTX-Video 0.9.8 2B distilled text-to-video pipeline."""

    name = "ltx098"

    @staticmethod
    def frames(seconds: float) -> int:
        """Number of frames for a clip length."""
        return frames_for(seconds)

    def prepare(self, prompts: list[str]):
        """Nothing to precompute (T5 stays loaded with the pipeline)."""

    def __init__(self, upscale: bool | None = None):
        """Read the upscale setting; the model loads on first use."""
        self.upscale = (os.getenv("VIDEO_CLIP_UPSCALE", "0").strip().lower() in ("1", "true", "yes")
                        if upscale is None else upscale)
        self._pipe = None
        self._upsampler = None

    def _load(self):
        """Load LTX-Video once."""
        if self._pipe is not None:
            return self._pipe
        try:
            import torch
            from diffusers import AutoencoderKLLTXVideo, LTXConditionPipeline, LTXVideoTransformer3DModel
            from huggingface_hub import hf_hub_download
        except ImportError as e:
            raise ClipGenError("diffusers/torch not installed (use the video venv)") from e
        if not torch.cuda.is_available():
            raise ClipGenError("LTX-Video needs a CUDA GPU")

        ckpt = hf_hub_download(LTX_REPO, LTX_FILE)
        transformer = LTXVideoTransformer3DModel.from_single_file(ckpt, torch_dtype=torch.bfloat16)
        vae = AutoencoderKLLTXVideo.from_single_file(ckpt, torch_dtype=torch.bfloat16)
        pipe = LTXConditionPipeline.from_pretrained(LTX_BASE, transformer=transformer, vae=vae,
                                                    torch_dtype=torch.bfloat16)
        # T5-XXL (~9 GB) leaves the GPU while the transformer denoises: clips up
        # to ~6.7 s fit next to Kokoro / CLIP on a 20 GB card
        pipe.enable_model_cpu_offload()
        pipe.vae.enable_tiling()
        pipe.set_progress_bar_config(disable=True)
        if self.upscale:
            from diffusers import LTXLatentUpsamplePipeline
            self._upsampler = LTXLatentUpsamplePipeline.from_pretrained(
                UPSCALER, vae=pipe.vae, torch_dtype=torch.bfloat16).to("cuda")
            self._upsampler.set_progress_bar_config(disable=True)
        self._pipe = pipe
        return pipe

    def _frames(self, prompt: str, frames: int, seed: int):
        """Generate the frames of one clip."""
        import torch
        pipe = self._load()
        gen = lambda: torch.Generator("cuda").manual_seed(seed)  # noqa: E731
        common = dict(prompt=prompt, negative_prompt=NEGATIVE, num_frames=frames, frame_rate=FPS,
                      decode_timestep=0.05, decode_noise_scale=0.025, guidance_scale=1.0)
        if not self.upscale:
            return pipe(width=WIDTH, height=HEIGHT, timesteps=DISTILLED_TIMESTEPS, generator=gen(),
                        **common).frames[0]
        common.update(image_cond_noise_scale=0.0, guidance_rescale=0.7)
        latents = pipe(width=LOW_W, height=LOW_H, timesteps=DISTILLED_TIMESTEPS, generator=gen(),
                       output_type="latent", **common).frames
        up = self._upsampler(latents=latents, adain_factor=1.0, output_type="latent").frames
        return pipe(width=LOW_W * 2, height=LOW_H * 2, latents=up, denoise_strength=0.999,
                    timesteps=REFINE_TIMESTEPS, generator=gen(), **common).frames[0]

    def generate(self, prompt: str, seconds: float, out_path: str | Path, seed: int = 0) -> Path:
        """Clip of at least `seconds` (up to MAX_FRAMES) for `prompt`, written as MP4."""
        from diffusers.utils import export_to_video

        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        frames = self._frames(prompt, frames_for(seconds), seed)
        tmp = out_path.with_suffix(".part.mp4")
        export_to_video(frames, str(tmp), fps=FPS)
        tmp.replace(out_path)
        return out_path

    def unload(self):
        """Free the GPU memory."""
        self._pipe = self._upsampler = None
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass


# --- Wan 2.2 A14B, 4-bit ------------------------------------------------------
WAN_BASE = "Wan-AI/Wan2.2-T2V-A14B-Diffusers"           # VAE, tokenizer, scheduler, configs
WAN_TEXT_ENCODER = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"    # the same umT5-XXL weights
WAN_GGUF_REPO = "QuantStack/Wan2.2-T2V-A14B-GGUF"
WAN_LORA_REPO = "lightx2v/Wan2.2-Lightning"
WAN_LORA_DIR = "Wan2.2-T2V-A14B-4steps-lora-rank64-Seko-V1.1"
WAN_FPS, WAN_MIN_FRAMES, WAN_MAX_FRAMES = 16, 33, 81   # 81 frames = 5 s, the model's training length
WAN_STEPS = 4


def wan_frames(seconds: float) -> int:
    """Wan length (4k+1 frames at 16 fps) covering `seconds`, between 2 and 5 s."""
    n = max(WAN_MIN_FRAMES, math.ceil(seconds * WAN_FPS))
    return min(WAN_MAX_FRAMES, 4 * math.ceil((n - 1) / 4) + 1)


class WanClipGen:
    """
    Wan 2.2 T2V A14B (two experts: high noise, then low noise), Q4_K_M GGUF,
    Lightning LoRA. Memory on the lab PC (20 GB GPU, 30 GB RAM): the umT5-XXL
    encoder (11 GB) and the two experts (9.6 GB each) don't fit in RAM
    together, so prepare() encodes every prompt of the video first and frees
    the encoder; the experts then sit in RAM and model CPU offload moves one
    at a time to the GPU (14.5 GB peak). A prompt that wasn't prepared
    unloads the experts, is encoded, and they reload (~40 s).
    """

    name = "wan14q4"
    upscale = False

    def __init__(self, quant: str | None = None):
        """Choose the compressed model version; it loads on first use."""
        self.quant = quant or os.getenv("VIDEO_WAN_QUANT", "Q4_K_M")
        self._pipe = None
        self._embeds: dict = {}

    @staticmethod
    def frames(seconds: float) -> int:
        """Number of frames for a clip length."""
        return wan_frames(seconds)

    def prepare(self, prompts: list[str]):
        """Encode `prompts` with umT5 (GPU, then freed); kept on the CPU for generate()."""
        todo = [p for p in dict.fromkeys(prompts) if p and p not in self._embeds]
        if not todo:
            return
        try:
            import torch
            from transformers import AutoTokenizer, UMT5EncoderModel
        except ImportError as e:
            raise ClipGenError("transformers/torch not installed (use the video venv)") from e
        self.unload()            # the experts and the encoder never share RAM
        tok = AutoTokenizer.from_pretrained(WAN_BASE, subfolder="tokenizer")
        enc = UMT5EncoderModel.from_pretrained(WAN_TEXT_ENCODER, subfolder="text_encoder",
                                               torch_dtype=torch.bfloat16).to("cuda")
        for text in todo:
            ids = tok([text], padding="max_length", max_length=512, truncation=True,
                      add_special_tokens=True, return_attention_mask=True, return_tensors="pt")
            with torch.no_grad():
                h = enc(ids.input_ids.cuda(), ids.attention_mask.cuda()).last_hidden_state
            n = int(ids.attention_mask.sum())
            # as WanPipeline._get_t5_prompt_embeds: real tokens, zero-padded to 512
            self._embeds[text] = torch.cat([h[0, :n], h.new_zeros(512 - n, h.shape[-1])])[None].cpu()
        del enc
        _empty_cuda()

    def _load(self):
        """Load Wan 2.2 once."""
        if self._pipe is not None:
            return self._pipe
        try:
            import torch
            from diffusers import (AutoencoderKLWan, FlowMatchEulerDiscreteScheduler, GGUFQuantizationConfig,
                                   WanPipeline, WanTransformer3DModel)
            from huggingface_hub import hf_hub_download
        except ImportError as e:
            raise ClipGenError("diffusers/torch/gguf not installed (use the video venv)") from e
        if not torch.cuda.is_available():
            raise ClipGenError("Wan needs a CUDA GPU")
        q = GGUFQuantizationConfig(compute_dtype=torch.bfloat16)
        experts = []
        for sub, folder in (("HighNoise", "transformer"), ("LowNoise", "transformer_2")):
            path = hf_hub_download(WAN_GGUF_REPO, f"{sub}/Wan2.2-T2V-A14B-{sub}-{self.quant}.gguf")
            experts.append(WanTransformer3DModel.from_single_file(
                path, quantization_config=q, config=WAN_BASE, subfolder=folder, torch_dtype=torch.bfloat16))
        vae = AutoencoderKLWan.from_pretrained(WAN_BASE, subfolder="vae", torch_dtype=torch.float32)
        pipe = WanPipeline.from_pretrained(WAN_BASE, transformer=experts[0], transformer_2=experts[1], vae=vae,
                                           text_encoder=None, tokenizer=None, torch_dtype=torch.bfloat16)
        # Lightning is distilled for flow-matching Euler with shift 5
        pipe.scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config, shift=5.0)
        pipe.load_lora_weights(WAN_LORA_REPO, weight_name=f"{WAN_LORA_DIR}/high_noise_model.safetensors",
                               adapter_name="light")
        pipe.load_lora_weights(WAN_LORA_REPO, weight_name=f"{WAN_LORA_DIR}/low_noise_model.safetensors",
                               adapter_name="light_2", load_into_transformer_2=True)
        pipe.enable_model_cpu_offload()
        pipe.set_progress_bar_config(disable=True)
        self._pipe = pipe
        return pipe

    def generate(self, prompt: str, seconds: float, out_path: str | Path, seed: int = 0) -> Path:
        """Clip of at least `seconds` (2-5 s) for `prompt`, written as MP4 at 16 fps."""
        import torch
        from diffusers.utils import export_to_video

        if prompt not in self._embeds:
            self.prepare([prompt])
        pipe = self._load()
        frames = pipe(prompt_embeds=self._embeds[prompt].cuda(), width=WIDTH, height=HEIGHT,
                      num_frames=wan_frames(seconds), num_inference_steps=WAN_STEPS,
                      guidance_scale=1.0, guidance_scale_2=1.0,
                      generator=torch.Generator("cpu").manual_seed(seed)).frames[0]
        out_path = Path(out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = out_path.with_suffix(".part.mp4")
        export_to_video(frames, str(tmp), fps=WAN_FPS)
        tmp.replace(out_path)
        return out_path

    def unload(self):
        """Free the GPU memory."""
        self._pipe = None
        _empty_cuda()


def _empty_cuda():
    """Release unused GPU memory."""
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass


def make_clip_gen():
    """The clip model VIDEO_CLIP_MODEL names: ltx (default) or wan14."""
    model = os.getenv("VIDEO_CLIP_MODEL", "ltx").strip().lower()
    return WanClipGen() if model in ("wan", "wan14", "wan2.2") else LTXClipGen()


__all__ = ["LTXClipGen", "ClipGenError", "clip_gen_enabled", "frames_for", "video_prompt"]
