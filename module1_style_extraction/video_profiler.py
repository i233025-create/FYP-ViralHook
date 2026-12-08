
"""
video_profiler.py — Per-Video Profile Extraction via LLM
=========================================================
This module takes a raw transcript and uses an LLM to extract a structured
per-video profile: topic, hook, tone, pacing, etc.

Architecture — LCEL (LangChain Expression Language):
  We use the pipe operator pattern:  prompt | llm | output_parser
  This creates a "chain" object that is composable, readable, and testable.
  LCEL is LangChain's modern recommended approach (vs the older LLMChain).

Which LLM?
  The shared client in pipeline/local_llm.py: a local Ollama model by default
  (no API, no key), or Groq when LLM_PROVIDER=groq. See llm_chain.py.
"""

import json
import os
import time
from typing import Any

from langchain_core.runnables import Runnable
from rich.console import Console

try:
    from profile_stats import informative_title
    from visual_read import prompt_text
except ImportError:  # imported as a package (tests, Module 2)
    from module1_style_extraction.profile_stats import informative_title
    from module1_style_extraction.visual_read import prompt_text

try:
    from llm_chain import LocalLLMError, json_chain, provider_label
    from profile_stats import FORMATS, HOOK_TYPES, PACINGS, TONES, normalise_choice, options_text
except ImportError:  # imported as a package, e.g. by Module 2
    from module1_style_extraction.llm_chain import LocalLLMError, json_chain, provider_label
    from module1_style_extraction.profile_stats import (FORMATS, HOOK_TYPES, PACINGS, TONES,
                                                        normalise_choice, options_text)

console = Console()

# ─── Per-Video Profile Prompt Template ────────────────────────────────────────
# This is the instruction given to the LLM for EVERY video it processes.
#
# Key prompt engineering decisions:
#   1. Role-setting ("expert content strategist") — guides the model's persona
#      toward content analysis rather than general-purpose QA.
#   2. Explicit JSON schema with field descriptions — reduces hallucination
#      of extra fields or wrong data types.
#   3. "ONLY output valid JSON" — minimises prose wrapper text that would
#      break the JSON parser.
#   4. {transcript} and {video_url} are LCEL placeholders filled at runtime.
VIDEO_PROFILE_PROMPT = """You are an expert content strategist and short-video analytics specialist.
Your task is to analyze ONE short video by a creator and extract a structured content profile.

VIDEO TITLE / CAPTION (written by the creator; the most reliable clue to what the video is about):
{title}

TRANSCRIPT IN THE CREATOR'S OWN WORDS (Roman Urdu = Urdu in English letters; spelling may be off):
{transcript_roman}

TRANSCRIPT IN ENGLISH (automatic speech recognition; brand and place names may be misheard):
{transcript}

ON-SCREEN TEXT (read from the video frames by OCR, in order: captions, titles, overlays, screen
recordings; letters may be slightly off. When nobody speaks, THIS is what the video says):
{on_screen_text}

WHAT IS SHOWN (frames described by a vision model):
{scenes}

VIDEO FILE / URL: {video_url}

Use ALL of the above together: speech, caption, on-screen text and what is shown. A video with
no speech is still about what its on-screen text and pictures show; never guess a topic that
none of them supports.

Analyze the video carefully and output ONLY a valid JSON object with this exact schema.
Do NOT include any text before or after the JSON. Do NOT use markdown code blocks.
Write all values in English.

{{
  "topic": "the main subject of this video in 5-10 words",
  "topic_tags": ["2 or 3 subject tags of 1-3 words. FIRST the broad category (e.g. 'makeup', 'skincare', 'street food', 'fitness', 'tech'), then 1-2 more specific subjects (e.g. 'affordable makeup', 'sunscreen', 'biryani'). Subjects only: no adjectives alone like 'best' or 'affordable', no brand names"],
  "content_format": "one of: {formats}",
  "hook_text": "the exact opening 1-2 sentences used to grab attention (the first on-screen text if nobody speaks)",
  "hook_type": "one of: {hook_types}",
  "structure": "the narrative structure, e.g. Problem → Solution → Demo or Hook → Explanation → CTA",
  "tone": "one of: {tones}",
  "pacing": "one of: Slow, Moderate, Fast-paced",
  "key_phrases": ["3-5 memorable phrases, catchphrases, or distinctive word choices from the transcript or on-screen text"],
  "transcript_summary": "2-3 sentence summary of what the video covers and its main takeaway"
}}"""


def create_video_profiler_chain(groq_api_key: str | None = None) -> Runnable:
    """
    Build the LCEL chain for per-video profile extraction:
      prompt | shared LLM (JSON mode)  →  dict

    The LLM comes from pipeline/local_llm.py (LLM_PROVIDER: local Ollama by
    default, Groq optional). `groq_api_key` is kept for backward
    compatibility and ignored — Groq reads GROQ_API_KEY from the environment.

    temperature=0.3: low, because this is structured extraction — we want
    consistency, with a little randomness so retries can differ.

    Returns:
        A Runnable that accepts {"transcript": str, "video_url": str}
        and returns a dict matching the per-video profile schema.
    """
    template = (VIDEO_PROFILE_PROMPT.replace("{formats}", options_text(FORMATS))
                .replace("{tones}", options_text(TONES))
                .replace("{hook_types}", ", ".join(HOOK_TYPES)))
    # PROFILE_MODEL: a 7B model labels format / tags far more consistently than
    # the 3B default (Ollama only; unset = OLLAMA_MODEL).
    model = os.getenv("PROFILE_MODEL") if os.getenv("LLM_PROVIDER", "ollama").lower() == "ollama" else None
    return json_chain(template, temperature=0.3, max_tokens=1024, model=model or None)


def _clean_profile(profile: dict) -> dict:
    """Snap the choice fields onto their vocabularies and tidy the lists."""
    for key in ("key_phrases", "topic_tags"):
        if isinstance(profile.get(key), str):
            profile[key] = [profile[key]]
        profile[key] = [str(x).strip() for x in profile.get(key) or [] if str(x).strip()]
    profile["topic_tags"] = profile["topic_tags"][:3] or [str(profile.get("topic", ""))]
    profile["content_format"] = normalise_choice(profile.get("content_format"), FORMATS, "Other")
    profile["tone"] = normalise_choice(profile.get("tone"), TONES, "Conversational")
    profile["hook_type"] = normalise_choice(profile.get("hook_type"), HOOK_TYPES, "Bold Claim")
    profile["pacing"] = normalise_choice(profile.get("pacing"), PACINGS, "Moderate")
    return profile


def extract_video_profile(
    chain: Runnable,
    transcript: str,
    video_url: str,
    max_retries: int = 2,
    title: str = "",
    transcript_roman: str = "",
    visual: dict | None = None,
) -> dict[str, Any]:
    """
    Run the profiler chain on a transcript and return the structured profile.

    Includes retry logic because LLMs occasionally produce slightly malformed
    JSON (trailing comma, unescaped quote, etc.). On failure we retry with
    the same inputs — the LLM's stochastic nature means a retry often succeeds.

    Args:
        chain:       The LCEL chain from create_video_profiler_chain().
        transcript:  Raw transcript text from Whisper.
        video_url:   The source YouTube URL (added to profile for traceability).
        max_retries: Maximum additional retry attempts on JSON parse failure.
        title:       The creator's caption / title for the video (captions.csv
                     or the file name). Clean text, unlike the ASR transcript —
                     it often says outright what kind of video it is.
        transcript_roman: Roman Urdu transcript (the creator's own words), "" if none.
        visual:      visual_read.read_video() result: on-screen text + scene
                     descriptions. Kept in the profile as "visual".

    Returns:
        Dict matching the per-video profile schema, with an extra "video_url"
        key added for traceability in ChromaDB.

    Raises:
        RuntimeError: If JSON parsing fails after all retries are exhausted.
    """
    # Guard against empty transcripts — sending an empty transcript to the
    # LLM would produce meaningless output and waste API quota.
    # A video with no speech can still be profiled from its caption, on-screen
    # text or pictures. A file-name title ("3") alone is no information: the LLM
    # would invent a topic, so such a video gets the placeholder (left out of
    # the creator profile).
    on_screen, shown = prompt_text(visual)
    if (not any(str(t or "").strip() for t in (transcript, transcript_roman, on_screen, shown))
            and not informative_title(title)):
        console.print(
            "  [yellow]⚠ No speech and no caption — returning placeholder profile[/yellow]"
        )
        return {
            "topic": "Unknown (empty transcript)",
            "topic_tags": [],
            "content_format": "Unknown",
            "hook_text": "",
            "hook_type": "Unknown",
            "structure": "Unknown",
            "tone": "Unknown",
            "pacing": "Unknown",
            "key_phrases": [],
            "title": title,
            "transcript_summary": "No transcript was available for this video.",
            "video_url": video_url,
            "visual": visual or {},
        }

    last_error: Exception | None = None

    for attempt in range(1, max_retries + 2):  # +2: range exclusive, start at 1
        try:
            console.print(
                f"  [cyan]🤖 Sending to LLM: {provider_label()}[/cyan] "
                f"(attempt {attempt}/{max_retries + 1})..."
            )

            # chain.invoke() sends the formatted prompt to the LLM and returns
            # the parsed JSON dict (JSON mode in pipeline/local_llm.py).
            profile: dict = chain.invoke({
                "transcript": transcript.strip() or "(no speech recognised)",
                "transcript_roman": transcript_roman.strip() or "(not available)",
                "title": title.strip() or "(none)",
                "on_screen_text": on_screen or "(none found)",
                "scenes": shown or "(not available)",
                "video_url": video_url,
            })

            # ── Lightweight schema validation ────────────────────────────────
            # Check all expected keys are present. If a key is missing, the
            # downstream ChromaDB storage and RAG steps would fail silently,
            # so we catch it here and trigger a retry instead.
            required_keys = [
                "topic", "hook_text", "hook_type", "structure",
                "tone", "pacing", "key_phrases", "transcript_summary"
            ]
            missing = [k for k in required_keys if k not in profile]
            if missing:
                raise ValueError(f"LLM response missing keys: {missing}")

            # Ensure key_phrases is always a list (LLM sometimes returns string)
            if isinstance(profile.get("key_phrases"), str):
                profile["key_phrases"] = [profile["key_phrases"]]

            profile = _clean_profile(profile)

            # Add source URL and title for traceability in the vector store
            profile["video_url"] = video_url
            profile["title"] = title
            profile["visual"] = visual or {}

            console.print(
                f"  [green]✓ Profile extracted:[/green] "
                f"{profile.get('topic', 'N/A')} | {profile.get('content_format', '')} | {profile.get('tone', '')} | "
                f"{profile.get('pacing', '')}"
            )
            return profile

        except (json.JSONDecodeError, ValueError, KeyError, LocalLLMError) as e:
            # LocalLLMError: invalid JSON from a small local model is worth a retry
            last_error = e
            console.print(
                f"  [yellow]⚠ JSON parse error (attempt {attempt}): {e}[/yellow]"
            )
            if attempt <= max_retries:
                # Brief wait before retry — avoids hammering the API on
                # consecutive failures and respects rate limits.
                time.sleep(2)
                continue

        except Exception as e:
            # Network errors, auth errors, etc. — not retryable
            raise RuntimeError(f"LLM call failed: {e}") from e

    raise RuntimeError(
        f"Failed to extract valid JSON profile after {max_retries + 1} attempts. "
        f"Last error: {last_error}"
    )
