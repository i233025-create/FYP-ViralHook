"""
creator_profiler.py — Master Creator Profile Synthesis
======================================================
The final step of Module 1: one "creator fingerprint" from all the per-video
profiles stored in ChromaDB.

  all stored video profiles → counts in code (profile_stats.py) → LLM → JSON

Why ALL videos, not top-k retrieval?
  The first version retrieved the top-3 profiles for a generic query
  (RAG_TOP_K = 3). With 10 videos the LLM never saw 7 of them, and one
  eyeshadow-palette video out of 10 became the creator's whole niche.
  Summarising a creator needs every video; 10-50 short profiles fit in the
  context window. (Retrieval is still used where it helps: the Scripting
  Agent fetches the few past videos closest to a new topic.)

Why count in code?
  Format, tone, hook type, pacing and topics can be counted. The LLM is bad
  at counting and over-weights whatever is most vivid, so the counts are
  computed in profile_stats.py, given to the LLM as facts, and written into
  the final profile. The LLM only writes the descriptive fields.
"""

import json
import time
from typing import Any, Callable

from langchain_core.runnables import Runnable
from rich.console import Console

try:
    from llm_chain import LocalLLMError, json_chain, provider_label
    from profile_stats import apply_stats, compute_stats, stats_text
except ImportError:  # imported as a package, e.g. by Module 2
    from module1_style_extraction.llm_chain import LocalLLMError, json_chain, provider_label
    from module1_style_extraction.profile_stats import apply_stats, compute_stats, stats_text

console = Console()

# ─── Master Creator Profile Prompt Template ───────────────────────────────────
#   1. Every video is in {context}; the measured counts are in {stats}.
#   2. Explicit rule: describe what MOST videos do; a one-video topic is not the niche.
#   3. Format (what kind of video) is kept apart from tone (how it sounds).
#   4. Countable fields (tone, hooks, topics, pacing) are filled in by code afterwards.
CREATOR_PROFILE_PROMPT = """You are an expert content strategist for short-form video creators.
Below are profiles of ALL the short videos one creator has made, followed by counts
measured across those videos. Write a single master profile of the creator.

VIDEO PROFILES:
{context}

MEASURED ACROSS ALL VIDEOS (computed by code; treat these counts as facts):
{stats}

Rules:
- Describe what MOST of the videos do. Weigh each topic by how many videos it appears in.
- A topic that appears in only one video must NOT be the niche and must not dominate the summary.
- Use the measured content format: a creator who mostly reviews or recommends products is a
  reviewer, not an educator, even if they explain things along the way.
- Use the video titles: they are written by the creator and are more reliable than the
  automatic transcripts, which can contain misheard words and names.
- Each "Shown:" line says what is ON SCREEN (people, setting, look, on-screen text), read from
  the video frames. Topics and style come from what is said AND what is shown; a creator whose
  videos are silent memes or POV skits is defined by their on-screen text and visuals.

Output ONLY a valid JSON object with this exact schema. No text before or after it, no markdown.

{{
  "creator_niche": "the specific niche, based on the most common topics and formats (e.g. 'Affordable makeup & skincare reviews')",
  "typical_structure": "the content structure used in most videos (e.g. Hook → Product demo → Verdict → CTA)",
  "target_audience": "who this content is for; infer from topics, language and references",
  "content_style_summary": "3-4 sentences on the creator's overall style, voice and what makes their content distinctive, reflecting the range of their videos",
  "visual_style_suggestions": ["3-4 visual or editing suggestions that match what the videos actually show (the Shown lines) and fit the format, tone and pacing"]
}}"""


def create_creator_profile_chain(groq_api_key: str | None = None) -> Runnable:
    """
    Build the LCEL chain for master creator profile synthesis:
      prompt | shared LLM (JSON mode)  →  dict

    Same shared LLM as the video profiler (pipeline/local_llm.py); a slightly
    higher temperature (0.4) because synthesis means spotting patterns across
    videos rather than extracting literal values. `groq_api_key` is kept for
    backward compatibility and ignored.

    Returns:
        A Runnable that accepts {"context": str, "stats": str} (all video
        profiles and the measured counts) and returns the descriptive fields.
    """
    return json_chain(CREATOR_PROFILE_PROMPT, temperature=0.4, max_tokens=2048)


def _shown(visual: dict) -> str:
    """One line on what the video shows (Module 1 visual read), "" if not read."""
    parts = [f"{k}: {visual[k]}" for k in ("people", "setting", "visual_style") if visual.get(k)]
    text = " | ".join(str(t) for t in (visual.get("on_screen_text") or [])[:4])
    if text:
        parts.append(f"on-screen text: {text[:200]}")
    return ("Shown: " + "; ".join(parts)) if parts else ""


def format_profiles(profiles: list[dict], max_chars: int = 24000) -> str:
    """
    All per-video profiles as compact text for the LLM. With very many videos
    the summaries are shortened so the whole list still fits.
    """
    if not profiles:
        return "No video profiles available."
    summary_chars = max(80, min(400, max_chars // max(1, len(profiles)) - 250))
    parts = []
    for i, p in enumerate(profiles, start=1):
        parts.append("\n".join(line for line in [
            f"--- VIDEO {i} ---",
            f"Title: {p.get('title')}" if p.get("title") else "",
            f"Topic: {p.get('topic', '')} (tags: {', '.join(p.get('topic_tags') or [])})",
            f"Format: {p.get('content_format', 'Unknown')} | Tone: {p.get('tone', '')} | "
            f"Hook: {p.get('hook_type', '')} | Pacing: {p.get('pacing', '')}",
            f"Structure: {p.get('structure', '')}",
            f"Opening line: {str(p.get('hook_text', ''))[:200]}",
            f"Summary: {str(p.get('transcript_summary', ''))[:summary_chars]}",
            _shown(p.get("visual") or {}),
        ] if line))
    return "\n\n".join(parts)


def build_creator_profile(
    chain: Runnable,
    profiles: list[dict],
    embed: Callable[[list[str]], list] | None = None,
    max_retries: int = 2,
) -> dict[str, Any]:
    """
    Build the master creator profile from ALL per-video profiles.

    Steps:
      1. Count formats, tones, hooks, pacing and topics across all videos
         (topic tags grouped by embedding similarity via `embed`).
      2. Give the LLM every profile plus the counts; it writes the niche,
         structure, audience, summary and visual suggestions.
      3. Write the counted fields into the result (apply_stats).

    Args:
        chain:       LCEL chain from create_creator_profile_chain().
        profiles:    Every per-video profile (see vector_store.stored_videos).
        embed:       texts → vectors, for grouping similar topic tags
                     (e.g. vector_store.embeddings.embed_documents). None =
                     only identical tags are grouped.
        max_retries: Max retry attempts on JSON parse failure.

    Raises:
        RuntimeError: No profiles, or the LLM fails after all retries.
    """
    profiles = [p for p in profiles if p and p.get("topic") != "Unknown (empty transcript)"]
    if not profiles:
        raise RuntimeError("No video profiles to build a creator profile from. "
                           "Ensure video profiles were stored successfully in Stage 3.")

    # ─── Step 1: Count across all videos ─────────────────────────────────────
    stats = compute_stats(profiles, embed=embed)
    counts = stats_text(stats)
    console.print(f"\n  [cyan]📊 Measured across all {len(profiles)} videos:[/cyan]")
    for line in counts.splitlines():
        console.print(f"  [dim]{line}[/dim]")

    context = format_profiles(profiles)
    console.print(f"  [dim]Context prepared: {len(context)} characters[/dim]")

    # ─── Step 2: LLM synthesis with retry logic ──────────────────────────────
    last_error: Exception | None = None
    for attempt in range(1, max_retries + 2):
        try:
            console.print(
                f"\n  [cyan]🤖 Synthesising creator profile via {provider_label()}[/cyan] "
                f"(attempt {attempt}/{max_retries + 1})..."
            )
            creator_profile: dict = chain.invoke({"context": context, "stats": counts})

            required_keys = ["creator_niche", "typical_structure", "target_audience",
                             "content_style_summary"]
            missing = [k for k in required_keys if not creator_profile.get(k)]
            if missing:
                raise ValueError(f"LLM response missing keys: {missing}")
            suggestions = creator_profile.get("visual_style_suggestions") or []
            creator_profile["visual_style_suggestions"] = (
                [suggestions] if isinstance(suggestions, str) else list(suggestions))

            # ─── Step 3: the counted fields come from code, not the LLM ──────
            creator_profile = apply_stats(creator_profile, stats)
            console.print("  [green]✓ Creator profile synthesised successfully[/green]")
            return creator_profile

        except (json.JSONDecodeError, ValueError, KeyError, LocalLLMError) as e:
            last_error = e
            console.print(f"  [yellow]⚠ Parse error (attempt {attempt}): {e}[/yellow]")
            if attempt <= max_retries:
                time.sleep(2)
                continue

        except Exception as e:
            raise RuntimeError(f"LLM call failed during profile synthesis: {e}") from e

    raise RuntimeError(
        f"Failed to build valid creator profile after {max_retries + 1} attempts. "
        f"Last error: {last_error}"
    )
