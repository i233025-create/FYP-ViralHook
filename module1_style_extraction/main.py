"""
main.py — Pipeline Orchestrator for Module 1: RAG-based Style & Niche Extraction
==================================================================================
This is the entry point for the entire pipeline. It wires together all the
individual modules and executes the full workflow end-to-end.

Pipeline Stages:
  ┌─────────────────────────────────────────────────────────────────────┐
  │ STAGE 0: Initialisation                                             │
  │   Load env vars, validate API key, check ffmpeg, create dirs       │
  │                                                                     │
  │ STAGE 1: Transcription (per video)                                  │
  │   yt-dlp downloads audio → Whisper tiny (CPU) transcribes          │
  │                                                                     │
  │ STAGE 2: Profile Extraction (per video)                             │
  │   Transcript → LLM (local Ollama / Groq) → per-video profile JSON  │
  │                                                                     │
  │ STAGE 3: Vector Storage (per video)                                 │
  │   Profile text → all-MiniLM-L6-v2 embedding → ChromaDB             │
  │                                                                     │
  │ STAGE 4: Creator profile (once, after all videos)                   │
  │   ALL video profiles + counts (profile_stats) → LLM → profile      │
  │                                                                     │
  │ STAGE 5: Output                                                     │
  │   Print JSON to terminal + save to creator_profile.json            │
  └─────────────────────────────────────────────────────────────────────┘

Run with:
  python main.py
  python main.py --add         # only the videos not in ChromaDB yet; the profile covers all of them
  python main.py --reprofile   # redo stages 2-4 from the stored transcripts (no Whisper)

Prerequisites:
  - Ollama running locally (default), or LLM_PROVIDER=groq + GROQ_API_KEY in .env
  - ffmpeg installed and on system PATH
  - pip install -r requirements.txt
"""

import json
import os
import sys
import time
from pathlib import Path

import requests

# ─── Rich Terminal Output ─────────────────────────────────────────────────────
# Rich provides beautiful formatted terminal output — important for a live demo
# to a university panel. Panel, Table, Rule are layout components.
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.rule import Rule

# ─── Local Module Imports ─────────────────────────────────────────────────────
from config import (
    GROQ_API_KEY,
    WHISPER_MODEL,
    WHISPER_LANGUAGE,
    WHISPER_TASK,
    CHROMA_PERSIST_DIR,
    COLLECTION_NAME,
    TEMP_AUDIO_DIR,
    OUTPUT_FILE,
    SAMPLE_VIDEO_URLS,
    INPUT_MODE,
    LOCAL_VIDEO_DIR,
    API_CALL_DELAY,
    MAX_JSON_RETRIES,
    NATIVE_TRANSCRIPT,
    NATIVE_LANGUAGES,
    NATIVE_WHISPER_MODEL,
    ROMANIZE_MODEL,
)
import transcriber
from transcriber import process_video, process_local_video, get_local_videos
from video_profiler import create_video_profiler_chain, extract_video_profile
from vector_store import initialize_vector_store, store_video_profile, stored_videos
from creator_profiler import create_creator_profile_chain, build_creator_profile
from profile_stats import asr_noise, load_captions, video_title
from visual_read import read_video, release_vision_model, visual_read_enabled
from llm_chain import provider_label

console = Console()


def print_banner() -> None:
    """
    Print a styled pipeline banner to the terminal.
    Rich's Panel widget creates a bordered box with coloured text.
    """
    banner_text = (
        f"  [green]→[/green] Transcription:  [white]OpenAI Whisper ({WHISPER_MODEL}, local)[/white]\n"
        f"  [green]→[/green] LLM:            [white]{provider_label()}[/white]\n"
        "  [green]→[/green] Embeddings:     [white]all-MiniLM-L6-v2 (HuggingFace, local)[/white]\n"
        "  [green]→[/green] Vector Store:   [white]ChromaDB (local, persistent)[/white]\n"
        f"  [green]→[/green] Videos:         [white]{LOCAL_VIDEO_DIR if INPUT_MODE == 'local' else 'YouTube URLs'}[/white]"
    )
    console.print(Panel(
        banner_text,
        title="[bold cyan]🎬 Module 1: RAG-based Style & Niche Extraction[/bold cyan]",
        subtitle="[dim]Final Year Project — AI Content Creation Pipeline[/dim]",
        border_style="cyan",
    ))
    console.print()


def validate_configuration() -> None:
    """
    Validate all required configuration before starting the pipeline.

    Failing fast with clear error messages is far better than crashing
    partway through after spending minutes downloading and transcribing videos.

    Raises:
        SystemExit: If any required configuration is missing.
    """
    console.print(Rule("[bold]Pre-flight Configuration Check[/bold]", style="dim"))

    errors = []

    # ── LLM check (shared client: local Ollama by default, Groq optional) ────
    if os.getenv("LLM_PROVIDER", "ollama").lower() == "groq":
        if not GROQ_API_KEY or GROQ_API_KEY == "your_groq_api_key_here":
            errors.append(
                "LLM_PROVIDER=groq but GROQ_API_KEY is not set. "
                "Add it to .env, or use the local LLM (LLM_PROVIDER=ollama)."
            )
        else:
            # Only display first/last 4 characters — never log full API keys
            masked = GROQ_API_KEY[:4] + "..." + GROQ_API_KEY[-4:]
            console.print(f"  [green]✓[/green] LLM: {provider_label()} — key {masked}")
    else:
        host = os.getenv("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        try:
            requests.get(f"{host}/api/tags", timeout=3).raise_for_status()
            console.print(f"  [green]✓[/green] LLM: {provider_label()} at {host} (local, no API)")
        except requests.RequestException:
            errors.append(
                f"Ollama is not reachable at {host}. Start Ollama "
                "(https://ollama.com) or set LLM_PROVIDER=groq in .env."
            )

    # ── Video URLs check ─────────────────────────────────────────────────────
    if not SAMPLE_VIDEO_URLS:
        errors.append("SAMPLE_VIDEO_URLS is empty in config.py")
    else:
        console.print(f"  [green]✓[/green] Videos to process: {len(SAMPLE_VIDEO_URLS)}")

    # ── ffmpeg check — yt-dlp requires it for audio conversion ───────────────
    import shutil
    if shutil.which("ffmpeg") is None:
        errors.append(
            "ffmpeg not found on PATH. "
            "Windows: download from https://ffmpeg.org/download.html "
            "and add the bin/ folder to your system PATH."
        )
    else:
        console.print("  [green]✓[/green] ffmpeg found on PATH")

    console.print(f"  [green]✓[/green] Whisper model: {WHISPER_MODEL} (CPU mode)")
    console.print(f"  [green]✓[/green] Output file: {OUTPUT_FILE}")
    console.print()

    if errors:
        console.print("[bold red]✗ Configuration errors — please fix before running:[/bold red]")
        for err in errors:
            console.print(f"  [red]• {err}[/red]")
        console.print()
        sys.exit(1)

    console.print(Rule("[bold green]Configuration OK — Starting Pipeline[/bold green]", style="green"))
    console.print()


def print_video_summary(profile: dict, video_index: int) -> None:
    """
    Print a condensed, human-readable summary of a per-video profile.

    We print a summary at this stage (not the full JSON) to keep the
    terminal readable during processing. The full output comes at the end.

    Args:
        profile:     Per-video profile dict from extract_video_profile().
        video_index: 1-based index for table title labelling.
    """
    table = Table(
        title=f"📹 Video {video_index} — Profile Summary",
        show_header=False,
        border_style="blue",
        min_width=65,
        padding=(0, 1),
    )
    table.add_column("Field", style="cyan bold", width=18)
    table.add_column("Value", style="white")

    if profile.get("title"):
        table.add_row("Title", profile["title"][:80])
    table.add_row("Topic", profile.get("topic", "N/A"))
    table.add_row("Format", profile.get("content_format", "N/A"))
    table.add_row("Topic tags", ", ".join(profile.get("topic_tags", [])) or "N/A")
    table.add_row("Hook Type", profile.get("hook_type", "N/A"))
    table.add_row("Structure", profile.get("structure", "N/A"))
    table.add_row("Tone", profile.get("tone", "N/A"))
    table.add_row("Pacing", profile.get("pacing", "N/A"))

    phrases = profile.get("key_phrases", [])
    if phrases:
        table.add_row("Key Phrase", f'"{phrases[0]}"')

    console.print(table)
    console.print()


def _native_whisper_model() -> str:
    """Whisper model for the original language: large-v3 on a GPU, else medium."""
    if NATIVE_WHISPER_MODEL != "auto":
        return NATIVE_WHISPER_MODEL
    try:
        import torch
        return "large-v3" if torch.cuda.is_available() else "medium"
    except Exception:
        return "medium"


def native_transcripts(source: str, transcript_en: str, spoken_language: str,
                       is_local_file: bool) -> tuple[str, str]:
    """
    Urdu-script and Roman Urdu transcripts of one video, for the creator's style
    (see config.NATIVE_TRANSCRIPT). ("", "") when the creator spoke English, the
    feature is off, the source is a URL (the audio is already deleted), or a
    step fails — the pipeline then works on the English transcript as before.
    """
    if not (NATIVE_TRANSCRIPT and is_local_file and transcript_en
            and spoken_language in NATIVE_LANGUAGES):
        return "", ""
    from pipeline.urdu_style import RomanizeError, romanize

    model_size = _native_whisper_model()
    console.print(f"  [cyan]🗣 Urdu pass[/cyan] (spoken: {spoken_language}, Whisper {model_size})")
    try:
        transcript_ur = transcriber.transcribe_audio(source, model_size, language="ur", task="transcribe")
    except (RuntimeError, FileNotFoundError) as e:
        console.print(f"  [yellow]⚠ Urdu transcription failed — English only: {e}[/yellow]")
        return "", ""
    try:
        transcript_roman = romanize(transcript_ur, transcript_en, model=ROMANIZE_MODEL)
    except RomanizeError as e:
        console.print(f"  [yellow]⚠ Roman Urdu conversion failed — keeping Urdu script only: {e}[/yellow]")
        return transcript_ur, ""
    preview = transcript_roman[:120].replace("\n", " ")
    console.print(f"  [dim]Roman Urdu: \"{preview}{'...' if len(transcript_roman) > 120 else ''}\"[/dim]")
    return transcript_ur, transcript_roman


def main(reprofile: bool = False, add: bool = False) -> None:
    """
    Main orchestration function — runs the full pipeline end-to-end.

    This function acts as the "director": it calls specialised functions from
    each module in sequence. Keeping orchestration logic here (rather than
    inside module files) makes the pipeline easy to read, modify, and test.
    """

    # ─── STAGE 0: Initialisation ───────────────────────────────────────────────
    print_banner()
    validate_configuration()

    # Create the temp directory for audio files if it doesn't exist
    os.makedirs(TEMP_AUDIO_DIR, exist_ok=True)

    # ─── Initialise shared components ─────────────────────────────────────────
    # We initialise all long-lived objects BEFORE the video loop to avoid
    # repeated model loading. Key objects:
    #   - vector_store: ChromaDB + embedding model (loads ~90MB model once)
    #   - video_chain: stateless LCEL chain (prompt | llm | parser)
    #   - creator_chain: stateless LCEL chain for synthesis
    console.print(Rule("[bold yellow]Initialising AI Components[/bold yellow]", style="yellow"))

    console.print()
    vector_store = initialize_vector_store(CHROMA_PERSIST_DIR, COLLECTION_NAME)

    console.print("\n[bold yellow]⚙ Creating LLM chains...[/bold yellow]")
    video_chain = create_video_profiler_chain()
    console.print("  [green]✓ Video profiler chain ready (LCEL: prompt | llm | JsonOutputParser)[/green]")

    creator_chain = create_creator_profile_chain()
    console.print("  [green]✓ Creator profile chain ready[/green]")

    # The creator's own captions (captions.csv next to the videos), if any
    captions = load_captions(LOCAL_VIDEO_DIR) if INPUT_MODE == "local" else {}
    if captions:
        console.print(f"  [green]✓ captions.csv: {len(captions)} caption(s)[/green]")

    console.print()
    console.print(Rule("[bold green]Initialisation Complete[/bold green]", style="green"))
    console.print()

    if reprofile:
        # Stages 2-4 again from the transcripts already in ChromaDB (no Whisper)
        stored = stored_videos(vector_store)
        if not stored:
            console.print("\n[bold red]✗ Nothing stored in ChromaDB yet — run without --reprofile first.[/bold red]")
            sys.exit(1)
        video_sources = [v["video_url"] for v in stored]
        per_video_profiles = []
        for v in stored:
            profile = profile_and_store(video_chain, vector_store, v["index"], len(stored), v["video_url"],
                                        v["transcript"], v["language"], v["transcript_ur"],
                                        v["transcript_roman"], video_title(v["video_url"], captions),
                                        (v.get("profile") or {}).get("visual"))
            if profile:
                per_video_profiles.append(profile)
    else:
        video_sources, per_video_profiles = transcribe_and_profile(video_chain, vector_store, captions, add)
    synthesise(creator_chain, vector_store, per_video_profiles, video_sources)


def profile_and_store(video_chain, vector_store, idx: int, total: int, source: str, transcript: str,
                      language: str, transcript_ur: str, transcript_roman: str, title: str,
                      visual: dict | None = None, store_index: int | None = None) -> dict | None:
    """Stages 2 + 3 for one video: its profile (LLM) and its ChromaDB entry. None = failed.
    store_index: its number in ChromaDB, when that is not its place in this run (idx)."""
    console.print(
        f"\n[bold cyan]▶ STAGE 2 — Profile Extraction[/bold cyan] "
        f"[dim](Video {idx}/{total})[/dim]"
    )
    console.print(f"  [dim]Title: {title[:100]}[/dim]")
    try:
        profile = extract_video_profile(
            chain=video_chain,
            transcript=transcript,
            video_url=source,  # works for both file path and URL
            max_retries=MAX_JSON_RETRIES,
            title=title,
            transcript_roman=transcript_roman,
            visual=visual,
        )
    except RuntimeError as e:
        console.print(f"  [red]✗ Profile extraction failed: {e}[/red]")
        console.print("  [yellow]  Skipping storage for this video...[/yellow]")
        return None

    print_video_summary(profile, idx)

    console.print(
        f"[bold cyan]▶ STAGE 3 — Storing in ChromaDB[/bold cyan] "
        f"[dim](Video {idx}/{total})[/dim]"
    )
    try:
        store_video_profile(vector_store, profile, store_index or idx, transcript=transcript, language=language,
                            transcript_ur=transcript_ur, transcript_roman=transcript_roman)
    except Exception as e:
        console.print(f"  [red]✗ ChromaDB storage failed: {e}[/red]")
    return profile


def transcribe_and_profile(video_chain, vector_store, captions: dict, add: bool = False) -> tuple[list, list]:
    """
    Stages 1-3 for every video. Returns (video sources, per-video profiles).
    add: videos already in ChromaDB keep their stored profile; only the others are analysed.
    """

    # ─── STAGES 1 + 2 + 3: Per-Video Processing Loop ──────────────────────────
    # We process videos SEQUENTIALLY (not in parallel) for two reasons:
    #   1. Whisper is CPU-bound — parallel runs would thrash the processor.
    #   2. One LLM call at a time — a local model is CPU-bound, Groq is rate-limited.

    # ── Resolve video sources based on INPUT_MODE ─────────────────────────────
    if INPUT_MODE == "local":
        console.print(Rule("[bold cyan]Input Mode: Local Videos[/bold cyan]", style="cyan"))
        console.print(f"\n  [cyan]📂 Scanning:[/cyan] {LOCAL_VIDEO_DIR}")
        try:
            video_sources = get_local_videos(LOCAL_VIDEO_DIR)
        except ValueError as e:
            console.print(f"\n[bold red]✗ {e}[/bold red]")
            sys.exit(1)
    else:
        console.print(Rule("[bold cyan]Input Mode: YouTube URLs[/bold cyan]", style="cyan"))
        video_sources = SAMPLE_VIDEO_URLS

    console.print()
    console.print(Rule(
        f"[bold cyan]Processing {len(video_sources)} Videos[/bold cyan]",
        style="cyan"
    ))

    stored = stored_videos(vector_store) if add else []
    known = {os.path.basename(v["video_url"]): v["profile"] for v in stored if v["profile"].get("topic")}
    per_video_profiles = [known[os.path.basename(s)] for s in video_sources if os.path.basename(s) in known]
    new_sources = [s for s in video_sources if os.path.basename(s) not in known]
    reused, last_index = len(per_video_profiles), max([v["index"] for v in stored], default=0)
    if add:
        console.print(f"  [green]✓ {reused} video(s) already analysed, {len(new_sources)} new[/green]")

    for idx, source in enumerate(new_sources, start=1):

        # ── STAGE 1: Transcription ────────────────────────────────────────────
        console.print(
            f"\n[bold cyan]▶ STAGE 1 — Transcription[/bold cyan] "
            f"[dim](Video {idx}/{len(new_sources)})[/dim]"
        )

        try:
            if INPUT_MODE == "local":
                # Local file: pass directly to Whisper (no download needed)
                transcript = process_local_video(
                    video_path=source,
                    video_index=idx,
                    total=len(new_sources),
                    model_size=WHISPER_MODEL,
                    language=WHISPER_LANGUAGE,
                    task=WHISPER_TASK,
                )
            else:
                # YouTube URL: download audio first, then transcribe
                transcript = process_video(
                    url=source,
                    video_index=idx,
                    total=len(new_sources),
                    output_dir=TEMP_AUDIO_DIR,
                    model_size=WHISPER_MODEL,
                    language=WHISPER_LANGUAGE,
                    task=WHISPER_TASK,
                )
        except (ValueError, RuntimeError, FileNotFoundError) as e:
            console.print(f"  [red]✗ Transcription failed for video {idx}: {e}[/red]")
            console.print("  [yellow]  Skipping this video...[/yellow]")
            continue

        # ── STAGE 1b: Native (Urdu / Urdu–English) transcript for style ───────
        spoken_language = transcriber.last_language
        transcript_ur, transcript_roman = native_transcripts(
            source, transcript, spoken_language, INPUT_MODE == "local")
        transcriber.last_language = spoken_language   # the Urdu pass overwrote it

        # Music / on-screen-text-only reels: Whisper returns "Thanks for watching!"
        # or a stray word. That is not the creator speaking — drop it so the
        # profile comes from the caption, or the video is left out.
        if asr_noise(transcript) and asr_noise(transcript_roman):
            console.print(f"  [yellow]⚠ No speech detected (Whisper heard {transcript.strip()[:40]!r}); "
                          f"using caption + on-screen text + scenes[/yellow]")
            transcript, transcript_ur, transcript_roman = "", "", ""

        # Show a quick transcript preview for sanity-checking
        preview = transcript[:120].replace("\n", " ")
        if len(transcript) > 120:
            preview += "..."
        console.print(f"  [dim]Preview: \"{preview}\"[/dim]")

        # ── STAGE 1c: What is on screen (OCR text + scenes), speech or not ────
        visual = {}
        if INPUT_MODE == "local" and visual_read_enabled():
            console.print("  [cyan]Reading on-screen text and scenes...[/cyan]")
            visual = read_video(source)
            console.print(f"  [dim]On-screen text: {len(visual['on_screen_text'])} line(s) | "
                          f"setting: {visual.get('setting') or '-'} | people: {visual.get('people') or '-'}[/dim]")

        # ── STAGES 2 + 3: Per-video profile + ChromaDB storage ────────────────
        profile = profile_and_store(video_chain, vector_store, idx, len(new_sources), source,
                                    transcript, transcriber.last_language, transcript_ur,
                                    transcript_roman, video_title(source, captions), visual, last_index + idx)
        if profile is None:
            continue
        per_video_profiles.append(profile)

        # ── Rate limit guard ──────────────────────────────────────────────────
        if idx < len(new_sources):
            console.print(
                f"\n  [dim]⏳ Waiting {API_CALL_DELAY}s "
                f"(LLM rate limit guard)...[/dim]"
            )
            time.sleep(API_CALL_DELAY)

    # Abort if no (new) profiles were successfully extracted
    if len(per_video_profiles) == reused:
        console.print(
            "\n[bold red]✗ No video profiles were extracted. "
            "Check your video files and LLM setup.[/bold red]"
        )
        sys.exit(1)

    release_vision_model()   # free the GPU for the creator-profile LLM
    return video_sources, per_video_profiles


def synthesise(creator_chain, vector_store, per_video_profiles: list, video_sources: list) -> None:
    """Stage 4 (creator profile from ALL videos) and Stage 5 (save + summary)."""
    console.print()
    console.print(Rule(
        f"[bold green]Per-Video Processing Complete "
        f"({len(per_video_profiles)}/{len(video_sources)} videos)[/bold green]",
        style="green"
    ))
    console.print()

    # ─── STAGE 4: RAG — Master Creator Profile Synthesis ─────────────────────
    console.print(Rule(
        "[bold magenta]STAGE 4 — Master Creator Profile (all videos)[/bold magenta]",
        style="magenta"
    ))
    console.print()

    # Every video of this run goes in (no top-k retrieval: see creator_profiler.py);
    # the embedding model groups similar topic tags before they are counted.
    try:
        creator_profile = build_creator_profile(
            chain=creator_chain,
            profiles=per_video_profiles,
            embed=vector_store.embeddings.embed_documents,
            max_retries=MAX_JSON_RETRIES,
        )
    except RuntimeError as e:
        console.print(f"\n[bold red]✗ Creator profile synthesis failed: {e}[/bold red]")
        sys.exit(1)

    # ─── STAGE 5: Output ───────────────────────────────────────────────────────
    console.print()
    console.print(Rule("[bold green]STAGE 5 — Final Output[/bold green]", style="green"))
    console.print()

    # Pretty-print the full JSON to terminal
    profile_json_str = json.dumps(creator_profile, indent=2, ensure_ascii=False)
    console.print(Panel(
        f"[green]{profile_json_str}[/green]",
        title="[bold white]🎯 Master Creator Profile[/bold white]",
        border_style="green",
        expand=False,
    ))

    # Save to file
    try:
        with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
            json.dump(creator_profile, f, indent=2, ensure_ascii=False)
        abs_path = str(Path(OUTPUT_FILE).resolve())
        console.print(f"\n  [bold green]✓ Saved to:[/bold green] {abs_path}")
    except IOError as e:
        console.print(f"\n  [yellow]⚠ Could not save to file: {e}[/yellow]")

    # ─── Completion Summary ────────────────────────────────────────────────────
    console.print()
    console.print(Panel(
        f"  [bold white]Pipeline completed successfully![/bold white]\n\n"
        f"  Videos processed:    [cyan]{len(per_video_profiles)}/{len(video_sources)}[/cyan]\n"
        f"  Creator niche:       [cyan]{creator_profile.get('creator_niche', 'N/A')}[/cyan]\n"
        f"  Dominant tone:       [cyan]{creator_profile.get('dominant_tone', 'N/A')}[/cyan]\n"
        f"  Avg pacing:          [cyan]{creator_profile.get('avg_pacing', 'N/A')}[/cyan]\n"
        f"  ChromaDB:            [cyan]{CHROMA_PERSIST_DIR}/[/cyan]\n"
        f"  Output file:         [cyan]{OUTPUT_FILE}[/cyan]",
        title="[bold green]✅ Module 1 Complete[/bold green]",
        border_style="green",
    ))
    console.print()


# ─── Entry Point ──────────────────────────────────────────────────────────────
# `if __name__ == "__main__"` ensures main() only runs when this script is
# executed directly (`python main.py`), not when imported as a module.
if __name__ == "__main__":
    # --reprofile: redo the profiles from the transcripts already in ChromaDB
    # (after a prompt change) without running Whisper again.
    main(reprofile="--reprofile" in sys.argv[1:], add="--add" in sys.argv[1:])
