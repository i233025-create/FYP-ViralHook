"""
ablation.py — Is it the examples or the model? (E4 §5, root-cause experiment)
==============================================================================
The Scripting Agent shows the creator's past reels (Roman Urdu) as examples.
Those examples come from ASR, which gets ~55% of words wrong (e4_asr_hamza_v1).
Do the scripts get better when the SAME model sees human-corrected examples?

    2 models × 2 example types × 3 topics × 3 hooks × 2 runs  (= 72 scripts)

  example types  asr    Roman Urdu from Whisper + romanizer (what the product uses)
                 clean  the human-corrected `reference` from data/e4_reference_sheet.csv
  models         qwen2.5:14b (current) and a small 7–8B model (fine-tuning candidate)

Kept fixed, so only the example text differs between the two arms:
  - the reels: only the reels with a human reference, in both arms
  - retrieval: the same top-3 reels per topic (searched on the English transcript)
  - the prompt: scripting_agent.build_prompt, one attempt, no rewrites
  - the scoring: scripting_agent.evaluate_script against the CLEAN style card
    (the creator's true voice), with ONE judge model for every script
  - pairs: every asr script has a clean twin (same model, topic, hook, run)

Extra metric, not in the agent: ASR leak = per 100 script words, how many are
words that appear only in the ASR transcripts and never in the corrected ones
("farsh bait", "daray", "armi"). It measures the root cause directly.

The automatic scores miss nonsense Urdu and wrong facts (FINDINGS §4.3), so
`blind` writes a shuffled sheet without the arm/model for a human rating.

How to read the result (decided before the run):
  clean − asr clearly > 0 (95% CI above 0) on overall or the human rating
      → the examples are the cause → fix ASR / romanization first
  no clear difference, and clean scripts still rated poor by the human
      → the model is the cause → fine-tune a small model for Roman Urdu
  One run varies by ~±6 overall points (FINDINGS §4.2): do not read single scripts.

Usage (from the repo root, Ollama running, models pulled):
  python experiments/rag_e4/ablation.py run --tag v1                 # ~1–2 h, resumes if stopped
  python experiments/rag_e4/ablation.py run --tag try --runs 1 --hooks 1 --topics 1   # quick check
  python experiments/rag_e4/ablation.py blind --tag v1               # then rate the sheet
  python experiments/rag_e4/ablation.py report --tag v1              # → results/e4_ablation_v1.md

Outputs: data/e4_ablation_<tag>.jsonl (scripts, git-ignored), data/e4_blind_<tag>.csv
(git-ignored), results/e4_ablation_<tag>.md (numbers and leaked ASR spellings, safe to commit).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import statistics
import sys
import time
import uuid
from collections import Counter
from pathlib import Path

HERE = Path(__file__).parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))
from asr_check import DATA_DIR, RESULTS_DIR, SHEET, _ci, normalise  # noqa: E402

TOPICS = ["Lahore ki sab se purani nihari shop try ki",          # same topics as FINDINGS §4.2
          "Karachi ki 500 rupay wali biryani vs 3000 wali",
          "Peshawar ke chapli kabab ka asli raaz"]
MODELS = ["qwen2.5:14b", "qwen2.5:7b"]
JUDGE = "qwen2.5:14b"
ARMS = ("asr", "clean")
MIN_LEAK_WORD_LEN = 3
METRICS = ("overall", "style_match", "hook_strength", "structure", "timing", "asr_leak", "human")


# ─── Data ──────────────────────────────────────────────────────────────────────

def topic_of(file: str) -> str:
    """Reel file name → short topic ("(Ep 10-30). Haji Fazal Tikka shop, ... Kushbu laga kai Team-" → "Haji Fazal Tikka shop, ...")."""
    name = re.sub(r"\.mp4$", "", file)
    name = re.split(r"Kushbu|Location|@", name)[0]
    name = re.sub(r"\(Ep [^)]*\)\.?", "", name)
    return re.sub(r"\s+", " ", name).strip(" -.,") or file


def load_reels(sheet: Path = SHEET, asr_column: str = "small", data_dir: Path = DATA_DIR) -> list[dict]:
    """Reels with a human reference: English transcript (retrieval), ASR and clean Roman Urdu."""
    if not sheet.exists():
        raise SystemExit(f"{sheet} not found — see asr_check.py")
    rows = [r for r in csv.DictReader(sheet.open(encoding="utf-8-sig")) if (r.get("reference") or "").strip()]
    if rows and asr_column not in rows[0]:
        raise SystemExit(f"Column '{asr_column}' not in the sheet (have: {', '.join(rows[0])})")
    reels, english = [], {}
    for r in rows:
        if r["creator"] not in english:
            path = data_dir / r["creator"] / "transcripts_small_en.json"
            english[r["creator"]] = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        en = (english[r["creator"]].get(r["file"]) or {}).get("text", "").strip()
        if not en:
            print(f"  skip (no English transcript): {r['file'][:60]}")
            continue
        reels.append({"file": r["file"], "topic": topic_of(r["file"]), "english": en,
                      "asr": r[asr_column].strip(), "clean": r["reference"].strip()})
    if len(reels) < 3:
        raise SystemExit(f"Only {len(reels)} usable reels — need at least 3")
    return reels


def examples(reels: list[dict], arm: str) -> list[dict]:
    """Reels in the shape scripting_agent.load_creator_examples returns."""
    return [{"topic": r["topic"], "hook_type": "", "hook_text": "", "key_phrases": [],
             "transcript": r["english"], "language": "ur", "transcript_roman": r[arm]} for r in reels]


def asr_only_vocab(reels: list[dict], topics: list[str]) -> frozenset:
    """Words ASR wrote that the human never wrote (normalised spelling) — the ASR errors."""
    asr = set(normalise(" ".join(r["asr"] for r in reels)))
    clean = set(normalise(" ".join(r["clean"] for r in reels)))
    topic_words = set(normalise(" ".join(topics)))
    return frozenset(w for w in asr - clean - topic_words if len(w) >= MIN_LEAK_WORD_LEN)


def leak(text: str, vocab: frozenset) -> tuple[float, list[str]]:
    """ASR-only words per 100 words of `text`, and which ones."""
    words = normalise(text)
    hits = [w for w in words if w in vocab]
    return round(100 * len(hits) / max(len(words), 1), 2), hits


# ─── Run ───────────────────────────────────────────────────────────────────────

def _key(rec: dict) -> tuple:
    """What identifies one run, so finished runs are skipped."""
    return rec["model"], rec["arm"], rec["topic"], rec["hook"], rec["run"]


def read_jsonl(path: Path) -> list[dict]:
    """Read a JSON Lines file ([] if missing)."""
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _default_workspace() -> Path | None:
    """The first user workspace that has a profile."""
    users = ROOT / "data" / "users"
    found = [p for p in users.iterdir() if (p / "creator_profile.json").exists()] if users.exists() else []
    return found[0] if len(found) == 1 else None


def run(tag: str, models: list[str], judge: str, runs: int, n_hooks: int, n_topics: int,
        workspace: Path | None, asr_column: str) -> Path:
    """Generate and score the scripts of every arm."""
    from pipeline.agents import scripting_agent as sa
    from pipeline.creator_paths import CreatorPaths
    from pipeline.local_llm import LocalLLMError

    if os.getenv("LLM_PROVIDER", "ollama").lower() != "ollama":
        raise SystemExit("Set LLM_PROVIDER=ollama — the models here are local Ollama models")
    workspace = workspace or _default_workspace()
    if workspace is None:
        raise SystemExit("Pass --workspace data/users/<id> (the creator's workspace: profile + Module 2 stats)")
    paths = CreatorPaths.at(workspace)
    profile, multimodal = sa._load_creator_profile(paths), sa.load_multimodal_stats(paths)
    if not profile:
        raise SystemExit(f"No creator_profile.json in {workspace}")

    reels = load_reels(asr_column=asr_column)
    topics = TOPICS[:n_topics]
    ex = {arm: examples(reels, arm) for arm in ARMS}
    base = {arm: sa.build_style_baseline(ex[arm], multimodal) for arm in ARMS}
    transcripts = [r[k] for r in reels for k in ("english", "asr", "clean")]   # copy check: every version
    vocab = asr_only_vocab(reels, topics)
    structure = sa._extract_style_params(profile)["structure"]
    hooks = sa.variant_hooks(profile, n_hooks)
    print(f"{len(reels)} reels · ASR = '{asr_column}' · {len(vocab)} ASR-only words · hooks {hooks} · "
          f"judge {judge} · {base['clean']['wpm']} wpm")
    for arm in ARMS:
        card = base[arm].get("urdu_style") or {}
        print(f"  {arm:5} style card: opener {sa.urdu_style.opener_phrase(card)!r}, "
              f"catchphrases {[c['phrase'] for c in card.get('catchphrases', [])][:5]}")

    retrieved = {t: [ex["asr"].index(e) for e in sa.retrieve_examples(ex["asr"], t)] for t in topics}
    out = DATA_DIR / f"e4_ablation_{tag}.jsonl"
    done = {_key(r) for r in read_jsonl(out) if r.get("ok")}
    total = len(models) * runs * len(topics) * len(hooks) * len(ARMS)
    previous_model = os.environ.get("SCRIPT_MODEL")
    n = 0
    try:
        for model in models:
            for run_i in range(1, runs + 1):
                for topic in topics:
                    for hook in hooks:
                        for arm in ARMS:
                            n += 1
                            rec = {"model": model, "arm": arm, "topic": topic, "hook": hook, "run": run_i}
                            if _key(rec) in done:
                                continue
                            started = time.time()
                            shots = [ex[arm][i] for i in retrieved[topic]]
                            prompt = sa.build_prompt("full_pipeline", topic, hook, structure, profile,
                                                     base[arm], shots)
                            try:
                                os.environ["SCRIPT_MODEL"] = model        # generation
                                script = sa.generate_script(prompt, 1, hook)
                                os.environ["SCRIPT_MODEL"] = judge        # same judge for every script
                                scores = sa.evaluate_script(script, base["clean"], topic, transcripts)
                            except LocalLLMError as e:
                                print(f"[{n}/{total}] {model} {arm} FAILED: {e}")
                                rec.update(ok=False, error=str(e))
                            else:
                                voiceover = " ".join(s.voiceover for s in script.scenes)
                                leak_pct, hits = leak(voiceover, vocab)
                                overall = scores["overall"] * 10
                                rec.update(
                                    ok=True, id=uuid.uuid4().hex[:8], overall=round(overall, 1),
                                    **{k: scores[k] for k in ("style_match", "hook_strength", "structure",
                                                              "timing", "original")},
                                    asr_leak=leak_pct, leaked=hits,
                                    word_count=scores["measured"]["word_count"],
                                    concept=script.concept_name,
                                    scenes=[s.voiceover for s in script.scenes])
                                print(f"[{n}/{total}] {model} {arm:5} {topic[:25]:25} {hook:13} run {run_i}: "
                                      f"overall {overall:.0f}, leak {leak_pct}")
                            rec["seconds"] = round(time.time() - started, 1)
                            with out.open("a", encoding="utf-8") as fh:
                                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    finally:
        if previous_model is None:
            os.environ.pop("SCRIPT_MODEL", None)
        else:
            os.environ["SCRIPT_MODEL"] = previous_model
    print(f"Saved to {out}")
    return out


# ─── Human rating ──────────────────────────────────────────────────────────────

BLIND_HELP = ("urdu_quality 1–5: does this sound like natural Roman Urdu a Pakistani creator would say? "
              "5 = natural, 3 = understandable but odd phrases or ASR spellings, 1 = nonsense. "
              "facts_ok y/n: no wrong food facts. Rate without guessing which setup wrote it.")


def blind(tag: str, seed: int = 0) -> Path:
    """Make a shuffled sheet for blind human rating."""
    recs = [r for r in read_jsonl(DATA_DIR / f"e4_ablation_{tag}.jsonl") if r.get("ok")]
    if not recs:
        raise SystemExit("No scripts yet — run first")
    sheet = DATA_DIR / f"e4_blind_{tag}.csv"
    if sheet.exists():
        raise SystemExit(f"{sheet} exists — it may hold your ratings; move it away first")
    random.Random(seed).shuffle(recs)
    with sheet.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "topic", "script", "urdu_quality", "facts_ok", "notes"])
        for r in recs:
            w.writerow([r["id"], r["topic"], "\n".join(f"{i}. {v}" for i, v in enumerate(r["scenes"], 1)), "", "", ""])
    print(f"Wrote {len(recs)} scripts to {sheet}\n{BLIND_HELP}")
    return sheet


def read_ratings(path: Path) -> dict[str, float]:
    """Read the human ratings from the sheet."""
    if not path.exists():
        return {}
    ratings = {}
    for row in csv.DictReader(path.open(encoding="utf-8-sig")):
        try:
            ratings[row["id"]] = float(row["urdu_quality"])
        except (KeyError, TypeError, ValueError):
            continue
    return ratings


# ─── Report ────────────────────────────────────────────────────────────────────

def paired_deltas(recs: list[dict], metric: str) -> dict[str, list[float]]:
    """Per model: clean − asr for every (topic, hook, run) where both arms have the metric."""
    pairs: dict[tuple, dict] = {}
    for r in recs:
        if r.get(metric) is not None:
            pairs.setdefault((r["model"], r["topic"], r["hook"], r["run"]), {})[r["arm"]] = r[metric]
    out: dict[str, list[float]] = {}
    for (model, *_), arms in pairs.items():
        if len(arms) == 2:
            out.setdefault(model, []).append(arms["clean"] - arms["asr"])
    return out


def _mean_sd(values: list[float]) -> str:
    """Mean ± standard deviation as text."""
    if not values:
        return "–"
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{statistics.mean(values):.1f} ± {sd:.1f}"


LOWER_IS_BETTER = {"asr_leak"}


def _delta(values: list[float], rng: random.Random, lower_is_better: bool = False) -> str:
    """Mean difference with its confidence interval and a verdict."""
    if len(values) < 2:
        return "–"
    lo, hi = _ci(values, rng)
    up, down = ("asr better", "clean better") if lower_is_better else ("clean better", "asr better")
    verdict = up if lo > 0 else down if hi < 0 else "no clear difference"
    return f"{statistics.mean(values):+.1f} ({lo:+.1f} to {hi:+.1f}) · {verdict}"


def report(tag: str) -> Path:
    """Write the results report."""
    all_recs = read_jsonl(DATA_DIR / f"e4_ablation_{tag}.jsonl")
    recs = [r for r in all_recs if r.get("ok")]
    if not recs:
        raise SystemExit("No scripts yet — run first")
    ratings = read_ratings(DATA_DIR / f"e4_blind_{tag}.csv")
    for r in recs:
        r["human"] = ratings.get(r["id"])
    rng = random.Random(0)
    models = list(dict.fromkeys(r["model"] for r in recs))
    failed = len(all_recs) - len(recs)

    lines = [f"# E4 ablation — examples or model? ({tag})", "",
             f"Run: {time.strftime('%Y-%m-%dT%H:%M:%S')} · {len(recs)} scripts"
             + (f" ({failed} generations failed)" if failed else "")
             + f" · human ratings: {sum(r['human'] is not None for r in recs)}", "",
             "Overall 0–100, other metrics 0–10, ASR leak = ASR-only words per 100 script words "
             "(lower is better), human = urdu_quality 1–5 from the blind sheet. "
             "Every script is scored against the clean style card with the same judge.", "",
             "## Means (± SD)", "",
             "| Model | Examples | n | Overall | Style | Hook | Structure | Timing | Original | ASR leak | Human |",
             "|---|---|---|---|---|---|---|---|---|---|---|"]
    for model in models:
        for arm in ARMS:
            cell = [r for r in recs if r["model"] == model and r["arm"] == arm]
            col = {m: [r[m] for r in cell if r.get(m) is not None] for m in METRICS}
            lines.append(f"| {model} | {arm} | {len(cell)} | " + " | ".join(
                _mean_sd(col[m]) for m in ("overall", "style_match", "hook_strength", "structure", "timing"))
                + f" | {sum(bool(r['original']) for r in cell)}/{len(cell)} | {_mean_sd(col['asr_leak'])}"
                + f" | {_mean_sd(col['human'])} |")

    lines += ["", "## Paired effect of clean examples (clean − asr, same model/topic/hook/run)", "",
              "Mean difference (95% bootstrap CI). A CI that does not cross 0 is a clear effect.", "",
              "| Model | pairs | Overall | Style | Hook | ASR leak | Human |", "|---|---|---|---|---|---|---|"]
    deltas = {m: paired_deltas(recs, m) for m in ("overall", "style_match", "hook_strength", "asr_leak", "human")}
    for model in models:
        n_pairs = len(deltas["overall"].get(model, []))
        lines.append(f"| {model} | {n_pairs} | " + " | ".join(
            _delta(deltas[m].get(model, []), rng, m in LOWER_IS_BETTER) for m in deltas) + " |")

    leaked = Counter(w for r in recs if r["arm"] == "asr" for w in r.get("leaked", []))
    lines += ["", "## ASR spellings that reached the scripts (asr arm, top 15)", "",
              ", ".join(f"{w} ({c})" for w, c in leaked.most_common(15)) or "none", "",
              "## How to read this (decided before the run)", "",
              "- Clean examples clearly better (CI above 0 on overall or human) → the examples are "
              "the cause → fix ASR / romanization first.",
              "- No clear difference, and clean scripts still rated poor (human < ~3.5) → the model "
              "is the cause → fine-tune a small model for Roman Urdu.",
              "- Small model ≈ 14b with clean examples → a 7–8B model is enough to fine-tune or serve.",
              "- One run varies by ~±6 overall points (FINDINGS §4.2); read the paired CIs, not single scripts."]
    path = RESULTS_DIR / f"e4_ablation_{tag}.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nSaved to {path}")
    return path


def main() -> None:
    """Command line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--tag", default="v1")
    r.add_argument("--models", nargs="+", default=MODELS)
    r.add_argument("--judge", default=JUDGE)
    r.add_argument("--runs", type=int, default=2)
    r.add_argument("--hooks", type=int, default=3)
    r.add_argument("--topics", type=int, default=len(TOPICS))
    r.add_argument("--workspace", type=Path, help="creator workspace (default: the only one in data/users)")
    r.add_argument("--asr", default="small", help="sheet column used as the ASR examples (small / largev3)")
    b = sub.add_parser("blind")
    b.add_argument("--tag", default="v1")
    p = sub.add_parser("report")
    p.add_argument("--tag", default="v1")
    args = parser.parse_args()
    if args.cmd == "run":
        run(args.tag, args.models, args.judge, args.runs, args.hooks, args.topics, args.workspace, args.asr)
    elif args.cmd == "blind":
        blind(args.tag)
    else:
        report(args.tag)


if __name__ == "__main__":
    main()
