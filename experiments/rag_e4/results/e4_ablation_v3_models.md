# E4 ablation — examples or model? (v3_models)

Run: 2026-11-26T13:41:24 · 151 scripts (3 generations failed) · human ratings: 0

Overall 0–100, other metrics 0–10, ASR leak = ASR-only words per 100 script words (lower is better), human = urdu_quality 1–5 from the blind sheet. Every script is scored against the clean style card with the same judge.

## Means (± SD)

| Model | Examples | n | Overall | Style | Hook | Structure | Timing | Original | ASR leak | Human |
|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5:14b | asr | 18 | 76.2 ± 10.1 | 6.1 ± 1.2 | 6.4 ± 2.4 | 9.3 ± 0.8 | 8.6 ± 2.4 | 17/18 | 4.6 ± 3.2 | – |
| qwen2.5:14b | clean | 18 | 79.1 ± 7.6 | 6.0 ± 1.4 | 6.9 ± 1.8 | 9.5 ± 0.8 | 9.2 ± 2.4 | 11/18 | 0.6 ± 1.2 | – |
| gemma3:12b | asr | 15 | 60.7 ± 5.7 | 5.9 ± 0.9 | 7.9 ± 1.9 | 8.9 ± 0.3 | 1.7 ± 2.3 | 15/15 | 3.5 ± 1.6 | – |
| gemma3:12b | clean | 18 | 60.6 ± 6.8 | 5.4 ± 1.5 | 7.7 ± 1.5 | 9.2 ± 0.7 | 1.9 ± 2.6 | 14/18 | 0.5 ± 0.6 | – |
| qwen3:14b | asr | 18 | 76.9 ± 7.6 | 6.8 ± 1.0 | 5.1 ± 2.5 | 9.3 ± 0.9 | 9.5 ± 0.9 | 17/18 | 0.9 ± 1.0 | – |
| qwen3:14b | clean | 18 | 79.2 ± 6.5 | 6.6 ± 0.9 | 6.6 ± 2.2 | 9.0 ± 0.8 | 9.5 ± 0.9 | 6/18 | 0.2 ± 0.7 | – |
| aya-expanse:8b | asr | 18 | 64.1 ± 11.6 | 5.0 ± 1.1 | 6.7 ± 1.7 | 8.8 ± 0.6 | 5.2 ± 3.7 | 18/18 | 2.2 ± 1.4 | – |
| aya-expanse:8b | clean | 18 | 68.3 ± 8.5 | 6.0 ± 1.7 | 7.4 ± 2.5 | 8.1 ± 0.9 | 5.8 ± 3.9 | 7/18 | 0.2 ± 0.4 | – |
| gemma3:27b | asr | 5 | 68.5 ± 5.8 | 6.9 ± 1.2 | 6.8 ± 2.3 | 9.5 ± 0.7 | 4.1 ± 3.0 | 5/5 | 3.1 ± 1.7 | – |
| gemma3:27b | clean | 5 | 68.8 ± 12.6 | 7.6 ± 0.6 | 4.9 ± 1.8 | 9.0 ± 0.5 | 5.9 ± 4.0 | 2/5 | 0.0 ± 0.0 | – |

## Paired effect of clean examples (clean − asr, same model/topic/hook/run)

Mean difference (95% bootstrap CI). A CI that does not cross 0 is a clear effect.

| Model | pairs | Overall | Style | Hook | ASR leak | Human |
|---|---|---|---|---|---|---|
| qwen2.5:14b | 18 | +2.9 (-3.1 to +8.6) · no clear difference | -0.1 (-0.9 to +0.7) · no clear difference | +0.5 (-0.4 to +1.4) · no clear difference | -3.9 (-5.7 to -2.2) · clean better | – |
| gemma3:12b | 15 | +0.7 (-3.0 to +4.4) · no clear difference | -0.4 (-1.4 to +0.7) · no clear difference | -0.2 (-0.8 to +0.4) · no clear difference | -3.0 (-3.8 to -2.2) · clean better | – |
| qwen3:14b | 18 | +2.2 (-1.4 to +6.5) · no clear difference | -0.3 (-0.7 to +0.2) · no clear difference | +1.5 (+0.4 to +2.9) · clean better | -0.7 (-1.3 to -0.1) · clean better | – |
| aya-expanse:8b | 18 | +4.2 (-2.1 to +10.5) · no clear difference | +1.0 (+0.1 to +1.9) · clean better | +0.8 (-0.4 to +1.9) · no clear difference | -2.0 (-2.7 to -1.3) · clean better | – |
| gemma3:27b | 5 | +0.3 (-8.4 to +8.7) · no clear difference | +0.7 (-0.4 to +1.8) · no clear difference | -1.8 (-3.3 to -0.2) · asr better | -3.1 (-4.4 to -1.9) · clean better | – |

## ASR spellings that reached the scripts (asr arm, top 15)

rahay (49), kaho (27), daray (22), smakon (21), tuma (11), kon (7), nesar (6), real (5), kuchh (5), banta (3), pahle (3), nahen (3), tumari (3), hun (3), tekha (3)

## How to read this (decided before the run)

- Clean examples clearly better (CI above 0 on overall or human) → the examples are the cause → fix ASR / romanization first.
- No clear difference, and clean scripts still rated poor (human < ~3.5) → the model is the cause → fine-tune a small model for Roman Urdu.
- Small model ≈ 14b with clean examples → a 7–8B model is enough to fine-tune or serve.
- One run varies by ~±6 overall points (FINDINGS §4.2); read the paired CIs, not single scripts.
