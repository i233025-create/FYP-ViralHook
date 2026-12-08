"""
Sound effects for the reel demo — AudioLDM2 (local, text-to-audio)
==================================================================
AudioLDM2 in diffusers needs transformers < 4.50, so it runs in its own venv:
  ~/.venvs/viralhook-sfx/bin/python experiments/video_e5/make_sfx.py <story>
Reads the story's SFX prompts from make_reel.SFX and writes outputs/reel/<story>/sfx_<name>.wav.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

HERE = Path(__file__).parent


def sfx_table() -> dict:
    """Read SFX from make_reel.py without importing it (its imports need the video venv)."""
    tree = ast.parse((HERE / "make_reel.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.AnnAssign | ast.Assign):
            target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
            if getattr(target, "id", None) == "SFX":
                return ast.literal_eval(node.value)
    raise SystemExit("SFX not found in make_reel.py")


def main() -> None:
    """Command line: generate a story's sound effects."""
    import soundfile as sf
    import torch
    from diffusers import AudioLDM2Pipeline

    story = sys.argv[1]
    table = sfx_table()[story]
    out = HERE / "outputs" / "reel" / story
    out.mkdir(parents=True, exist_ok=True)
    pipe = AudioLDM2Pipeline.from_pretrained("cvssp/audioldm2", torch_dtype=torch.float16).to("cuda")
    for i, (name, (prompt, seconds)) in enumerate(table.items()):
        audio = pipe(prompt, negative_prompt="music, speech, low quality, distorted", num_inference_steps=150,
                     audio_length_in_s=seconds, num_waveforms_per_prompt=1,
                     generator=torch.Generator("cuda").manual_seed(i)).audios[0]
        sf.write(out / f"sfx_{name}.wav", audio, 16000)
        print(f"[sfx] {name}: {seconds}s", flush=True)


if __name__ == "__main__":
    main()
