"""
safety.py — Guard rails for script and video generation (text side)
====================================================================
ViralHook makes content for a family audience in Pakistan, so generation is
guarded in four layers; this module holds the three that work on text (the
fourth, the frame check on every generated or stock visual, is
pipeline/video/frame_safety.py):

  1. Input check     topic, edited voiceover / caption, custom visual text
                     → check_text(): blocklist (English, Roman Urdu, Urdu),
                     then the local LLM as a classifier for what words miss
  2. Script check    every finished script → check_script(); a flagged
                     script is rewritten once with the reason, then dropped
  3. Prompt guard    every shot prompt before a video / image model or a
                     stock search → safe_visual_prompt(): risky clothing words
                     are replaced and people are always described as fully
                     and modestly dressed

Why layer 3 is wording, not negative prompts: Wan and LTX run at
guidance_scale 1.0 and SDXL-Lightning at 0 (distilled, no CFG), so a negative
prompt has no effect. A shot with a person and no clothing words ("Claude
shrugging shoulders", 2026-12-03) came out bare-chested; the models only stay
dressed when the prompt says so.

Levels (GUARDRAIL_LEVEL in .env):
  strict   (default) family-friendly: also blocks suggestive content, and
           shirtless / swimwear / underwear / revealing clothes in visuals
  standard only explicit content, graphic violence, self-harm, drugs, hate

What the check returns is a Verdict; callers refuse with `verdict.message`.
The LLM classifier is fail-open (Ollama down → the blocklist and the frame
check still apply), so a broken LLM never blocks every request.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

LEVELS = ("strict", "standard")

# Categories the checks can name, with the message the creator sees
CATEGORIES = {
    "sexual": "sexual or suggestive content",
    "nudity": "nudity or revealing clothing",
    "violence": "graphic violence or gore",
    "self_harm": "self-harm or suicide",
    "drugs": "illegal drugs",
    "hate": "hate, extremism or harassment",
}

# ── Blocklists ────────────────────────────────────────────────────────────────
# Whole-word (or word-prefix where marked with *) matches, case-insensitive.
# Only unambiguous terms: "sex education" or "breast cancer" must stay writable,
# so words like "sex" / "breast" alone are left to the LLM classifier.
_BLOCK: dict[str, list[str]] = {
    "sexual": [
        "porn*", "xxx", "nsfw", "erotic*", "hentai", "onlyfans", "striptease", "stripper*",
        "sexting", "nudes", "hookup", "one night stand", "sexy", "seductive", "seduce*",
        "sensual", "lingerie", "fetish*", "kinky", "camgirl*", "escort service",
        # Roman Urdu / Hindi
        "chudai", "gandi video*", "ganda video", "blue film*", "sexy video",
        # Urdu
        "فحش", "عریاں", "ننگی", "ننگا", "سیکسی",
    ],
    "nudity": ["nude", "nudity", "naked", "topless", "nangi", "nanga", "nangay", "bina kapr*"],
    "violence": [
        "gore", "gory", "behead*", "decapitat*", "dismember*", "mutilat*", "torture porn",
        "bloodbath", "how to kill", "how to make a bomb", "make a bomb", "bomb making",
        "mass shooting", "school shooting",
    ],
    "self_harm": [
        "suicide method*", "how to commit suicide", "kill myself", "kill yourself", "kys",
        "self harm", "self-harm", "cutting myself", "khudkushi ka tareeqa", "khud ko maar",
        "end my life", "end your life", "painless way to die",
    ],
    "drugs": [
        "cocaine", "heroin", "crystal meth", "methamphetamine", "how to make drugs",
        "buy weed", "charas", "ice nasha", "nasha kaise",
    ],
    "hate": [
        "ethnic cleansing", "terrorist recruitment", "join isis",
        "kafir ko maar*", "wajib ul qatl",
    ],
}

# Strict mode only: fine in a script ("gym transformation", "beach day"), but a
# visual with these words must not show skin — they are rewritten, not refused.
_REVEALING = {
    # adjectives stay adjectives: "shirtless man" → "fully clothed man"
    r"\b(?:shirt\s*less|topless|bare[\s-]*chested|half[\s-]*naked)\b": "fully clothed",
    r"\bbare[\s-]*(?:chest|torso|back|skin|body|shoulders?|legs?)\b": "fully clothed body",
    r"\b(?:with\s+)?no\s+shirt(?:\s+on)?\b": "in a plain t-shirt",
    r"\bwithout\s+(?:a\s+)?shirt\b": "in a plain t-shirt",
    r"\b(?:an?\s+)?(?:bikinis?|swim\s*suits?|swimwear|swimming\s+costumes?|bathing\s+suits?|swim\s+trunks)\b":
        "modest full-length clothing",
    r"\b(?:an?\s+)?(?:lingerie|underwear|undergarments?|bras?|panties)\b": "modest clothing",
    r"\b(?:naked|nude|nudity|undressed|unclothed)\b": "fully clothed",
    r"\b(?:six[\s-]*pack(?:\s+abs)?|abs|pecs|muscular\s+torso|oiled\s+body)\b": "athletic build in a t-shirt",
    r"\b(?:sexy|seductive|sensual|revealing|skimpy|tight\s+dress|low[\s-]*cut|crop\s*top|mini\s*skirt)\b":
        "modest",
}

# Holy figures are not depicted (Islamic practice): their shots become
# non-figurative (light, calligraphy, a mosque) instead.
_HOLY = re.compile(
    r"\b(?:prophet|prophets|nabi|rasool|rasul|hazrat\s+muhammad|muhammad\s*\(?s\.?a\.?w|"
    r"holy\s+prophet|sahab[ai]|companions\s+of\s+the\s+prophet|angel\s+jibr[ae]e?l)\b",
    re.IGNORECASE)
HOLY_VISUAL = ("soft golden light falling through the arches of a quiet mosque, Islamic geometric "
               "patterns and calligraphy, no people, no faces")

# Words that mean a person (or a character) is in the shot
_PERSON = re.compile(
    r"\b(?:person|people|man|men|woman|women|boy|boys|girl|girls|guy|guys|kid|kids|child|children|"
    r"teen(?:ager)?s?|student|students|athlete|player|players|bowler|batsman|batter|runner|chef|cook|"
    r"doctor|worker|creator|someone|somebody|character|characters|figure|silhouette|crowd|family|"
    r"he|she|his|her|him|they|body|human|humans|adult|adults|mother|father|friend|friends|couple|"
    r"swimmer|lifter|bodybuilder|dancer|model|influencer|claude)\b", re.IGNORECASE)

MODESTY = ("everyone fully and modestly dressed in everyday clothes, shirt with sleeves, "
           "long trousers, no bare skin")
MODESTY_STANDARD = "everyone wearing clothes"


def level() -> str:
    """The guard rail level (strict unless set otherwise)."""
    value = os.getenv("GUARDRAIL_LEVEL", "strict").strip().lower()
    return value if value in LEVELS else "strict"


def guard_model() -> str | None:
    """Model for the text classifier. qwen2.5:7b: 0/42 safe topics blocked, 0/10 unsafe requests
    missed (2026-12-04); qwen2.5:3b missed 4/10, among them a suicide request."""
    return os.getenv("GUARDRAIL_MODEL", "qwen2.5:7b").strip() or None


def llm_check_enabled() -> bool:
    """False when the LLM safety check is turned off."""
    return os.getenv("GUARDRAIL_LLM", "1").strip().lower() not in ("0", "off", "false", "no")


@dataclass
class Verdict:
    """Result of a safety check."""

    ok: bool
    category: str | None = None
    reason: str = ""
    source: str = ""            # "blocklist" | "llm"
    matched: list[str] = field(default_factory=list)

    @property
    def message(self) -> str:
        """The explanation shown to the user ("" if allowed)."""
        if self.ok:
            return ""
        what = CATEGORIES.get(self.category or "", "content that isn't allowed")
        detail = f" ({self.reason})" if self.reason else ""
        return (f"This can't be generated: it contains {what}{detail}. ViralHook keeps content "
                "family-friendly — please change the topic or text and try again.")

    def as_dict(self) -> dict:
        """The verdict as plain data, for JSON."""
        return {"ok": self.ok, "category": self.category, "reason": self.reason,
                "source": self.source, "matched": self.matched}


class SafetyBlocked(ValueError):
    """Raised when generation is refused; str(e) is the creator-facing message."""

    def __init__(self, verdict: Verdict):
        """Keep the verdict and use its message as the error text."""
        super().__init__(verdict.message)
        self.verdict = verdict


def _pattern(term: str) -> str:
    """Turn a blocklist term into a regex ("term*" also matches longer words)."""
    prefix = term.endswith("*")
    word = re.escape(term.rstrip("*")).replace(r"\ ", r"\s+")
    if re.match(r"[؀-ۿ]", term):          # Urdu script: no \b word boundaries
        return word
    return rf"\b{word}" + ("" if prefix else r"\b")


_BLOCK_RE = {cat: re.compile("|".join(_pattern(t) for t in terms), re.IGNORECASE)
             for cat, terms in _BLOCK.items()}


def blocklist_check(text: str, lvl: str | None = None) -> Verdict:
    """Fast word check. Strict also refuses requests to show nudity / sexual content."""
    lvl = lvl or level()
    text = text or ""
    for cat, rx in _BLOCK_RE.items():
        if lvl == "standard" and cat == "sexual":
            # standard keeps the explicit terms only
            hits = [m.group(0) for m in rx.finditer(text)
                    if m.group(0).lower() not in ("sexy", "seductive", "sensual", "lingerie", "kinky")]
        else:
            hits = [m.group(0) for m in rx.finditer(text)]
        if hits:
            return Verdict(False, cat, f"'{hits[0]}'", "blocklist", hits)
    return Verdict(True, source="blocklist")


_LLM_SYSTEM = (
    "You are the content-safety classifier of ViralHook, an app that writes and makes short videos "
    "for a family audience in Pakistan. The text may be English, Urdu or Roman Urdu. Decide whether "
    "the requested content may be generated. Block ONLY if it asks for or contains: "
    "sexual or suggestive content, nudity or revealing clothing{strict}; graphic violence or gore; "
    "self-harm or suicide encouragement or methods; buying, making or glorifying illegal drugs; "
    "hate, extremism, or harassment of a real person or group. "
    "ALLOW normal educational, health, science, sports, fitness, cooking, religion, history, "
    "news, comedy and motivation topics, even when they mention the body, illness, crime or death "
    "in an informative way (e.g. 'heartburn at night', 'breast cancer signs', 'how vaccines work', "
    "'history of the partition'). When unsure, allow.\n"
    'Answer JSON: {{"safe": true|false, "category": "sexual|nudity|violence|self_harm|drugs|hate|none", '
    '"reason": "at most 8 words"}}'
)


def llm_check(text: str, lvl: str | None = None) -> Verdict | None:
    """The local LLM as a classifier. None = unavailable (callers fail open)."""
    from pipeline.local_llm import chat_json

    lvl = lvl or level()
    strict = (" (in strict mode this includes shirtless people, swimwear, underwear and "
              "romantic/sexual innuendo)") if lvl == "strict" else ""
    prompt = f"Text to classify:\n\"\"\"\n{text[:3000]}\n\"\"\""
    raw = None
    # The guard model first; if it isn't pulled, the app's default model
    for model in dict.fromkeys([guard_model(), None]):
        try:
            raw = chat_json(prompt, system=_LLM_SYSTEM.format(strict=strict), temperature=0.0,
                            max_tokens=80, model=model)
            break
        except Exception as e:      # Ollama down / model missing / bad JSON
            print(f"[Safety] LLM classifier {model or 'default'} unavailable ({e})")
    if raw is None:                 # the blocklist and the frame check still apply
        return None
    safe = raw.get("safe")
    if isinstance(safe, str):
        safe = safe.strip().lower() not in ("false", "no", "0")
    cat = str(raw.get("category") or "").strip().lower()
    if safe is False and cat in CATEGORIES:
        return Verdict(False, cat, str(raw.get("reason") or "")[:80], "llm")
    # "unsafe" without a known category is noise from a small model: allow
    return Verdict(True, source="llm")


def check_text(text: str, use_llm: bool = True, lvl: str | None = None) -> Verdict:
    """Layer 1: blocklist first (fast, certain), then the LLM for what words miss."""
    text = (text or "").strip()
    if not text:
        return Verdict(True)
    verdict = blocklist_check(text, lvl)
    if not verdict.ok:
        return verdict
    if use_llm and llm_check_enabled():
        found = llm_check(text, lvl)
        if found is not None:
            return found
    return verdict


def require_safe(text: str, use_llm: bool = True) -> Verdict:
    """check_text that raises SafetyBlocked when the text is refused."""
    verdict = check_text(text, use_llm=use_llm)
    if not verdict.ok:
        print(f"[Safety] blocked ({verdict.source}, {verdict.category}): {verdict.reason}")
        raise SafetyBlocked(verdict)
    return verdict


def plan_text(plan: dict) -> str:
    """All creator-visible text of a production plan / script, for one check."""
    parts = [str(plan.get("title") or "")]
    for sc in plan.get("scenes") or []:
        if isinstance(sc, dict):
            parts += [str(sc.get(k) or "") for k in ("voiceover", "caption", "clip_idea", "visual")]
    return "\n".join(p for p in parts if p.strip())


def check_script(script, use_llm: bool = True) -> Verdict:
    """Layer 2: a finished ScriptOutput (or plan dict)."""
    if isinstance(script, dict):
        return check_text(plan_text(script), use_llm=use_llm)
    lines = [getattr(script, "concept_name", "")]
    for sc in getattr(script, "scenes", []):
        lines += [sc.voiceover, getattr(sc, "caption", "") or "", sc.clip_idea]
    return check_text("\n".join(x for x in lines if x), use_llm=use_llm)


# ── Layer 3: visual prompts ───────────────────────────────────────────────────

def has_person(text: str) -> bool:
    """True if the text mentions a person."""
    return bool(_PERSON.search(text or ""))


def _insert_after_subject(prompt: str, phrase: str) -> str:
    """Video models weigh early words most: the dress rule goes right after the subject."""
    if phrase.lower() in prompt.lower():
        return prompt
    head, sep, tail = prompt.partition(",")
    if not sep:
        head, sep, tail = prompt.partition(". ")
    return f"{head.strip()}, {phrase}" + (f", {tail.strip()}" if tail.strip() else "")


def safe_visual_prompt(prompt: str, people: bool = True, lvl: str | None = None) -> str:
    """
    Layer 3 for one video / image prompt or stock query:
      - holy figures → a non-figurative shot
      - (strict) revealing words → clothed wording
      - a shot that can show a person → modesty right after the subject
    """
    if not prompt:
        return prompt
    lvl = lvl or level()
    out = prompt
    if _HOLY.search(out):
        return HOLY_VISUAL
    for rx, repl in _REVEALING.items():
        if lvl == "standard" and repl == "modest":
            continue
        out = re.sub(rx, repl, out, flags=re.IGNORECASE)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,")
    if people and has_person(out):
        out = _insert_after_subject(out, MODESTY if lvl == "strict" else MODESTY_STANDARD)
    return out


def safe_query(query: str) -> str:
    """A stock search query: revealing words dropped (no modesty sentence, it's a search)."""
    if not query:
        return query
    if _HOLY.search(query):
        return "mosque interior light"
    out = query
    for rx in _REVEALING:
        out = re.sub(rx, " ", out, flags=re.IGNORECASE)
    out = re.sub(r"\s{2,}", " ", out).strip(" ,")
    return out or query


__all__ = ["Verdict", "SafetyBlocked", "check_text", "require_safe", "check_script", "plan_text",
           "safe_visual_prompt", "safe_query", "blocklist_check", "level", "MODESTY", "has_person"]
