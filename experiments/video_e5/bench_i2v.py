"""
E5 — Image-to-video models for Module 4: Wan 2.2 TI2V-5B vs LTX-Video 0.9.5
===========================================================================
Question: which local open video model should turn a shot's still (a creator
photo, or a generated image) into a real moving clip on this machine's GPU
(RTX 4000 Ada, 20 GB)? It replaces the Ken Burns zoom on stills.

Same inputs for both models: 4 creator frames (stand-ins for creator photos,
taken from their own reels) + 1 text-only scene; same size (480×832 portrait),
same length (121 frames = ~5 s at 24 fps), same seed. Each model uses its
recommended steps / guidance (Wan 50 / 5.0, LTX 40 / 3.0).

Measured per clip (run):
  seconds       generation time (model already loaded)
  peak_vram_gb  torch.cuda.max_memory_allocated
Measured per clip (score, transformers CLIP ViT-B/32):
  input_keep    CLIP cosine(input image, last frame)  — does it stay the creator's scene?
  prompt_match  CLIP cosine(prompt, middle frame)     — does it show the clip idea?
  motion        mean |frame[t] − frame[t−1]| (0–255) — 0 = frozen picture
A sheet (first / middle / last frame per clip) is written for looking at.

Runs in the video venv (torch 2.8, diffusers 0.35), not the app's:
  ~/.venvs/viralhook-video/bin/python experiments/video_e5/bench_i2v.py run --models ltx wan
  ~/.venvs/viralhook-video/bin/python experiments/video_e5/bench_i2v.py score
Outputs: experiments/video_e5/outputs/<model>/<scene>.mp4 (git-ignored), results.jsonl, sheet_<model>.jpg
"""

from __future__ import annotations

import argparse
import gc
import json
import time
from pathlib import Path

HERE = Path(__file__).parent
INPUTS, OUT = HERE / "inputs", HERE / "outputs"
RESULTS = OUT / "results.jsonl"

WIDTH, HEIGHT, FRAMES, FPS, SEED = 480, 832, 121, 24, 0
NEGATIVE = ("worst quality, low quality, blurry, jittery, distorted, warped text, deformed hands, "
            "static, frozen, watermark")

SCENES = [
    ("kabab_a", "kabab_a.jpg", "Close-up of chapli kababs frying in bubbling oil in a huge iron pan at a "
     "Peshawar street stall, steam rising, a spatula lifts a kabab, handheld camera slowly pushes in."),
    ("kabab_b", "kabab_b.jpg", "A cook at a street food stall slides fresh chapli kababs into a giant pan of "
     "hot oil, his hands moving quickly, motorbikes pass on the road behind, natural daylight."),
    ("paye", "paye.jpg", "Slow upward camera tilt over the front of an old restaurant building with a golden "
     "sign, clouds drifting across the sky, tree leaves moving in the wind."),
    ("sunscreen", "sunscreen.jpg", "A hand slowly turns a sunscreen box toward the camera, soft indoor light, "
     "shallow depth of field, product review video."),
    ("biryani_t2v", None, "A steaming plate of Pakistani chicken biryani on a wooden table in a busy Karachi "
     "restaurant, the camera slowly circles the plate, warm light, vertical phone video."),
]

# Illustrative niche (motivation): footage supports the voiceover, it does not have
# to be real. Text-to-video, slow motion, big simple shapes, no hands or text.
ILLUSTRATIVE = [
    ("mot_sunrise", None, "A lone hiker stands on a mountain ridge at sunrise, seen from behind as a "
     "silhouette, golden light spreads over the valley and clouds, slow cinematic push-in."),
    ("mot_runner", None, "A young man jogs alone on an empty road at dawn, seen from behind, mist over the "
     "fields on both sides, the camera follows him slowly, cinematic, soft warm light."),
    ("mot_rain", None, "Raindrops slide down a window at night, blurred city lights glow behind the glass, "
     "slow and calm, moody cinematic close-up."),
    ("mot_ocean", None, "Large ocean waves crash against dark rocks at golden hour, spray rising in the air, "
     "slow motion, cinematic wide shot."),
    ("mot_cliff", None, "A person stands at the edge of a cliff above a sea of clouds, wind moving their jacket, "
     "the camera slowly rises behind them, epic cinematic landscape."),
]
SETS = {"documentary": (SCENES, 121), "illustrative": (ILLUSTRATIVE, 97)}   # (scenes, frames = 8k+1)

LTX098_FILE = "ltxv-2b-0.9.8-distilled.safetensors"   # single file in Lightricks/LTX-Video
MODELS = {
    "ltx": {"repo": "Lightricks/LTX-Video-0.9.5", "steps": 40, "guidance": 3.0},
    "wan": {"repo": "Wan-AI/Wan2.2-TI2V-5B-Diffusers", "steps": 50, "guidance": 5.0},
    # Distilled: Lightricks' first-pass schedule (configs/ltxv-2b-0.9.8-distilled.yaml), no CFG.
    # Single pass at full size; the official recipe adds a 2/3-size pass + latent upscaler.
    "ltx098": {"repo": "Lightricks/LTX-Video", "steps": 8, "guidance": 1.0,
               "timesteps": [1000, 993, 987, 981, 975, 909, 725, 0.03]},
}


def _image(name: str | None):
    """The start image, cropped to the output size (None for text-only)."""
    from PIL import Image, ImageOps
    if not name:
        return None
    # cover-crop to the output size so both models get the same frame
    return ImageOps.fit(Image.open(INPUTS / name).convert("RGB"), (WIDTH, HEIGHT))


def load(model: str, offload: bool):
    """Load one video model."""
    import torch
    cfg = MODELS[model]
    if model == "ltx":
        from diffusers import LTXConditionPipeline
        pipe = LTXConditionPipeline.from_pretrained(cfg["repo"], torch_dtype=torch.bfloat16)
    elif model == "ltx098":
        # 2B 0.9.8 has the 0.9.5 layout: its transformer + VAE from the single file,
        # T5 text encoder / tokenizer / scheduler from the cached 0.9.5 repo.
        from diffusers import AutoencoderKLLTXVideo, LTXConditionPipeline, LTXVideoTransformer3DModel
        from huggingface_hub import hf_hub_download
        ckpt = hf_hub_download(cfg["repo"], LTX098_FILE)
        tr = LTXVideoTransformer3DModel.from_single_file(ckpt, torch_dtype=torch.bfloat16)
        vae = AutoencoderKLLTXVideo.from_single_file(ckpt, torch_dtype=torch.bfloat16)
        pipe = LTXConditionPipeline.from_pretrained(MODELS["ltx"]["repo"], transformer=tr, vae=vae,
                                                    torch_dtype=torch.bfloat16)
    else:
        from diffusers import AutoencoderKLWan, WanImageToVideoPipeline
        vae = AutoencoderKLWan.from_pretrained(cfg["repo"], subfolder="vae", torch_dtype=torch.float32)
        pipe = WanImageToVideoPipeline.from_pretrained(cfg["repo"], vae=vae, torch_dtype=torch.bfloat16)
    if offload:
        pipe.enable_model_cpu_offload()
    else:
        pipe.to("cuda")
    # Wan 2.2's VAE (patchified, 16x compression) breaks under tiled encode in
    # diffusers 0.35 (conv expects 12 channels, gets 3) and does not need it.
    if model != "wan" and hasattr(pipe, "vae") and hasattr(pipe.vae, "enable_tiling"):
        pipe.vae.enable_tiling()
    return pipe


def generate(model: str, pipe, image, prompt: str, frames: int):
    """Generate one clip."""
    import torch
    cfg = MODELS[model]
    gen = torch.Generator("cuda").manual_seed(SEED)
    common = dict(prompt=prompt, negative_prompt=NEGATIVE, width=WIDTH, height=HEIGHT, num_frames=frames,
                  num_inference_steps=cfg["steps"], guidance_scale=cfg["guidance"], generator=gen)
    if model == "ltx098":
        common.pop("num_inference_steps")
        common.update(timesteps=cfg["timesteps"], decode_timestep=0.05, decode_noise_scale=0.025)
    if model in ("ltx", "ltx098"):
        from diffusers.pipelines.ltx.pipeline_ltx_condition import LTXVideoCondition
        conditions = [LTXVideoCondition(image=image, frame_index=0)] if image is not None else None
        return pipe(conditions=conditions, frame_rate=FPS, **common).frames[0]
    if image is None:
        # TI2V-5B is one model for text and image input; the I2V pipeline needs an
        # image, so a text-only scene starts from a plain mid-grey frame.
        from PIL import Image
        image = Image.new("RGB", (WIDTH, HEIGHT), (128, 128, 128))
    return pipe(image=image, **common).frames[0]


def run(models: list[str], offload: bool, scenes: list[str] | None, scene_set: str) -> None:
    """Generate every scene with every model and record time and memory."""
    import torch
    from diffusers.utils import export_to_video

    scene_list, n_frames = SETS[scene_set]
    done = {(r["model"], r["scene"]) for r in _read()}
    for model in models:
        todo = [s for s in scene_list if (model, s[0]) not in done and (not scenes or s[0] in scenes)]
        if not todo:
            continue
        t = time.time()
        pipe = load(model, offload)
        load_s = round(time.time() - t, 1)
        print(f"[{model}] loaded in {load_s}s (offload={offload})", flush=True)
        (OUT / model).mkdir(parents=True, exist_ok=True)
        for scene, image_name, prompt in todo:
            torch.cuda.reset_peak_memory_stats()
            torch.cuda.synchronize()
            t = time.time()
            frames = generate(model, pipe, _image(image_name), prompt, n_frames)
            torch.cuda.synchronize()
            secs = round(time.time() - t, 1)
            path = OUT / model / f"{scene}.mp4"
            export_to_video(frames, str(path), fps=FPS)
            rec = {"model": model, "set": scene_set, "scene": scene, "input": image_name, "prompt": prompt,
                   "seconds": secs, "load_seconds": load_s, "offload": offload,
                   "peak_vram_gb": round(torch.cuda.max_memory_allocated() / 1e9, 2),
                   "frames": len(frames), "size": f"{WIDTH}x{HEIGHT}", "steps": MODELS[model]["steps"],
                   "video": str(path.relative_to(HERE))}
            with open(RESULTS, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
            print(f"[{model}] {scene}: {secs}s, peak {rec['peak_vram_gb']} GB", flush=True)
        del pipe
        gc.collect()
        torch.cuda.empty_cache()


def _read() -> list[dict]:
    """Read the saved results."""
    if not RESULTS.exists():
        return []
    return [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines() if line.strip()]


def _frames(path: Path):
    """All frames of a video."""
    import imageio.v3 as iio
    return list(iio.imiter(path))


def score() -> None:
    """CLIP fidelity / prompt match / motion per clip, contact sheets, and results.md."""
    import numpy as np
    import torch
    from PIL import Image
    from transformers import CLIPModel, CLIPProcessor

    clip = CLIPModel.from_pretrained("openai/clip-vit-base-patch32").eval()
    proc = CLIPProcessor.from_pretrained("openai/clip-vit-base-patch32")

    def img_vec(images):
        """CLIP vectors of images."""
        with torch.no_grad():
            v = clip.get_image_features(**proc(images=images, return_tensors="pt"))
        return torch.nn.functional.normalize(v, dim=-1)

    def txt_vec(text):
        """CLIP vector of a text."""
        with torch.no_grad():
            v = clip.get_text_features(**proc(text=[text], return_tensors="pt", padding=True, truncation=True))
        return torch.nn.functional.normalize(v, dim=-1)

    recs = _read()
    sheets: dict[str, list] = {}
    for r in recs:
        frames = _frames(HERE / r["video"])
        first, mid, last = (Image.fromarray(frames[i]) for i in (0, len(frames) // 2, -1))
        arr = np.stack([f.astype(np.float32) for f in frames])
        r["motion"] = round(float(np.abs(np.diff(arr, axis=0)).mean()), 2)
        r["prompt_match"] = round(float(img_vec([mid]) @ txt_vec(r["prompt"]).T), 3)
        if r.get("input"):
            src = Image.open(INPUTS / r["input"]).convert("RGB")
            r["input_keep"] = round(float(img_vec([src]) @ img_vec([last]).T), 3)
        sheets.setdefault(r["model"], []).append((r["scene"], [first, mid, last]))

    for model, rows in sheets.items():
        w, h = WIDTH // 2, HEIGHT // 2
        sheet = Image.new("RGB", (3 * w, len(rows) * h), "white")
        for y, (_, imgs) in enumerate(rows):
            for x, im in enumerate(imgs):
                sheet.paste(im.resize((w, h)), (x * w, y * h))
        sheet.save(OUT / f"sheet_{model}.jpg", quality=85)

    lines = ["# E5 — image-to-video: Wan 2.2 TI2V-5B vs LTX-Video 0.9.5", "",
             f"{WIDTH}×{HEIGHT}, {FRAMES} frames ({FRAMES / FPS:.1f} s at {FPS} fps), seed {SEED}. "
             "input_keep = CLIP(input, last frame), prompt_match = CLIP(prompt, middle frame), "
             "motion = mean frame difference (0 = still).", "",
             "| Model | Scene | Seconds | Peak VRAM GB | input_keep | prompt_match | motion |",
             "|---|---|---|---|---|---|---|"]
    for r in recs:
        lines.append(f"| {r['model']} | {r['scene']} | {r['seconds']} | {r['peak_vram_gb']} | "
                     f"{r.get('input_keep', '–')} | {r['prompt_match']} | {r['motion']} |")
    lines += ["", "## Means", "", "| Model | Seconds / 5 s clip | Peak VRAM GB | input_keep | prompt_match | motion |",
              "|---|---|---|---|---|---|"]
    for model in sheets:
        rs = [r for r in recs if r["model"] == model]
        keep = [r["input_keep"] for r in rs if "input_keep" in r]
        mean = lambda xs: round(sum(xs) / len(xs), 3) if xs else "–"  # noqa: E731
        lines.append(f"| {model} | {mean([r['seconds'] for r in rs])} | {max(r['peak_vram_gb'] for r in rs)} | "
                     f"{mean(keep)} | {mean([r['prompt_match'] for r in rs])} | {mean([r['motion'] for r in rs])} |")
    (HERE / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


def main() -> None:
    """Command line entry point."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--models", nargs="+", default=list(MODELS), choices=list(MODELS))
    r.add_argument("--scenes", nargs="*", help="only these scene ids")
    r.add_argument("--set", default="documentary", choices=list(SETS), dest="scene_set",
                   help="documentary = creator photos (food/product), illustrative = motivation T2V")
    r.add_argument("--offload", action="store_true", help="CPU offload (less VRAM, slower)")
    sub.add_parser("score")
    args = p.parse_args()
    if args.cmd == "run":
        run(args.models, args.offload, args.scenes, args.scene_set)
    else:
        score()


if __name__ == "__main__":
    main()
