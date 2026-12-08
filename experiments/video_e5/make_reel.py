"""
Illustrative-niche reel demo — fully local
==========================================
script scene → Kokoro voiceover (word timings) → LTX-Video 0.9.8 2B distilled
clip sized to the voice → captions (ASS) + per-genre look → one 1080×1920 MP4.

Runs in the video venv:
  ~/.venvs/viralhook-video/bin/python experiments/video_e5/make_reel.py discipline
  ~/.venvs/viralhook-video/bin/python experiments/video_e5/make_reel.py phone
Output: experiments/video_e5/outputs/reel/<story>/reel_<story>.mp4 (git-ignored)
"""

from __future__ import annotations

import argparse
import gc
import json
import math
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1]))

import bench_i2v as bench  # noqa: E402

TAIL = 0.35          # default silence after a line before the next scene
MAX_FRAMES = 161     # ~6.7 s; a longer line holds the last frame

# Each scene: (voiceover line, video prompt, tail seconds or None for TAIL).
# Prompts favour what the model does well: slow motion, silhouettes, places, no text.
STORIES = {
    "discipline": {
        "voice": "am_michael", "speed": 0.92, "font": "DejaVu Sans", "font_size": 88,
        "grade": None, "ambience": False,
        "scenes": [
            ("Everyone wants the result. Nobody wants the five A.M. alarm.",
             "A dark bedroom before dawn, a person sits on the edge of the bed in silhouette, cold blue light "
             "through the window, slow cinematic push-in.", None),
            ("Motivation is loud on day one. By day five, it is gone.",
             "A single candle flame flickers in a dark room and slowly fades, smoke curling upward, cinematic "
             "close-up.", None),
            ("Discipline is what gets you out the door when you do not feel like it.",
             "A young man jogs alone on an empty road at dawn, seen from behind, mist over the fields on both "
             "sides, the camera follows him slowly, cinematic, soft warm light.", None),
            ("One small step every day. Nobody sees it. Nobody claps.",
             "A lone person climbs long stone steps up a hill at sunrise, seen from behind, slow camera follow, "
             "cinematic wide shot.", None),
            ("Then one day you look back, and the mountain is below you.",
             "A person stands at the edge of a cliff above a sea of clouds, wind moving their jacket, the camera "
             "slowly rises behind them, epic cinematic landscape.", None),
            ("Start today. Not tomorrow. Today.",
             "Golden sunrise over the ocean, large waves rolling toward the shore, light breaking through the "
             "clouds, slow cinematic wide shot.", None),
        ],
    },
    "phone": {
        "voice": "am_onyx", "speed": 0.86, "font": "DejaVu Serif", "font_size": 80,
        # darker, colder, faded, vignette — horror look
        "grade": "eq=brightness=-0.04:contrast=1.08:saturation=0.6,colorbalance=bs=0.06:bm=0.04,vignette=PI/4",
        "ambience": True,
        "scenes": [
            ("I lost my phone at a bar last night.",
             "A dim crowded bar at night, blurred silhouettes of people, red neon light, smoke in the air, slow "
             "handheld push-in, horror film atmosphere.", None),
            ("Panicking, I borrowed my friend's phone and called my number.",
             "Silhouette of a worried man in a dark bar holding a phone to his ear, red neon backlight, shallow "
             "depth of field, slow push-in, horror film.", None),
            ("Somebody picked up. Nobody spoke.",
             "A smartphone lying face up on a dark wet wooden bar counter, the screen glowing in the darkness, "
             "eerie stillness, very slow push-in, horror film.", 0.8),
            ("Then, a quiet laugh... and the line went dead.",
             "A dark empty corridor behind a bar, a single light bulb flickering, a shadowy figure standing "
             "motionless at the far end, slow push-in, horror film.", 1.0),
            ("I gave up searching and walked home, exhausted.",
             "A man walks alone down an empty city street at night under orange streetlights, seen from behind, "
             "light fog, slow camera follow, horror film atmosphere.", None),
            ("I unlocked my door, walked into my bedroom...",
             "Slow push through a dark apartment hallway toward a half open bedroom door, pale moonlight, "
             "silent, horror film atmosphere.", 0.5),
            ("and there it was. My phone. Right on my nightstand.",
             "A smartphone lying on a wooden nightstand beside a bed in a dark bedroom, pale moonlight from the "
             "window, slow ominous push-in, horror film.", 0.8),
            ("So who answered the call?",
             "A dark bedroom at night, the camera slowly turns toward a tall shadowy figure standing motionless "
             "in the corner, pale moonlight, horror film.", 2.0),
        ],
    },
}


# phone_v2: same story, shot list written for horror — first-person POV (the story is "I"),
# darkness filling most of the frame, the figure hinted at and only revealed at the end,
# sound effects on the beats, fade to black on "the line went dead" and on the last line.
STORIES["phone_v2"] = {
    "voice": "am_onyx", "speed": 0.82, "font": "DejaVu Serif", "font_size": 76,
    "grade": "eq=brightness=-0.06:contrast=1.15:saturation=0.45,colorbalance=bs=0.08:bm=0.05:rh=-0.03,"
             "vignette=PI/3.5,noise=alls=7:allf=t",
    "voice_fx": "aecho=0.8:0.5:35:0.12,lowpass=f=7000",
    "ambience": True, "upscale": True,
    "scenes": [
        {"line": "I lost my phone at a bar last night.",
         "prompt": "First-person POV pushing slowly through a dark crowded bar at night, people's faces turned "
                   "away and out of focus, deep red neon light, thick smoke, handheld camera, most of the frame "
                   "in shadow, unsettling horror film.",
         "sfx": [("bar", 0.0, 0.35)]},
        {"line": "Panicking, I borrowed my friend's phone and called my number.",
         "prompt": "First-person POV looking down at a dark sticky bar floor under bar stools, searching, red "
                   "light from above, shaky handheld camera, shadows, horror film.",
         "sfx": [("ringback", "end-1.2", 0.25)], "tail": 1.6},
        {"line": "Somebody picked up.",
         "prompt": "Extreme close-up of a mobile phone lying face down on a wet dark floor in a black corner, "
                   "a faint glow leaking from under its edges, very slow push-in, almost total darkness, horror film.",
         "sfx": [("breath", 0.4, 0.5)], "tail": 0.6},
        {"line": "Nobody spoke.",
         "prompt": "Very slow push-in toward a pitch-black open doorway at the end of a narrow back room, "
                   "nothing visible inside, dust floating in a thin beam of light, silent, horror film.",
         "tail": 1.4},
        {"line": "Then, a quiet laugh...",
         "prompt": "A long dark corridor lit by one flickering bulb, at the far end a tall human shape half "
                   "hidden in shadow, barely visible, completely still, slow push-in, horror film.",
         "sfx": [("laugh", "end", 0.7)], "tail": 2.4},
        {"line": "and the line went dead.",
         "prompt": "Close-up of a single bare light bulb in a dark corridor flickering and then going out, "
                   "darkness, horror film.",
         "sfx": [("hangup", "end", 0.2)], "tail": 1.4, "fade_out": 0.8},
        {"line": "I gave up searching and walked home, exhausted.",
         "prompt": "First-person POV walking slowly down an empty city street at night, thick fog, flickering "
                   "orange streetlights, long shadows, handheld at walking height, lonely, horror film.",
         "sfx": [("steps", 0.0, 0.45)]},
        {"line": "I unlocked my door, walked into my bedroom...",
         "prompt": "First-person POV as a front door slowly swings open into a pitch-black apartment, faint "
                   "moonlight on the floor, slow push forward into the darkness, horror film.",
         "sfx": [("door", 0.0, 0.5)], "tail": 0.6},
        {"line": "and there it was.",
         "prompt": "First-person POV slowly approaching a nightstand beside a bed in a dark bedroom, pale "
                   "moonlight through thin curtains, the edges of the frame black, slow push-in, horror film.",
         "sfx": [("swell", 0.0, 0.5)], "tail": 0.4},
        {"line": "My phone. Right on my nightstand.",
         "prompt": "Close-up of a mobile phone lying face down on a wooden nightstand in a dark bedroom, a faint "
                   "glow under its edges, pale moonlight, very slow ominous push-in, horror film.",
         "sfx": [("buzz", "end", 0.6)], "tail": 1.6},
        {"line": "So who answered the call?",
         "prompt": "Dark bedroom at night, the camera slowly pans toward the corner of the room where a tall dark "
                   "human figure stands completely still in the shadows, face not visible, pale moonlight, "
                   "horror film.",
         "sfx": [("stinger", "end+0.6", 0.9)], "tail": 3.0, "fade_out": 1.2},
    ],
}

# AudioLDM2 prompts (made by make_sfx.py in the sfx venv): name -> (prompt, seconds).
# ringback / hangup are synthesized exactly with ffmpeg instead (see SYNTH_SFX).
SFX = {
    "phone_v2": {
        "bar": ("muffled crowd chatter in a crowded bar with distant bass music through the walls", 6.0),
        "breath": ("slow quiet breathing on a telephone line with faint static hiss", 4.0),
        "laugh": ("a quiet creepy man chuckling softly in the dark", 3.0),
        "steps": ("slow footsteps on wet pavement at night with light wind", 6.0),
        "door": ("keys jingling, a lock turning, then a wooden door creaking open slowly", 4.5),
        "swell": ("low dark ominous drone slowly rising, horror ambience", 7.0),
        "buzz": ("a mobile phone vibrating on a wooden table", 3.0),
        "stinger": ("deep cinematic horror impact boom with long reverb", 4.0),
    },
}
SYNTH_SFX = {
    # US ringback: 440 + 480 Hz, 2 s on / 4 s off
    "ringback": ("aevalsrc='0.3*(sin(2*PI*440*t)+sin(2*PI*480*t))*lt(mod(t,4),2)':s=24000:d=3.2"),
    # call-ended beeps
    "hangup": ("aevalsrc='0.4*sin(2*PI*480*t)*lt(mod(t,0.45),0.22)':s=24000:d=1.35"),
}


def scene_dict(scene) -> dict:
    """Old stories use (line, prompt, tail) tuples; newer ones dicts."""
    if isinstance(scene, dict):
        return scene
    return {"line": scene[0], "prompt": scene[1], "tail": scene[2]}


def tail(scene) -> float:
    """Silence after a scene, in seconds."""
    t = scene_dict(scene).get("tail")
    return TAIL if t is None else t


def voiceovers(story: dict, out: Path) -> list[dict]:
    """Speak every scene."""
    from pipeline.video.tts import KokoroTTS
    tts = KokoroTTS(voice=story["voice"], lang="a")
    res = []
    for i, sc in enumerate(story["scenes"]):
        sd = scene_dict(sc)
        clip = tts.synthesize(sd["line"], str(out / f"voice_{i}.wav"), speed=story["speed"])
        res.append({"line": sd["line"], "wav": clip.path, "duration": clip.duration, "tail": tail(sc),
                    "words": [w.model_dump() for w in clip.words]})
        print(f"[tts] scene {i}: {clip.duration:.2f}s", flush=True)
    del tts
    gc.collect()
    return res


def frames_for(seconds: float) -> int:
    """Smallest LTX length (8k+1 frames) covering `seconds`, capped at MAX_FRAMES."""
    n = math.ceil(seconds * bench.FPS)
    return min(MAX_FRAMES, 8 * math.ceil((n - 1) / 8) + 1)


def clips(story: dict, scenes: list[dict], out: Path) -> None:
    """Generate every scene's clip."""
    import torch
    from diffusers.utils import export_to_video
    pipe = bench.load("ltx098", offload=True)   # T5 off the GPU: longer clips fit
    upsampler = None
    if story.get("upscale"):
        from diffusers import LTXLatentUpsamplePipeline
        upsampler = LTXLatentUpsamplePipeline.from_pretrained(UPSCALER, vae=pipe.vae, torch_dtype=torch.bfloat16)
        upsampler.to("cuda")
    for i, sc in enumerate(scenes):
        n = frames_for(sc["duration"] + sc["tail"])
        t = time.time()
        prompt = scene_dict(story["scenes"][i])["prompt"]
        if story.get("upscale"):
            frames = generate_upscaled(pipe, upsampler, prompt, n, seed=i)
        else:
            frames = bench.generate("ltx098", pipe, None, prompt, n)
        export_to_video(frames, str(out / f"clip_{i}.mp4"), fps=bench.FPS)
        sc["frames"] = n
        print(f"[video] scene {i}: {n} frames in {time.time() - t:.1f}s", flush=True)
    del pipe
    gc.collect()
    torch.cuda.empty_cache()


# Lightricks' multi-scale recipe: distilled pass at ~2/3 size -> 2x latent upscaler ->
# short refine pass at full size. 448x800 -> 896x1600 (9:16).
UPSCALER = "Lightricks/ltxv-spatial-upscaler-0.9.7"
LOW_W, LOW_H = 448, 800


def generate_upscaled(pipe, upsampler, prompt: str, frames: int, seed: int):
    """Generate a clip and upscale it."""
    import torch
    common = dict(prompt=prompt, num_frames=frames, frame_rate=bench.FPS, decode_timestep=0.05,
                  decode_noise_scale=0.025, image_cond_noise_scale=0.0, guidance_scale=1.0,
                  guidance_rescale=0.7)
    latents = pipe(width=LOW_W, height=LOW_H, timesteps=bench.MODELS["ltx098"]["timesteps"],
                   generator=torch.Generator("cuda").manual_seed(seed), output_type="latent", **common).frames
    up = upsampler(latents=latents, adain_factor=1.0, output_type="latent").frames
    return pipe(width=LOW_W * 2, height=LOW_H * 2, latents=up, denoise_strength=0.999,
                timesteps=[1000, 909, 725, 421, 0], generator=torch.Generator("cuda").manual_seed(seed),
                output_type="pil", **common).frames[0]


def _t(s: float) -> str:
    """Seconds in the subtitle file's time format."""
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{sec:05.2f}"


def captions(story: dict, scenes: list[dict], path: Path) -> Path:
    """3-word chunks timed by Kokoro's word timestamps, big centred text."""
    lines = ["[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920", "",
             "[V4+ Styles]",
             "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
             "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
             "Alignment, MarginL, MarginR, MarginV, Encoding",
             f"Style: Cap,{story['font']},{story['font_size']},&H00FFFFFF,&H000000FF,&H00000000,&H80000000,"
             "-1,0,0,0,100,100,0,0,1,6,3,2,80,80,620,1", "",
             "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text"]
    offset = 0.0
    for sc in scenes:
        words = sc["words"]
        for k in range(0, len(words), 3):
            chunk = words[k:k + 3]
            start = offset + chunk[0]["start"]
            nxt = words[k + 3]["start"] if k + 3 < len(words) else min(sc["duration"] + 0.3,
                                                                         sc["duration"] + sc["tail"])
            text = " ".join(w["word"] for w in chunk).upper()
            lines.append(f"Dialogue: 0,{_t(start)},{_t(offset + nxt)},Cap,,0,0,0,,{text}")
        offset += sc["duration"] + sc["tail"]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def assemble(story: dict, scenes: list[dict], out: Path, name: str) -> Path:
    """Join clips, voice and captions into the final reel."""
    ass = captions(story, scenes, out / f"{name}.ass")
    n = len(scenes)
    total = sum(sc["duration"] + sc["tail"] for sc in scenes)
    args, filters = [], []
    for i in range(n):
        args += ["-i", str(out / f"clip_{i}.mp4")]
    for sc in scenes:
        args += ["-i", sc["wav"]]
    grade = f",{story['grade']}" if story["grade"] else ""
    for i, sc in enumerate(scenes):
        d = sc["duration"] + sc["tail"]
        fade = scene_dict(story["scenes"][i]).get("fade_out")
        fade = f",fade=t=out:st={d - fade:.3f}:d={fade:.3f}" if fade else ""
        filters.append(f"[{i}:v]tpad=stop_mode=clone:stop_duration=5,trim=0:{d:.3f},setpts=PTS-STARTPTS,"
                       f"scale=1080:1920:flags=lanczos,setsar=1,fps=30{grade}{fade}[v{i}]")
        filters.append(f"[{n + i}:a]apad,atrim=0:{d:.3f},asetpts=PTS-STARTPTS[a{i}]")
    filters.append("".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][voice0]")
    filters.append(f"[v]ass={ass.name}[vout]")
    if story.get("voice_fx"):
        filters.append(f"[voice0]{story['voice_fx']}[voice1]")
    else:
        filters.append("[voice0]anull[voice1]")
    # sound effects: placed at scene start + offset ("end" = when the line finishes)
    fx_labels, start = [], 0.0
    next_input = 2 * n + (2 if story["ambience"] else 0)
    fx_args = []
    for i, sc in enumerate(scenes):
        for fx_name, at, vol in scene_dict(story["scenes"][i]).get("sfx", []):
            if isinstance(at, str):
                at = sc["duration"] + 0.1 + (float(at[3:]) if len(at) > 3 else 0.0)
            if fx_name in SYNTH_SFX:
                fx_args += ["-f", "lavfi", "-i", SYNTH_SFX[fx_name]]
            else:
                fx_args += ["-i", str(out / f"sfx_{fx_name}.wav")]
            ms = int((start + at) * 1000)
            filters.append(f"[{next_input}:a]aresample=24000,afade=t=in:d=0.15,volume={vol},"
                           f"adelay={ms}|{ms}[fx{len(fx_labels)}]")
            fx_labels.append(f"[fx{len(fx_labels)}]")
            next_input += 1
        start += sc["duration"] + sc["tail"]
    if fx_labels:
        filters.append(f"[voice1]{''.join(fx_labels)}amix=inputs={len(fx_labels) + 1}:normalize=0:"
                       f"duration=first[voice]")
    else:
        filters.append("[voice1]anull[voice]")
    if story["ambience"]:
        # low drone + filtered brown noise under the voice, faded in and out
        args += ["-f", "lavfi", "-t", f"{total:.3f}", "-i", "anoisesrc=color=brown:amplitude=0.6:sample_rate=24000",
                 "-f", "lavfi", "-t", f"{total:.3f}", "-i", "sine=frequency=55:sample_rate=24000"]
        filters.append(f"[{2 * n}:a]lowpass=f=300,volume=0.10[noise]")
        filters.append(f"[{2 * n + 1}:a]volume=0.05,tremolo=f=0.2:d=0.6[drone]")
        filters.append(f"[noise][drone]amix=inputs=2:normalize=0,afade=t=in:d=2,"
                       f"afade=t=out:st={total - 2:.3f}:d=2[amb]")
        filters.append("[voice][amb]amix=inputs=2:normalize=0:duration=first[a]")
    else:
        filters.append("[voice]anull[a]")
    path = out / f"{name}.mp4"
    cmd = ["ffmpeg", "-y", "-loglevel", "error", *args, *fx_args, "-filter_complex", ";".join(filters),
           "-map", "[vout]", "-map", "[a]", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(path)]
    subprocess.run(cmd, check=True, cwd=out)
    return path


def main() -> None:
    """Command line entry point."""
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("story", choices=list(STORIES))
    p.add_argument("--assemble-only", action="store_true", help="reuse voice_*.wav / clip_*.mp4")
    args = p.parse_args()
    story, name = STORIES[args.story], f"reel_{args.story}"
    out = HERE / "outputs" / "reel" / args.story
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    meta = out / f"{name}.json"
    if args.assemble_only:
        scenes = json.loads(meta.read_text(encoding="utf-8"))
    else:
        scenes = voiceovers(story, out)
        clips(story, scenes, out)
        meta.write_text(json.dumps(scenes, indent=2), encoding="utf-8")
    path = assemble(story, scenes, out, name)
    total = sum(s["duration"] + s["tail"] for s in scenes)
    print(f"[done] {path}  ({total:.1f}s reel, built in {time.time() - t0:.0f}s)", flush=True)


if __name__ == "__main__":
    main()
