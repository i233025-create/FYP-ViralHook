"""
visual_options.py — "Swap visual" choices for one scene of a rendered video
============================================================================
After a render the creator can change any scene's visual. The choices are the
same for every creator and niche (they describe HOW to re-shoot, not WHAT), and
their labels are filled with the scene's own subject so they read as specific:

  another_take   same idea, a new version (new seed / next stock clip)
  close_up       move in on the detail of the subject
  wide           show the whole place around the subject
  slow_motion    same shot, slowed down
  stock          real footage from Pexels / Pixabay
  ai_clip        a generated moving clip (LTX or Wan)
  still          a generated picture with a slow zoom (fastest)
  my_style       push the creator's measured look (personalised only)
  custom         the creator describes the visual in their own words

On top, `suggest_visuals` asks the local LLM for three alternative visual ideas
for the scene (topic, niche, voiceover and the creator's look), shown as
one-click suggestions; they and `custom` re-plan the scene's shots from a new
visual description.

`reshoot_plan` turns a choice into, per shot, the new query / prompts and
which source to prefer — the Video Agent's edit_video does the rest.
"""

from __future__ import annotations

import os
import re

from .shot_planner import keywords

# Framing words added in front of a prompt; a re-applied framing replaces the old one
FRAMINGS = {
    "close_up": ("close up", "extreme close-up detail shot"),
    "wide": ("wide shot", "wide establishing shot showing the whole place"),
    "slow_motion": ("slow motion", "dramatic slow motion"),
}
_FRAMING_PREFIX = re.compile(r"^(?:%s) shot, |^(?:%s), " % (
    "|".join(re.escape(v[0]) for v in FRAMINGS.values()),
    "|".join(re.escape(v[1]) for v in FRAMINGS.values())), re.I)

DESCRIBED = ("custom", "suggestion")
OPTION_IDS = ("another_take", "close_up", "wide", "slow_motion", "stock", "ai_clip", "still", "my_style",
              *DESCRIBED)


def _subject(scene: dict) -> str:
    """A short name for what the scene shows, from its first shot query or visual idea."""
    shots = scene.get("shots") or []
    text = (shots[0].get("query") if shots else "") or scene.get("clip_idea") or scene.get("voiceover") or ""
    return " ".join(keywords(text, 4)) or "this scene"


def stock_available() -> bool:
    """True if a stock video API key is set."""
    return bool(os.getenv("PEXELS_API_KEY", "").strip() or os.getenv("PIXABAY_API_KEY", "").strip())


def clip_model_label() -> str:
    """Name of the AI clip model in use."""
    model = os.getenv("VIDEO_CLIP_MODEL", "ltx").strip().lower()
    return "Wan 2.2" if model.startswith("wan") else "LTX-Video"


def build_options(scene: dict, style: dict, mode: str, clips_on: bool = True) -> list[dict]:
    """
    The generic choices for one scene: [{id, label, hint, available, slow}].
    `scene` is a timeline scene dict (SceneTrack.model_dump()), `style` the
    timeline's StyleParams dict. Unavailable choices stay listed (greyed out
    in the UI with the reason) so the list is the same for every creator.
    """
    subject = _subject(scene)
    look = [t for t in style.get("visual_look") or []]
    model = clip_model_label()
    slow = model == "Wan 2.2"       # ~3 min per shot instead of seconds
    options = [
        {"id": "another_take", "label": "Another take", "hint": f"A new version of the same {subject} shot",
         "available": True, "slow": slow and clips_on},
        {"id": "close_up", "label": "Close-up", "hint": f"Move in on the detail of {subject}",
         "available": True, "slow": slow and clips_on},
        {"id": "wide", "label": "Wide shot", "hint": f"Show the whole place around {subject}",
         "available": True, "slow": slow and clips_on},
        {"id": "slow_motion", "label": "Slow motion", "hint": f"Same {subject} shot, dramatic and slowed down",
         "available": True, "slow": slow and clips_on},
        {"id": "stock", "label": "Real footage", "hint": f"Stock video of {subject} from Pexels / Pixabay",
         "available": stock_available(), "slow": False,
         **({} if stock_available() else {"reason": "No stock API key in .env"})},
        {"id": "ai_clip", "label": "AI video clip", "hint": f"A generated moving clip ({model})",
         "available": clips_on, "slow": slow,
         **({} if clips_on else {"reason": "Video generation is off on this server"})},
        {"id": "still", "label": "Still image + zoom", "hint": "A generated picture with a slow camera move (fastest)",
         "available": True, "slow": False},
    ]
    if mode == "personalised":
        look_txt = ", ".join(look[:3])
        options.append({"id": "my_style", "label": "In my style",
                        "hint": f"Push your look: {look_txt}" if look_txt else "Push your measured look",
                        "available": bool(look), "slow": slow and clips_on,
                        **({} if look else {"reason": "No visual profile yet"})})
    return options


def suggest_visuals(scene: dict, topic: str = "", niche: str = "", look: list[str] | None = None,
                    n: int = 3) -> list[str]:
    """Three alternative visual ideas for the scene from the local LLM; [] if it is down."""
    try:
        from pipeline.local_llm import chat_json

        current = scene.get("clip_idea") or ""
        prompt = (
            f"Video topic: {topic or 'general'}\nNiche: {niche or 'general'}\n"
            f"Creator look: {', '.join(look or []) or 'not measured'}\n"
            f"Scene voiceover (may be Roman Urdu): {scene.get('voiceover', '')}\n"
            f"Current visual: {current or '-'}\n\n"
            f"Suggest {n} DIFFERENT visuals for this scene that a text-to-video model can film: each one "
            "concrete (subject, action, place), 6-14 words, clearly about the topic, and different from "
            "the current visual and from each other. No text, captions, phones, screens or logos; no "
            "close-up faces.\n"
            'Return JSON: {"ideas": ["...", "...", "..."]}'
        )
        result = chat_json(prompt, system="You are a film director choosing B-roll for a short video.",
                           temperature=0.7, max_tokens=300)
        ideas = [re.sub(r"\s+", " ", str(i)).strip().strip('."') for i in result.get("ideas", [])]
        seen, out = set(), []
        for idea in ideas:
            if len(idea.split()) >= 3 and idea.lower() not in seen and idea.lower() != current.lower():
                seen.add(idea.lower())
                out.append(idea)
        return out[:n]
    except Exception as e:      # Ollama down / bad JSON: the generic options still work
        print(f"[VisualOptions] Suggestions unavailable ({e})")
        return []


def _reframe(text: str, framing: str) -> str:
    """Replace the camera framing at the start of a prompt."""
    return f"{framing}, {_FRAMING_PREFIX.sub('', text)}" if text else text


def reshoot_plan(option: str, shots: list[dict], look: list[str] | None = None) -> list[dict]:
    """
    For a choice that keeps the scene's idea, each shot's new
    {query, image_prompt, video_prompt, prefer, take}. (Described choices —
    custom / suggestion — re-plan the shots instead: see edit_video.)
    """
    if option not in OPTION_IDS or option in DESCRIBED:
        raise ValueError(f"unknown visual option: {option}")
    look = list(look or [])
    out = []
    for sh in shots:
        q, ip, vp = sh.get("query", ""), sh.get("image_prompt", ""), sh.get("video_prompt", "")
        prefer, take = None, 0
        if option in FRAMINGS:
            word, framing = FRAMINGS[option]
            base_q = re.sub(r"\s+(?:%s)$" % "|".join(re.escape(v[0]) for v in FRAMINGS.values()), "", q)
            q, ip, vp = f"{base_q} {word}", _reframe(ip, framing), _reframe(vp, framing)
            prefer = "clip" if vp else "image"
        elif option == "another_take":
            take = int(sh.get("take") or 0) + 1
        elif option == "stock":
            prefer = "stock"
        elif option == "ai_clip":
            prefer = "clip"
        elif option == "still":
            prefer = "image"
        elif option == "my_style":
            extra = ", ".join(t for t in look if t.lower() not in vp.lower())
            vp = f"{vp}, strongly in this look: {extra}" if extra else vp
            ip = f"{', '.join(look)}, {ip}" if look else ip
            prefer = "clip" if vp else "image"
        out.append({"query": q, "image_prompt": ip, "video_prompt": vp, "prefer": prefer, "take": take})
    return out


__all__ = ["build_options", "suggest_visuals", "reshoot_plan", "OPTION_IDS", "DESCRIBED"]
