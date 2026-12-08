"""
E5b — Wan 2.2 T2V A14B, 4-bit GGUF (Q4_K_M) + Lightning 4-step LoRA, on a 20 GB GPU
===================================================================================
The 5B model in bf16 took ~8 min per clip (50 steps, CPU offload) and failed on
food. This tries the larger 14B MoE model quantized to 4 bits, with the
lightx2v Lightning LoRA (4 steps, no CFG):

  1. umT5 text encoder (bf16, ~11 GB) encodes every prompt, then is freed
  2. high-noise and low-noise experts (Q4_K_M GGUF, ~9.6 GB each) stay in CPU
     RAM; model CPU offload moves one at a time to the GPU
  3. Wan 2.1 VAE decodes 81 frames (5 s at 16 fps), 480x832 vertical

Run (video venv):
  ~/.venvs/viralhook-video/bin/python experiments/video_e5/bench_wan14_gguf.py --out DIR [--only space_bh]
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import time
from pathlib import Path

import torch

BASE = "Wan-AI/Wan2.2-T2V-A14B-Diffusers"           # vae, tokenizer, scheduler, configs
TEXT_ENCODER = "Wan-AI/Wan2.2-TI2V-5B-Diffusers"    # same umT5-XXL, already cached
GGUF_REPO = "QuantStack/Wan2.2-T2V-A14B-GGUF"
QUANT = os.getenv("WAN_QUANT", "Q4_K_M")
LORA_REPO = "lightx2v/Wan2.2-Lightning"
LORA_DIR = "Wan2.2-T2V-A14B-4steps-lora-rank64-Seko-V1.1"

PROMPTS = {
    "space_bh": "A colossal black hole with a glowing orange accretion disk swirling around it, light bending "
                "around the dark event horizon, distant stars stretching into streaks, deep space, slow push in, "
                "cinematic dramatic lighting, deep blue and purple tones, high contrast.",
    "space_saturn": "The planet Saturn with its wide pale golden icy rings, sunlight glinting off the ring "
                    "particles, a small grey moon drifting past in the foreground, black starry space, slow "
                    "orbiting camera movement, high contrast, cinematic.",
    "cricket": "A red leather cricket ball with a raised white stitched seam flies through the air toward three "
               "wooden stumps on a green grass pitch, the ball hits the stumps and the bails fly off, stadium "
               "floodlights at night, slow motion tracking shot.",
    "biryani": "A large copper pot of steaming chicken biryani, long saffron-yellow and white rice grains with "
               "tender chicken pieces, fried onions and mint on top, thick steam rising, warm restaurant light, "
               "slow push in at pot level.",
}
NEGATIVE = ""   # guidance 1.0 (Lightning): the negative prompt is not used


def gb() -> float:
    """Peak GPU memory in GB."""
    return torch.cuda.max_memory_allocated() / 1e9


def encode(prompts: dict[str, str]) -> dict[str, torch.Tensor]:
    """Encode the prompts first, so the text model can leave the GPU."""
    from transformers import AutoTokenizer, UMT5EncoderModel
    t0 = time.time()
    tok = AutoTokenizer.from_pretrained(BASE, subfolder="tokenizer")
    enc = UMT5EncoderModel.from_pretrained(TEXT_ENCODER, subfolder="text_encoder",
                                           torch_dtype=torch.bfloat16).to("cuda")
    out = {}
    for name, text in prompts.items():
        ids = tok([text], padding="max_length", max_length=512, truncation=True,
                  add_special_tokens=True, return_attention_mask=True, return_tensors="pt")
        with torch.no_grad():
            h = enc(ids.input_ids.cuda(), ids.attention_mask.cuda()).last_hidden_state
        n = int(ids.attention_mask.sum())
        # same as WanPipeline._get_t5_prompt_embeds: keep real tokens, zero-pad to 512
        emb = torch.cat([h[0, :n], h.new_zeros(512 - n, h.shape[-1])])[None]
        out[name] = emb.to(torch.bfloat16).cpu()
    del enc
    gc.collect(); torch.cuda.empty_cache()
    print(f"[encode] {len(out)} prompts in {time.time() - t0:.1f}s, peak {gb():.1f} GB", flush=True)
    return out


def load_pipe():
    """Load the 4-bit Wan model with the Lightning LoRA."""
    from diffusers import (AutoencoderKLWan, FlowMatchEulerDiscreteScheduler, GGUFQuantizationConfig,
                           WanPipeline, WanTransformer3DModel)
    from huggingface_hub import hf_hub_download
    t0 = time.time()
    q = GGUFQuantizationConfig(compute_dtype=torch.bfloat16)
    experts = []
    for sub in ("HighNoise", "LowNoise"):
        path = hf_hub_download(GGUF_REPO, f"{sub}/Wan2.2-T2V-A14B-{sub}-{QUANT}.gguf")
        experts.append(WanTransformer3DModel.from_single_file(
            path, quantization_config=q, config=BASE,
            subfolder="transformer" if sub == "HighNoise" else "transformer_2", torch_dtype=torch.bfloat16))
    vae = AutoencoderKLWan.from_pretrained(BASE, subfolder="vae", torch_dtype=torch.float32)
    pipe = WanPipeline.from_pretrained(BASE, transformer=experts[0], transformer_2=experts[1], vae=vae,
                                       text_encoder=None, tokenizer=None, torch_dtype=torch.bfloat16)
    # Lightning is distilled for flow-matching Euler with shift 5
    pipe.scheduler = FlowMatchEulerDiscreteScheduler.from_config(pipe.scheduler.config, shift=5.0)
    lora = os.getenv("WAN_LORA", "1") == "1"
    if lora:
        pipe.load_lora_weights(LORA_REPO, weight_name=f"{LORA_DIR}/high_noise_model.safetensors",
                               adapter_name="light")
        pipe.load_lora_weights(LORA_REPO, weight_name=f"{LORA_DIR}/low_noise_model.safetensors",
                               adapter_name="light_2", load_into_transformer_2=True)
    pipe.enable_model_cpu_offload()
    print(f"[load] {QUANT} experts + VAE{' + Lightning LoRA' if lora else ''} in {time.time() - t0:.1f}s",
          flush=True)
    return pipe, lora


def main():
    """Command line entry point."""
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--frames", type=int, default=81)
    ap.add_argument("--width", type=int, default=480)
    ap.add_argument("--height", type=int, default=832)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    prompts = {k: v for k, v in PROMPTS.items() if not a.only or k in a.only}

    embeds = encode(prompts)
    pipe, lora = load_pipe()
    steps, cfg = (4, 1.0) if lora else (30, 4.0)
    from diffusers.utils import export_to_video
    for name, emb in embeds.items():
        torch.cuda.reset_peak_memory_stats()
        t0 = time.time()
        frames = pipe(prompt_embeds=emb.cuda(),
                      negative_prompt_embeds=None if cfg <= 1 else torch.zeros_like(emb).cuda(),
                      width=a.width, height=a.height, num_frames=a.frames, num_inference_steps=steps,
                      guidance_scale=cfg, guidance_scale_2=cfg,
                      generator=torch.Generator("cpu").manual_seed(a.seed)).frames[0]
        dt = time.time() - t0
        export_to_video(frames, str(out / f"{name}.mp4"), fps=16)
        rec = {"model": f"wan2.2-a14b-{QUANT}", "lora": lora, "clip": name, "seconds": round(dt, 1),
               "peak_gb": round(gb(), 2), "steps": steps, "size": f"{a.width}x{a.height}x{a.frames}"}
        print(json.dumps(rec), flush=True)
        with open(out / "results.jsonl", "a") as f:
            f.write(json.dumps(rec) + "\n")


if __name__ == "__main__":
    main()
