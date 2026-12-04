# Work report — 2026-11-18

**Branch:** `feature/urdu-transcripts` · **Commit:** `619312b` (20 files, +2163 / −42)
**Where:** GPU lab PC (RTX 4000 Ada, 20 GB) · **Rule kept:** local models only

Technical details, tables and metric definitions are in
`experiments/rag_e4/FINDINGS_2026-11-18.md`. The 18 generated scripts are in
`experiments/rag_e4/results/e4_backend_scripts_2026-11-18.md`. This report
covers the whole day: what was done, what was decided and why, and how to
continue.

---

## 1. Goal for the day

Pakistani creators speak a mix of Urdu and English. The pipeline transcribed
them in English only (best for retrieval, E1). That is a translation, so the
creator's own words, catchphrases and Urdu–English mix were lost. The goal was to
make scripts sound like the creator: keep a **Roman Urdu** transcript for
style, measure the creator's style from it, and test it end to end in the real
backend.

## 2. Summary

| Area | Result |
|---|---|
| Lab PC setup | Done: NVIDIA driver, ffmpeg, uv, Python 3.11 venv, Ollama with `qwen2.5:14b` and `3b` |
| Romanization (Urdu script → Roman Urdu) | Works. Two bugs fixed (Urdu-script leftovers, accented letters) |
| Backend end to end | Works: sign-in → upload → profile (Module 1 + 2) → `/script/generate` |
| Bugs in the new style code | 8 found in the real run, all fixed, each with a regression test |
| Evaluation | 18 scripts: overall **83.2 ± 5.7**, **18/18 original** |
| Remaining quality problem | Roman Urdu content is weak (nonsense phrases, wrong facts, ASR spellings) |
| Decision | No bigger model (GPU shared with video). Find the root cause first, then fine-tune a **small** model if needed |
| Prepared for home | Reference sheet: 12 Hamza reels to correct (`~/e4_home_pack.zip`) |
| Tests | 359 passed, 1 skipped; flake8 clean on changed files |

## 3. Timeline

### 3.1 Environment setup
- The PC had been rebooted, so the NVIDIA driver loaded and `torch.cuda.is_available()` was True.
- `uv` installed, venv at `~/.venvs/viralhook` (torch 2.2.2 CUDA 12.1,
  openai-whisper, faster-whisper, qdrant-client 1.20, open-clip, pytest).
- Ollama: the first install stopped half way because `sudo` failed, so
  `llama-server` was missing and every call returned `500`. The user re-ran the
  installer in a terminal. The systemd service looks for models in
  `/usr/share/ollama`, so we disabled it and run `ollama serve` as the user
  (models in `~/.ollama`). **It has to be started after every reboot.**
- The `qwen2.5:14b` download was cut by the reboot and was restarted (9 GB).
- Found: `Dockerfile.backend` pins `qdrant-client==1.9.1`, but the code needs
  ≥1.10. Not fixed yet.

### 3.2 Romanization check (3 reels, Whisper small)
- First run: reel 3 failed. The 32-word last chunk came back half in Urdu
  script, and the retry gave the same answer (same temperature).
  → The short tail is merged into the previous chunk, and the retry raises the temperature.
- Second run: one chunk came back as academic transliteration (`mōṭa chāvl`).
  → `plain_latin()` + prompt rule "plain a–z only".
- Finding: the main errors come from Whisper `small`, not from romanization
  ("bishawar" for Peshawar). The backend uses `large-v3`, which is clearly better.

### 3.3 Videos
- The user copied `RAG_videos_by_creator.zip` (1.7 GB, 204 mp4). It was made on
  Windows (`\` paths), so it was extracted with Python to `~/rag_videos/RAG_videos_by_creator/<creator>/<v1|v2>/`.

### 3.4 Backend end-to-end run
1. `uvicorn server:app` (port 8000), test user in the local dev DB.
2. Upload of 5 Hamza Bhatti reels. curl failed on the emoji/`@` filenames, so we used Python `requests`.
3. Profile job: ~6 min. The Urdu pass ran with `large-v3` on GPU. `transcript_ur`
   and `transcript_roman` were stored for all reels.
4. `/script/generate`: 3 variants in ~2–3 min.
5. Later the profile was rebuilt from all **17** reels (~12 min). This needed the
   new `MAX_UPLOAD_VIDEOS` env override, because the limit is 10 per upload and a
   new upload replaces the profile.

### 3.5 Bugs found and fixed (in order)
Each fix was followed by a regeneration to check it. Details are in FINDINGS §3.

| # | Problem seen | Fix |
|---|---|---|
| 1 | Creator measured at 2% English, so the evaluator said "use more Urdu" | English word list (SCOWL, 64k) decides what is English, not Whisper's paraphrased translation → ~10% |
| 2 | Creator sentence = 332 words (Urdu ASR has no punctuation) | Sentence length and questions come from the English transcript when the Roman text is unpunctuated |
| 3 | Greeting "bhati armi" used as content | Opener/closer detection (first 6 / last 8 words, ≥20% of reels), joins a greeting split by ASR, prompt says scene 1 only |
| 4 | Scripts measured as 56–78-word sentences | Each scene ends a sentence when scoring |
| 5 | Scripts ended "… let me" | ≥20% rule for openers/closers |
| 6 | Fragments tacked on ("ko to bhai", "batao ke ar") | Fragment filter + each catchphrase shown with a ≤7-word example of how the creator says it |
| 7 | Hook score 0–2 after the greeting fix | Hook judged and counted without the greeting (fuzzy match) |
| 8 | ASR misspellings in catchphrases ("farsh bait" = first bite) | The local LLM cannot fix them reliably (tested). Prompt note added, but it only half works (see 3.7) |

### 3.6 Evaluation (final configuration)
3 topics × 2 runs × 3 variants = 18 scripts, Hamza profile from 17 reels.

| Metric | Mean | SD | Min–Max |
|---|---|---|---|
| Overall (0–100) | 83.2 | 5.7 | 74–92 |
| Style | 6.8 | 0.8 | 5.6–7.8 |
| Hook | 6.9 | 2.1 | 2.9–9.2 |
| Structure | 9.9 | 0.3 | 8.8–10 |
| Timing | 9.7 | 0.6 | 7.7–10 |
| Original | 18/18 | | |

On the Lahore topic, before vs after the fixes (one run each, indicative only):
hook ~0.8 → ~5.8, overall ~65 → ~80.

**What is good:** every script opens with Hamza's greeting and then a real hook
("bhati armi pakhir raglay kya fark hai 500 ki biryani se 3000 ki?"). Scripts
end with his sign-off ("mujhe comments mein batao…"). The Urdu–English mix
matches him (~10% English).

**What is not good** (the scores do not catch it):
- nonsense phrases ("galib ka qalam ki tarah", "shor ka shahenshah")
- wrong facts (chicken in chapli kabab)
- ASR spellings copied ("hum daray kar rahay hain", "bhati armi")
- repetition inside a script

### 3.7 Spelling hint check
After the prompt note (2 topics × 3 scripts): "bhati armi" 6/6, "hum daray"
3/6, "first bite" 0/6. Overall 84 (unchanged). 2/6 failed the copy check by
copying the greeting plus the creator's next words. **Conclusion:** the hint does
not solve ASR spellings.

## 4. Decisions and why

| Decision | Why |
|---|---|
| Two transcripts per reel: English for retrieval, Roman Urdu for style | E1 showed English is best for retrieval. Style needs the creator's own words. |
| Style measured without an LLM (style card) | Reproducible, and the same measure is used for the creator and for generated scripts, so they are comparable |
| **No bigger LLM** (e.g. 27B) | ~17 GB would leave no GPU memory for video generation on the same card |
| **Root cause first, then fine-tune a small model (7–8B, QLoRA) if needed** | Problems come from 3 layers (ASR, romanization, script writing). Fine-tuning the wrong layer wastes weeks. A small model serves in ~5 GB. |
| Creator review/edit of greeting and catchphrases: later | Reliable way to fix ASR spellings, but it is a UI step creators may skip. Not core for now. |
| Judge on many runs, not one | One run varies by about ±6 overall points (SD 5.7) |

## 5. What changed in the code (commit `619312b`)

| File | Change |
|---|---|
| `pipeline/urdu_style.py` (new) | Romanization (chunking, retry, plain Latin), English/Urdu lexicon, style card (English share, catchphrases + examples, opener/closer, address, sentence length), prompt text, greeting stripping |
| `pipeline/data/english_words.txt.gz` (new) | 64k English words (SCOWL), with a README for how it was built |
| `pipeline/agents/scripting_agent.py` | Uses the Roman transcripts and the style card. Fixed sentence stats, hook without greeting, scene ends, copy check allows catchphrases/greeting |
| `module1_style_extraction/*` | Second Whisper pass (`language="ur"`, large-v3 on GPU) + romanization, stored in ChromaDB |
| `server.py` | `MAX_UPLOAD_VIDEOS` env override (default 10) |
| `tests/backend/test_urdu_style.py` (new) | Tests for all of the above, including each bug in §3.5 |
| `experiments/rag_e4/` (new) | E4 scripts (romanize, ASR check, style cards), tests, README, FINDINGS, results |

## 6. Open issues

| Issue | Priority |
|---|---|
| Root cause of the weak Roman Urdu (ASR vs model) | **High**: next experiment |
| ASR spellings in catchphrases / greeting | High: depends on the root cause; creator edit later |
| `Dockerfile.backend`: `qdrant-client==1.9.1` breaks multimodal retrieval | Medium |
| Profile niche from `qwen2.5:3b` is wrong ("Cooking & Property") | Medium |
| `rapidocr_onnxruntime` missing, so Module 2 caption/tone analysis is skipped | Low |
| Ollama runs as a user process (restart after reboot) | Low |
| Module 1 output only partly visible in the job log | Low |
| E1 v2 topic labels (102 rows) still empty | Separate task (see `experiments/rag_e1/HANDOFF.md`) |

## 7. Next steps

1. **At home:** correct the reference sheet (`~/e4_home_pack.zip`). It has 12 Hamza reels,
   ~10–15 min each, and the rules are in its README.
2. Put it back at `experiments/rag_e1/data/e4_reference_sheet.csv`, then run
   `python experiments/rag_e4/asr_check.py score --tag hamza_v1`. This gives WER for
   Whisper small vs large-v3.
3. **Root-cause experiment:** {14b, small 7–8B} × {ASR examples, clean
   examples} × 3 topics × 2 runs.
   - Clean examples help a lot → fix ASR/romanization.
   - They don't → fine-tune a small model for Roman Urdu.
4. Decide on fine-tuning from those numbers. Then creator edit, Dockerfile pin,
   and the profile niche.

## 8. How to resume on the lab PC

```bash
nohup ollama serve > ~/.ollama/serve.log 2>&1 &          # after every reboot
cd ~/FYP-ViralHook && source ~/.venvs/viralhook/bin/activate
python -m pytest -q tests/backend experiments/rag_e4/tests   # expect all passing
MAX_UPLOAD_VIDEOS=20 uvicorn server:app --port 8000          # backend for tests
```

- Videos: `~/rag_videos/RAG_videos_by_creator/`.
- Test profile (17 Hamza reels): `data/users/472949ade3e045e781a516db29315c0d/`
  (git-ignored, local dev DB).
