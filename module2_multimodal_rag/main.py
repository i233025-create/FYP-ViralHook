"""
main.py — Module 2: Multimodal RAG Pipeline
============================================
CLI entry point. Mirrors module1/main.py structure.

Usage:
  cd "fyp poc/module2_multimodal_rag"
  python main.py

Or from workspace root:
  module1_style_extraction\\venv\\Scripts\\python.exe module2_multimodal_rag/main.py

What it does:
  1. Scans input_videos/ folder (shared with module1)
  2. For each video runs the full multimodal pipeline:
       Whisper → text profile → text embedding
       FFmpeg frames → CLIP → visual embedding
       PySceneDetect → shot features
       librosa → audio features
  3. Stores all named vectors + payload in Qdrant (in-memory)
  4. Synthesises multimodal master creator profile
  5. Saves enhanced creator_profile_multimodal.json

Output:
  module2_multimodal_rag/creator_profile_multimodal.json
"""

import sys
import os
import json
from pathlib import Path

# ── Workspace root ─────────────────────────────────────────────────────────────
_MODULE2_DIR    = Path(__file__).parent.resolve()
_WORKSPACE_ROOT = _MODULE2_DIR.parent.resolve()
sys.path.insert(0, str(_WORKSPACE_ROOT))

from dotenv import load_dotenv
load_dotenv(_WORKSPACE_ROOT / "module1_style_extraction" / ".env")
load_dotenv(_WORKSPACE_ROOT / ".env")

from rich.console import Console
from rich.panel import Panel
from rich.progress import Progress, SpinnerColumn, TextColumn

console = Console()

# ── Config ─────────────────────────────────────────────────────────────────────
# One user's folder when the server sets VIRALHOOK_WORKSPACE (pipeline/creator_paths.py)
from pipeline.creator_paths import CreatorPaths  # noqa: E402

_PATHS               = CreatorPaths.from_env()
INPUT_VIDEOS_DIR     = _PATHS.input_videos
OUTPUT_PROFILE_PATH  = _PATHS.multimodal_profile
ALLOWED_EXTENSIONS   = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}
# Only used for a video Module 1 has no transcript for (normally none: Module 2
# reuses Module 1's large-v3 transcripts and profiles from its ChromaDB).
WHISPER_MODEL        = os.getenv("MODULE2_WHISPER_MODEL", "base")



def _module1_videos() -> dict:
    """Module 1's stored videos by file name: their transcript and profile are reused."""
    try:
        from module1_style_extraction.vector_store import initialize_vector_store, stored_videos
        store = initialize_vector_store(str(CreatorPaths.from_env().chroma_db), "video_profiles")
        return {Path(v["video_url"]).name: v for v in stored_videos(store) if v.get("video_url")}
    except Exception as e:   # no Module 1 data: every video is transcribed here instead
        console.print(f"[yellow]⚠ Module 1 data not available ({e}); transcribing here.[/yellow]")
        return {}


def _saved_points() -> dict:
    """Points of the last run's snapshot by video file name."""
    try:
        points = json.loads(_PATHS.qdrant_snapshot.read_text(encoding="utf-8"))["points"]
        return {Path(p["payload"]["video_path"]).name: p for p in points}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def main(add: bool = False):
    """
    Command line: analyse every input video and write the multimodal profile.
    add (--add): videos analysed in the last run keep their measurements.
    """
    console.print(Panel.fit(
        "[bold cyan]Module 2: Multimodal RAG Pipeline[/bold cyan]\n"
        "  → Transcription:   reused from Module 1 (ChromaDB)\n"
        "  → Text Profile:    reused from Module 1 (LLM only as a fallback)\n"
        "  → Visual:          CLIP ViT-B/32 (open-clip-torch)\n"
        "  → Shot Detection:  PySceneDetect\n"
        "  → Audio:           librosa\n"
        "  → Vector Store:    Qdrant (in-memory, named vectors)",
        title="🎬 ViralHook — Multimodal Creator Analysis",
        border_style="cyan",
    ))

    # ── Pre-flight checks ──────────────────────────────────────────────────────
    # Text profiling uses the shared LLM client (local Ollama by default)
    groq_api_key = os.getenv("GROQ_API_KEY", "")
    if os.getenv("LLM_PROVIDER", "ollama").lower() == "groq" and not groq_api_key:
        console.print("[red]✗ LLM_PROVIDER=groq but GROQ_API_KEY not found in .env[/red]")
        sys.exit(1)
    console.print(f"[green]✓ LLM provider: {os.getenv('LLM_PROVIDER', 'ollama')}[/green]")

    if not INPUT_VIDEOS_DIR.exists():
        console.print(f"[red]✗ Input video directory not found: {INPUT_VIDEOS_DIR}[/red]")
        console.print("  Create it and add your videos there.")
        sys.exit(1)

    video_files = [
        f for f in sorted(INPUT_VIDEOS_DIR.iterdir())
        if f.suffix.lower() in ALLOWED_EXTENSIONS
    ]

    if not video_files:
        console.print(f"[red]✗ No videos found in {INPUT_VIDEOS_DIR}[/red]")
        sys.exit(1)

    console.print(f"[green]✓ Found {len(video_files)} video(s) to process[/green]")
    for vf in video_files:
        size_mb = vf.stat().st_size / (1024 * 1024)
        console.print(f"  · {vf.name} ({size_mb:.1f} MB)")

    # ── Initialise Qdrant ──────────────────────────────────────────────────────
    console.print("\n[cyan]Initialising Qdrant (in-memory)...[/cyan]")
    from module2_multimodal_rag.qdrant_store import create_client, init_collection
    qdrant_client = create_client()
    init_collection(qdrant_client)
    console.print("[green]✓ Qdrant ready[/green]")

    # ── Process each video ─────────────────────────────────────────────────────
    console.print(f"\n[cyan]Processing {len(video_files)} video(s)...[/cyan]")

    from module2_multimodal_rag.multimodal_profiler import (
        process_video,
        reuse_video,
        build_multimodal_creator_profile,
    )

    module1 = _module1_videos()
    console.print(f"[green]✓ Module 1 transcripts + profiles found for "
                  f"{sum(1 for v in video_files if v.name in module1)}/{len(video_files)} video(s)[/green]")

    saved = _saved_points() if add else {}
    all_results, new_files = [], []
    for video_path in video_files:
        point = saved.get(video_path.name)
        result = reuse_video(point, module1.get(video_path.name), qdrant_client) if point else None
        if result:
            all_results.append(result)
        else:
            new_files.append(video_path)
    if add:
        console.print(f"[green]✓ {len(all_results)} video(s) already analysed, {len(new_files)} to analyse[/green]")

    for idx, video_path in enumerate(new_files, start=1):
        console.rule(f"[bold]Video {idx}/{len(new_files)}: {video_path.name}[/bold]")
        result = process_video(
            video_path=str(video_path),
            video_index=idx,
            total_videos=len(new_files),
            qdrant_client=qdrant_client,
            groq_api_key=groq_api_key,
            whisper_model_size=WHISPER_MODEL,
            module1_video=module1.get(video_path.name),
            verbose=True,
        )
        all_results.append(result)

        if result["errors"]:
            console.print(f"  [yellow]⚠ {len(result['errors'])} non-fatal error(s):[/yellow]")
            for err in result["errors"]:
                console.print(f"    · {err}")

    if not any(any(r.get("visual_vector") or []) for r in all_results):
        console.print("[red]✗ Visual (CLIP) branch failed for every video — refusing to save "
                      "zero vectors. See the errors above.[/red]")
        sys.exit(1)

    # ── Build master multimodal profile ───────────────────────────────────────
    console.rule("[bold cyan]Synthesising Multimodal Creator Profile[/bold cyan]")
    console.print("Running RAG over stored profiles + aggregating multimodal stats...")

    multimodal_profile = build_multimodal_creator_profile(
        all_video_results=all_results,
        qdrant_client=qdrant_client,
        groq_api_key=groq_api_key,
    )

    # ── Save to disk ───────────────────────────────────────────────────────────
    with open(OUTPUT_PROFILE_PATH, "w", encoding="utf-8") as f:
        json.dump(multimodal_profile, f, indent=2, ensure_ascii=False)

    # ── Save Qdrant snapshot for scripting agent to reload ─────────────────────
    # Scripting agent reads this file to load multimodal retrieval context
    from module2_multimodal_rag.qdrant_store import get_all_profiles
    snapshot_path = _PATHS.qdrant_snapshot
    snapshot_points = []
    for r in all_results:
        if r.get("text_vector") and r.get("visual_vector"):
            snapshot_points.append({
                "text_vector":   r["text_vector"],
                "visual_vector": r["visual_vector"],
                "payload":       r.get("payload", {}),
            })
    with open(snapshot_path, "w", encoding="utf-8") as f:
        json.dump({"points": snapshot_points}, f, ensure_ascii=False)
    console.print(f"[green]✓ Qdrant snapshot saved ({len(snapshot_points)} vectors) → qdrant_snapshot.json[/green]")

    console.print(f"\n[green]✓ Multimodal creator profile saved to:[/green]")
    console.print(f"  {OUTPUT_PROFILE_PATH}")

    # ── Summary ────────────────────────────────────────────────────────────────
    console.print(Panel.fit(
        f"[bold green]Pipeline Complete[/bold green]\n\n"
        f"  Videos processed:   {len(all_results)}\n"
        f"  Stored in Qdrant:   {sum(1 for r in all_results if 'point_id' in r)}\n"
        f"  Visual pacing:      {multimodal_profile.get('visual_analysis', {}).get('visual_pacing', 'N/A')}\n"
        f"  Speech rate:        {multimodal_profile.get('audio_analysis', {}).get('speech_rate_label', 'N/A')}\n"
        f"  Dominant hook:      {multimodal_profile.get('signature_hooks', ['N/A'])[0] if multimodal_profile.get('signature_hooks') else 'N/A'}\n"
        f"  Output:             creator_profile_multimodal.json",
        title="✅ Module 2 Done",
        border_style="green",
    ))

    # ── Print per-video breakdown ──────────────────────────────────────────────
    per_video = multimodal_profile.get("per_video_profiles", [])
    if per_video:
        console.print("\n[bold]Per-Video Analysis:[/bold]")
        for vp in per_video:
            console.print(
                f"  · {vp['video_id']:<22} "
                f"Hook: {str(vp.get('hook_type','?')):<20} "
                f"Pacing: {str(vp.get('visual_pacing','?')):<20} "
                f"Speech: {vp.get('speech_rate_wpm', 0):.0f}wpm | "
                f"TH: {vp.get('talking_head_pct', 0)*100:.0f}%"
            )


if __name__ == "__main__":
    main(add="--add" in sys.argv[1:])
