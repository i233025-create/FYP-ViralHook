"""
prompt_writer.py — The local LLM writes every shot's search query and video prompt
====================================================================================
Step 3 of the Video Agent ("Planning shots"). One LLM call reads the whole
script (topic, niche, every scene's voiceover and visual idea, the creator's
look) and returns, for each shot:

  query  — 2-6 words for stock search (Pexels), e.g. "cricket ball on pitch"
  prompt — one descriptive paragraph for LTX-Video: subject and what it looks
           like, action, setting, camera move, lighting

Why not the template (shot_planner.plan_queries + clip_gen.video_prompt):
the template plans each scene alone and glues a 2-5 word query to fixed style
words. LTX follows long, concrete descriptions best, and nothing in the
template knew the topic, so "Red ball in focus" became any red ball on the
creator's desk (cricket render, 2026-12-03). Reading the whole script, the LLM
can describe the topic's objects physically, choose a setting that fits the
topic, keep shots consistent and turn non-visual lines ("tag a friend") into
on-topic shots.

Code, not the LLM, keeps the guarantees: every query and prompt names the
topic (topic_terms), banned subjects (phones, screens, text) are rejected
unless the scene is about them, an animated creator's medium leads the prompt,
and the creator's lighting / colour words are appended. A scene the LLM gets
wrong falls back to the template for that scene only; with Ollama down the
whole video uses the template (write_shot_prompts raises).

The 3B default LLM wrote short, repeated prompts in testing, so this step
uses a larger local model (VIDEO_PROMPT_MODEL, default qwen2.5:14b, ~9 GB; it
is unloaded before LTX loads) and falls back to the default model if that one
is not pulled.

Config (.env, optional):
  VIDEO_PROMPT_WRITER = llm | off      (default llm)
  VIDEO_PROMPT_MODEL  = an Ollama model (default qwen2.5:14b)
"""

from __future__ import annotations

import os
import re

from .shot_planner import SHOT_VARIATIONS, anchor_query, keywords, topic_terms

DEFAULT_PROMPT_MODEL = "qwen2.5:14b"

MAX_QUERY_WORDS = 6
MIN_PROMPT_WORDS = 12
MAX_PROMPT_WORDS = 90
# LTX draws these badly or they pull the shot off topic (phones in every frame,
# garbled letters). Allowed only when the scene itself mentions them.
BANNED = ("phone", "smartphone", "screen", "text", "caption", "subtitle", "logo", "watermark",
          "letters", "words", "comment", "comments")

SYSTEM = ("You are a film director planning B-roll for a short vertical video. "
          "You write precise shot descriptions for a text-to-video model.")


def prompt_writer_enabled() -> bool:
    """False when the LLM prompt writer is turned off."""
    return os.getenv("VIDEO_PROMPT_WRITER", "llm").strip().lower() not in ("off", "none", "0", "false")


def _instructions(topic: str, niche: str, look: list[str], stylised: str | None, people: bool,
                  scenes: list[dict], counts: list[int], setting: str | None = None) -> str:
    """The prompt that asks the LLM for every shot's query and video prompt."""
    look_txt = ", ".join(look) or "none measured"
    if stylised:
        # CLIP's setting pick is a guess from 5 options (it called an animated
        # cricket channel "office or desk workspace"), so it is only a hint
        hint = (f" Their usual setting looks like '{setting}'; use it only if it fits the topic."
                if setting else "")
        medium = (f"The creator's videos are {stylised}. Every shot must be in that style, in the "
                  "setting the TOPIC needs (e.g. an animated cricket stadium for cricket)." + hint)
    else:
        medium = ("The creator's videos are real footage. Use their lighting and colour, but choose "
                  "the setting the TOPIC needs (e.g. a cricket pitch for cricket, a kitchen for "
                  "cooking), not the creator's usual room.")
    who = ("People may appear, but at a distance, from behind or in silhouette; never close-up faces "
           "or hands." if people else "No people, faces, hands or bodies: show objects and places only.")
    lines = []
    for i, (sc, n) in enumerate(zip(scenes, counts), 1):
        lines.append(f"Scene {i} ({n} shot{'s' if n > 1 else ''}) — visual idea: {sc['clip_idea'] or '-'}"
                     f" | voiceover: {sc['voiceover']}")
    return (
        f"Video topic: {topic or 'general'}\nNiche: {niche or 'general'}\n"
        f"Creator look: {look_txt}\n{medium}\n\n"
        "Script (the voiceover may be in Roman Urdu; understand it, write in English):\n"
        + "\n".join(lines) + "\n\n"
        "For every shot write:\n"
        f"- query: 2-{MAX_QUERY_WORDS} words to search stock footage; concrete, names the topic's subject "
        "and what is special about THIS shot (e.g. 'red cricket ball seam', 'bowler night stadium'); "
        "no two shots in the video share a query.\n"
        "- prompt: ONE paragraph of 30-70 words for a text-to-video model, in this order: the main "
        "subject and exactly what it looks like (shape, material, colour, details), what moves, the "
        "setting, the camera movement, the lighting.\n"
        "Rules:\n"
        "- Every shot must clearly show the video topic; name it (e.g. 'cricket ball', not 'ball').\n"
        "- Lines that are not visual (a hook, 'comment below', 'tag a friend') still get an on-topic shot.\n"
        "- No phones, screens, written text, captions, logos or UI.\n"
        "- Family-friendly: every person or character is fully and modestly dressed (shirt with sleeves, "
        "long trousers); never shirtless, in swimwear or underwear, never suggestive; no gore. Never "
        "show a prophet or holy figure: use light, a mosque or calligraphy instead.\n"
        f"- {who}\n"
        "- Shots in a scene differ (subject, angle or action); scenes stay in one consistent world.\n"
        "- Describe only what a camera sees; no sound, no story, no feelings.\n"
        "- Make the topic's object or place the subject. Avoid hands holding things.\n"
        "Example of a good prompt (for a cooking video): \"A cast-iron pan of sizzling garlic butter "
        "on a gas stove, golden bubbles rising around chopped parsley, steam curling upward, wooden "
        "kitchen counter with copper pots behind, slow push in at pan level, warm evening window "
        "light.\"\n"
        f"Return JSON with exactly {len(scenes)} scenes, each with exactly its number of shots:\n"
        '{"scenes": [{"scene": 1, "shots": [{"query": "...", "prompt": "..."}]}]}'
    )


def _clean(text) -> str:
    """Tidy spaces and quotes."""
    return re.sub(r"\s+", " ", str(text or "")).strip().strip('"')


def _banned_in(text: str, allowed: str) -> list[str]:
    """Banned words in a text that the allowed text does not contain."""
    words = set(re.findall(r"[a-z]+", text.lower()))
    ok = set(re.findall(r"[a-z]+", allowed.lower()))
    return [b for b in BANNED if b in words and b not in ok]


def _finish_prompt(prompt: str, terms: list[str], look: list[str], stylised_phrase: str | None) -> str:
    """Code-side guarantees on one LLM prompt: topic named, medium first, look appended."""
    have = {w.rstrip("s") for w in re.findall(r"[a-z]+", prompt.lower())}
    missing = [t for t in terms if t.rstrip("s") not in have]
    if missing:
        prompt = f"{' '.join(missing)} scene: {prompt}"
    if stylised_phrase and not prompt.lower().startswith(stylised_phrase.split(",")[0].lower()):
        prompt = f"{stylised_phrase}, {prompt}"
    extra = [t for t in look if t.lower() not in prompt.lower()]
    return ", ".join([prompt.rstrip(". ")] + extra)


def _distinct(query: str, prompt: str, seen: set[str], skip: str = "") -> str:
    """
    A query no earlier shot used: the LLM often gives every shot the same
    query ("cricket ball") even when the prompts differ, so stock search
    returned the same few clips. Adds the prompt's first words the query lacks
    ("red", "leather") until it is new.
    """
    have = set(query.lower().split())
    extra = [w for w in keywords(prompt, 12) if w not in have and w not in skip.lower()]
    while query.lower() in seen and extra:
        query = f"{query} {extra.pop(0)}"
    seen.add(query.lower())
    return query


def _check_scene(raw, n: int, scene: dict, terms: list[str], look: list[str],
                 stylised_phrase: str | None, seen: set[str] | None = None) -> list[dict] | None:
    """The scene's n shots as {query, prompt}, or None if the LLM output is unusable."""
    shots = raw.get("shots") if isinstance(raw, dict) else None
    if not isinstance(shots, list):
        return None
    scene_text = scene["clip_idea"]    # what the scene is meant to SHOW, not what it says
    out = []
    for shot in shots:
        if not isinstance(shot, dict):
            continue
        query, prompt = _clean(shot.get("query")), _clean(shot.get("prompt"))
        if not keywords(query) or len(prompt.split()) < MIN_PROMPT_WORDS:
            continue
        if _banned_in(f"{query} {prompt}", scene_text):
            continue
        query = anchor_query(" ".join(query.split()[:MAX_QUERY_WORDS]), terms)
        prompt = " ".join(prompt.split()[:MAX_PROMPT_WORDS])
        if seen is not None:
            query = _distinct(query, prompt, seen, skip=stylised_phrase or "")
        out.append({"query": query, "prompt": _finish_prompt(prompt, terms, look, stylised_phrase)})
    if not out:
        return None
    # Too few shots: reuse the good ones with another framing (a different
    # prompt, so a new clip, not a cached copy)
    for k in range(len(out), n):
        base = out[k % len(out)]
        variation = SHOT_VARIATIONS[1 + (k - 1) % (len(SHOT_VARIATIONS) - 1)]
        out.append({"query": f"{base['query']} {variation}", "prompt": f"{variation} shot, {base['prompt']}"})
    return out[:n]


def write_shot_prompts(scenes: list[dict], counts: list[int], topic: str = "", niche: str = "",
                       look: list[str] | None = None, people: bool = True) -> list[list[dict] | None]:
    """
    One entry per scene: its `counts[i]` shots as [{query, prompt}], or None
    where the LLM's answer for that scene failed the checks (the caller uses
    the template there). Raises if the LLM is unreachable or returns no scenes.
    """
    from pipeline.local_llm import chat_json

    from .clip_gen import STYLISED_MEDIUM
    from .creator_visual import LOOK_VOCAB

    look = list(look or [])
    medium = next((t for t in look if t in STYLISED_MEDIUM), None)
    stylised_phrase = STYLISED_MEDIUM[medium] if medium else None
    # Look words code appends: lighting / colour / accents. The medium is handled
    # above; the setting is the LLM's call for real footage (topic decides).
    # The setting is never appended: the topic decides it (the LLM gets the
    # measured one as a hint for animated creators)
    keep = [t for t in look if t not in LOOK_VOCAB["medium"] and t not in LOOK_VOCAB["setting"]]
    setting = next((t for t in look if t in LOOK_VOCAB["setting"]), None)
    terms = topic_terms(topic)

    total = sum(counts)
    prompt = _instructions(topic, niche, keep, medium, people, scenes, counts, setting=setting)
    kwargs = dict(system=SYSTEM, temperature=0.4, max_tokens=min(6000, 400 + 160 * total), num_ctx=8192)
    model = os.getenv("VIDEO_PROMPT_MODEL", DEFAULT_PROMPT_MODEL).strip()
    try:
        result = chat_json(prompt, model=model or None, **kwargs)
    except Exception as e:      # model not pulled / bad JSON → the default model once
        print(f"[PromptWriter] {model} failed ({e}); trying the default LLM")
        result = chat_json(prompt, **kwargs)
    raw_scenes = result.get("scenes")
    if not isinstance(raw_scenes, list) or not raw_scenes:
        raise ValueError("prompt writer returned no scenes")
    # The LLM sometimes numbers scenes; match by number when it does, else by order
    by_number = {s.get("scene"): s for s in raw_scenes if isinstance(s, dict)}
    out, seen = [], set()
    for i, (scene, n) in enumerate(zip(scenes, counts)):
        raw = by_number.get(i + 1) or (raw_scenes[i] if i < len(raw_scenes) else None)
        out.append(_check_scene(raw, n, scene, terms, keep, stylised_phrase, seen))
    return out


__all__ = ["write_shot_prompts", "prompt_writer_enabled", "BANNED"]
