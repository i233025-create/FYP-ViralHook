# E4 ablation — examples or model? (v2_largev3)

Run: 2026-11-26T12:26:38 · 36 scripts · human ratings: 0

Overall 0–100, other metrics 0–10, ASR leak = ASR-only words per 100 script words (lower is better), human = urdu_quality 1–5 from the blind sheet. Every script is scored against the clean style card with the same judge.

## Means (± SD)

| Model | Examples | n | Overall | Style | Hook | Structure | Timing | Original | ASR leak | Human |
|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5:14b | asr | 18 | 76.2 ± 10.1 | 6.1 ± 1.2 | 6.4 ± 2.4 | 9.3 ± 0.8 | 8.6 ± 2.4 | 17/18 | 4.6 ± 3.2 | – |
| qwen2.5:14b | clean | 18 | 79.1 ± 7.6 | 6.0 ± 1.4 | 6.9 ± 1.8 | 9.5 ± 0.8 | 9.2 ± 2.4 | 11/18 | 0.6 ± 1.2 | – |

## Paired effect of clean examples (clean − asr, same model/topic/hook/run)

Mean difference (95% bootstrap CI). A CI that does not cross 0 is a clear effect.

| Model | pairs | Overall | Style | Hook | ASR leak | Human |
|---|---|---|---|---|---|---|
| qwen2.5:14b | 18 | +2.9 (-3.1 to +8.6) · no clear difference | -0.1 (-0.9 to +0.7) · no clear difference | +0.5 (-0.4 to +1.4) · no clear difference | -3.9 (-5.7 to -2.2) · clean better | – |

## ASR spellings that reached the scripts (asr arm, top 15)

smakon (10), rahay (9), daray (8), kaho (6), tuma (5), kon (2), khonde (2), tumar (2), real (2), core (2), banta (2), tara (2), kuchh (2), nahen (2), tumari (2)

## How to read this (decided before the run)

- Clean examples clearly better (CI above 0 on overall or human) → the examples are the cause → fix ASR / romanization first.
- No clear difference, and clean scripts still rated poor (human < ~3.5) → the model is the cause → fine-tune a small model for Roman Urdu.
- Small model ≈ 14b with clean examples → a 7–8B model is enough to fine-tune or serve.
- One run varies by ~±6 overall points (FINDINGS §4.2); read the paired CIs, not single scripts.
