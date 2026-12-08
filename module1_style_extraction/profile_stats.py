"""
profile_stats.py — Counting what the creator's videos have in common.

The creator profile used to be written by the LLM from the 3 per-video
profiles a retriever returned (RAG_TOP_K = 3). With 10 videos, 7 were never
seen, and a topic from one video (one eyeshadow-palette video out of 10)
became the creator's niche. Now:

  - every video's profile goes into the synthesis (no top-k), and
  - the things that can be counted are counted HERE, in code, not by the LLM:
    content format, tone, hook type, pacing and topics. The LLM gets the counts
    as facts and writes only the descriptive fields (niche, audience, summary).

A topic is "recurring" only if at least MIN_SUPPORT videos share it. Topic tags
are free text ("affordable makeup", "makeup products"), so similar tags are
grouped by embedding similarity before counting.

Each video's title / caption is evidence too: captions.csv (columns
file, caption) next to the videos, or else the file name.
"""

from __future__ import annotations

import csv
import math
import re
from collections import Counter
from pathlib import Path
from typing import Callable, Iterable

# ─── Vocabularies (the per-video prompt picks from these) ─────────────────────
# Format = WHAT KIND of video it is. Tone = HOW the creator sounds. They used to
# be one field, so a product review could only be labelled "Educational".
FORMATS: dict[str, str] = {
    "Review / Recommendations": "judges, compares or recommends products, brands or services; "
                                "includes 'best X', 'top 10', 'worth it or not', 'exposing brands'",
    "Food tasting": "tries food at a restaurant or stall and reacts / rates it",
    "Tutorial / How-to": "teaches step by step how to do or make something",
    "Routine / GRWM": "shows the creator's own routine, e.g. get ready with me, skincare routine",
    "Collection / Haul": "shows things the creator owns or just bought WITHOUT judging them; if the "
                         "video says what is worth buying, best, or not worth it, it is Review / Recommendations",
    "Explainer": "explains a fact, idea, news or concept",
    "Vlog / Story": "the creator's day, trip, experience or personal story",
    "Comedy / Skit": "mainly jokes, skits, memes or relatable humour; includes 'POV:' reels and "
                     "acted situations with on-screen text, even about a technical subject",
    "Opinion / Rant": "the creator's opinion or complaint about something",
    "Motivation": "inspires or motivates the viewer",
}
TONES: dict[str, str] = {
    "Conversational": "casual, like talking to a friend",
    "Enthusiastic": "excited, high energy, hyping things up",
    "Honest / Critical": "frank verdicts, points out flaws, 'not worth your money'",
    "Humorous": "jokes and funny delivery",
    "Calm": "slow, soft, relaxed",
    "Educational": "teacher-like, explains how or why something works (NOT just reviewing products)",
    "Inspirational": "uplifting, motivating",
    "Sarcastic": "ironic, mocking",
    "Technical": "jargon-heavy, detailed specifications",
}
HOOK_TYPES = ("Contrarian", "Curiosity Gap", "Bold Claim", "Question", "Statistic", "Story")
PACINGS = ("Slow", "Moderate", "Fast-paced")

MIN_SUPPORT = 2               # videos a topic needs to count as "recurring"
TOPIC_SIMILARITY = 0.6        # cosine above which two topic tags are the same topic
MAX_TOPICS = 6
SECOND_SHARE = 0.3            # a 2nd tone/format is named too when ≥ 30% of videos have it


def options_text(vocab: dict[str, str]) -> str:
    """'A (definition); B (definition)' for the prompt."""
    return "; ".join(f"{name} ({definition})" for name, definition in vocab.items())


def normalise_choice(value, allowed: Iterable[str], default: str) -> str:
    """Map an LLM answer onto the allowed list ('review' → 'Review / Recommendations')."""
    allowed = list(allowed)
    text = str(value or "").strip().lower()
    if not text:
        return default
    for name in allowed:                                   # exact, ignoring case
        if text == name.lower():
            return name
    for name in allowed:                                   # any part: 'review' ↔ 'Review / Recommendations'
        parts = [p.strip().lower() for p in re.split(r"[/,]", name)]
        if any(p and (p in text or text in p) for p in parts):
            return name
    return default


# ─── Titles / captions ────────────────────────────────────────────────────────

def _key(name: str) -> str:
    """Comparable file name: no folder, extension, case or punctuation."""
    return re.sub(r"[^a-z0-9]+", "", Path(str(name)).stem.lower())


def _keys(name: str) -> set[str]:
    """The upload renames 'a b.mp4' to '03_a_b.mp4': match with and without that prefix."""
    stem = Path(str(name)).stem
    return {_key(stem), _key(re.sub(r"^\d{1,3}_", "", stem))}


def load_captions(folder) -> dict[str, str]:
    """
    captions.csv in the video folder → {file key: caption}. Columns: file (or
    filename / video) and caption. Missing or unreadable file → {}.
    """
    path = Path(folder) / "captions.csv"
    if not path.is_file():
        return {}
    try:
        with open(path, encoding="utf-8-sig", newline="") as f:
            rows = list(csv.DictReader(f))
    except (OSError, csv.Error, UnicodeDecodeError):
        return {}
    captions = {}
    for row in rows:
        row = {str(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
        name = row.get("file") or row.get("filename") or row.get("video") or ""
        if name and row.get("caption"):
            captions[_key(name)] = row["caption"]
    return captions


# What Whisper "hears" in silence or music-only audio (its training data was
# full of video outros). A meme reel with on-screen text only comes back as
# one of these; the profiler must not invent a topic from it.
ASR_SILENCE_PHRASES = {
    "thanks for watching", "thank you for watching", "thank you so much for watching",
    "thank you", "thanks", "thank you very much", "bye", "bye bye", "you", "i", "so", "okay", "oh",
    "please subscribe", "subscribe", "like and subscribe", "don t forget to subscribe",
    "subtitles by the amara org community", "music", "applause", "silence",
}


def asr_noise(text: str) -> bool:
    """
    True when an ASR transcript carries no speech: under 3 words, or only a
    known silence phrase (possibly repeated, e.g. "Thank you. Thank you.").
    """
    words = re.findall(r"[a-z0-9]+", str(text or "").lower())
    if len(words) < 3:
        return True
    joined = " ".join(words)
    return any(joined == p or joined.replace(p, "").strip() == "" for p in ASR_SILENCE_PHRASES)


def informative_title(title: str) -> bool:
    """
    Does a title tell the LLM anything? A caption does; a file-name fallback
    like "3" or "ig DZ1etjBPvoN" (an id) does not. Needs two real words.
    """
    return len(re.findall(r"(?<![A-Za-z0-9])[A-Za-z]{2,}(?![A-Za-z0-9])", str(title or ""))) >= 2


def video_title(path: str, captions: dict[str, str] | None = None, max_chars: int = 400) -> str:
    """The creator's own caption for this video, else a title from its file name."""
    for key in _keys(path):
        if captions and key in captions:
            return re.sub(r"\s+", " ", captions[key])[:max_chars]
    stem = re.sub(r"^\d{1,3}_", "", Path(str(path)).stem)
    return re.sub(r"[_\s]+", " ", stem).strip()[:max_chars]


# ─── Counting ─────────────────────────────────────────────────────────────────

def ranked(values: Iterable[str]) -> list[dict]:
    """[{'name': ..., 'videos': n}] most common first, blanks / 'Unknown' left out."""
    counts = Counter(v for v in values if v and v != "Unknown")
    return [{"name": name, "videos": n} for name, n in counts.most_common()]


def _normalise(vec) -> list[float]:
    """Scale a vector to length 1."""
    norm = math.sqrt(sum(x * x for x in vec)) or 1.0
    return [x / norm for x in vec]


def cluster_topics(tag_lists: list[list[str]], embed: Callable[[list[str]], list] | None,
                   threshold: float = TOPIC_SIMILARITY) -> list[dict]:
    """
    Group similar topic tags and count the VIDEOS in each group.

    tag_lists: one list of tags per video. Returns [{'topic', 'videos', 'tags'}],
    most videos first. The topic name is the group's most used tag. Without
    an embedder, only identical tags (ignoring case) are grouped.
    """
    videos_of: dict[str, set[int]] = {}
    shown: dict[str, str] = {}               # lower case → first spelling seen ("TV", "Pakistani")
    for i, tags in enumerate(tag_lists):
        for tag in tags or []:
            text = re.sub(r"\s+", " ", str(tag)).strip()
            if text:
                videos_of.setdefault(text.lower(), set()).add(i)
                shown.setdefault(text.lower(), text)
    if not videos_of:
        return []
    # most used tags seed the groups, so the group name is a common tag
    tags = sorted(videos_of, key=lambda t: (-len(videos_of[t]), len(t), t))
    vectors = [_normalise(v) for v in embed(tags)] if embed else None

    groups: list[dict] = []          # {'seed': index, 'tags': [...]}
    for i, tag in enumerate(tags):
        best, best_sim = None, threshold
        if vectors:
            for g in groups:
                sim = sum(a * b for a, b in zip(vectors[i], vectors[g["seed"]]))
                if sim >= best_sim:
                    best, best_sim = g, sim
        if best is None:
            groups.append({"seed": i, "tags": [tag]})
        else:
            best["tags"].append(tag)

    out = []
    for g in groups:
        videos = set().union(*(videos_of[t] for t in g["tags"]))
        out.append({"topic": _display(shown[g["tags"][0]]), "videos": len(videos), "tags": g["tags"]})
    return sorted(out, key=lambda g: -g["videos"])


def _display(tag: str) -> str:
    """'affordable makeup' → 'Affordable makeup'; 'TV parlour' stays as written."""
    return tag[:1].upper() + tag[1:]


def _top(counts: list[dict], n_videos: int, default: str) -> str:
    """The most common value, plus the second when it is close ('A and B')."""
    if not counts:
        return default
    names = [counts[0]["name"]]
    if len(counts) > 1 and counts[1]["videos"] >= max(2, SECOND_SHARE * n_videos):
        names.append(counts[1]["name"])
    return " and ".join(names)


def compute_stats(profiles: list[dict], embed=None) -> dict:
    """Counts across ALL per-video profiles (see the module docstring)."""
    n = len(profiles)
    topics = cluster_topics([p.get("topic_tags") or [p.get("topic", "")] for p in profiles], embed)
    support = MIN_SUPPORT if n >= 4 else 1
    recurring = [t for t in topics if t["videos"] >= support][:MAX_TOPICS]
    return {
        "videos": n,
        "min_support": support,
        "formats": ranked(p.get("content_format") for p in profiles),
        "tones": ranked(p.get("tone") for p in profiles),
        "hooks": ranked(p.get("hook_type") for p in profiles),
        "pacing": ranked(p.get("pacing") for p in profiles),
        "topics": topics,
        "recurring": recurring,
    }


def stats_text(stats: dict) -> str:
    """The counts as plain lines for the synthesis prompt."""
    n = stats["videos"]

    def line(label, items, key="name"):
        """One line of counts, e.g. "Hooks: Question 4/10"."""
        return f"{label}: " + (", ".join(f"{i[key]} {i['videos']}/{n}" for i in items) or "unknown")

    single = [t for t in stats["topics"] if t["videos"] < stats["min_support"]]
    lines = [
        f"Videos analysed: {n}",
        line("Content format", stats["formats"]),
        line("Tone", stats["tones"]),
        line("Hook type", stats["hooks"]),
        line("Pacing", stats["pacing"]),
        line(f"Recurring topics (in {stats['min_support']}+ videos)", stats["recurring"], key="topic"),
    ]
    if single:
        lines.append("Topics from ONE video only (do NOT treat as the niche): "
                     + ", ".join(t["topic"] for t in single[:10]))
    return "\n".join(lines)


def apply_stats(profile: dict, stats: dict) -> dict:
    """Overwrite the countable fields with the counts; keep the LLM's descriptive fields."""
    n = stats["videos"]
    recurring = [t["topic"] for t in stats["recurring"]] or [t["topic"] for t in stats["topics"][:3]]
    hooks = [h["name"] for h in stats["hooks"] if h["videos"] >= stats["min_support"]] \
        or [h["name"] for h in stats["hooks"][:1]]
    return {
        **profile,
        "content_format": _top(stats["formats"], n, "Other"),
        "dominant_tone": _top(stats["tones"], n, profile.get("dominant_tone") or "Conversational"),
        "avg_pacing": stats["pacing"][0]["name"] if stats["pacing"] else profile.get("avg_pacing", "Moderate"),
        "signature_hooks": hooks[:4] or profile.get("signature_hooks", []),
        "recurring_topics": recurring,
        "videos_analyzed": n,
        "counts": {
            "formats": stats["formats"], "tones": stats["tones"], "hooks": stats["hooks"],
            "topics": [{"name": t["topic"], "videos": t["videos"]} for t in stats["topics"]],
        },
    }
