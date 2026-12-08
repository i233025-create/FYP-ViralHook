# E4 ablation — examples or model? (v1)

Run: 2026-11-26T11:52:26 · 71 scripts (1 generations failed) · human ratings: 71

Overall 0–100, other metrics 0–10, ASR leak = ASR-only words per 100 script words (lower is better), human = urdu_quality 1–5 from the blind sheet. Every script is scored against the clean style card with the same judge.

## Means (± SD)

| Model | Examples | n | Overall | Style | Hook | Structure | Timing | Original | ASR leak | Human |
|---|---|---|---|---|---|---|---|---|---|---|
| qwen2.5:14b | asr | 18 | 72.4 ± 8.9 | 5.8 ± 1.0 | 4.7 ± 2.1 | 9.9 ± 0.3 | 8.5 ± 2.3 | 17/18 | 13.0 ± 5.6 | 2.1 ± 0.3 |
| qwen2.5:14b | clean | 18 | 78.8 ± 5.7 | 6.0 ± 1.1 | 6.3 ± 2.1 | 9.8 ± 0.5 | 9.4 ± 1.1 | 16/18 | 0.7 ± 1.1 | 3.1 ± 0.6 |
| qwen2.5:7b | asr | 18 | 73.7 ± 9.3 | 5.9 ± 0.8 | 6.7 ± 1.8 | 9.1 ± 1.0 | 7.9 ± 3.1 | 13/18 | 17.3 ± 7.2 | 1.7 ± 0.5 |
| qwen2.5:7b | clean | 17 | 72.7 ± 7.7 | 5.5 ± 1.0 | 5.9 ± 2.0 | 9.4 ± 0.8 | 8.3 ± 2.1 | 12/17 | 0.3 ± 0.7 | 2.4 ± 0.5 |

## Paired effect of clean examples (clean − asr, same model/topic/hook/run)

Mean difference (95% bootstrap CI). A CI that does not cross 0 is a clear effect.

| Model | pairs | Overall | Style | Hook | ASR leak | Human |
|---|---|---|---|---|---|---|
| qwen2.5:14b | 18 | +6.4 (+1.4 to +11.5) · clean better | +0.2 (-0.6 to +1.0) · no clear difference | +1.5 (+0.1 to +3.0) · clean better | -12.3 (-15.1 to -9.8) · clean better | +1.0 (+0.7 to +1.3) · clean better |
| qwen2.5:7b | 17 | -1.7 (-8.3 to +4.9) · no clear difference | -0.4 (-1.1 to +0.2) · no clear difference | -1.0 (-2.2 to +0.2) · no clear difference | -17.1 (-20.5 to -14.0) · clean better | +0.6 (+0.4 to +0.9) · clean better |

## ASR spellings that reached the scripts (asr arm, top 15)

kaho (58), thai (49), rahay (42), smakhawandiyon (39), bhati (35), armi (34), rahen (18), girta (11), bait (10), tala (8), farsh (7), kontala (7), pakhi (6), ragle (6), zar (5)

## How to read this (decided before the run)

- Clean examples clearly better (CI above 0 on overall or human) → the examples are the cause → fix ASR / romanization first.
- No clear difference, and clean scripts still rated poor (human < ~3.5) → the model is the cause → fine-tune a small model for Roman Urdu.
- Small model ≈ 14b with clean examples → a 7–8B model is enough to fine-tune or serve.
- One run varies by ~±6 overall points (FINDINGS §4.2); read the paired CIs, not single scripts.
