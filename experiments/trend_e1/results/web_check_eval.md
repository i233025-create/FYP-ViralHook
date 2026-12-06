# Check 5 (web) on the hand-labelled E1 rows

80 labelled rows, 4 days. Web check as of each row's date: Google News (PK) articles in the last 7 days vs the 3 weeks before, and Wikipedia pageviews of the matching article. Passes when either grows ≥ 1.3× (news ≥ 3 articles, Wikipedia ≥ 50 views/day).

Precision = share of rows the labellers called `trend`.

| Rows | Precision |
|---|---|
| All shown (no web check) | 0.56 (45/80) |
| Web check passes | 0.40 (4/10) |
| Web check fails (YouTube-only) | 0.59 (41/70) |
| No web signal | – |
| System `trend`/`emerging` | 0.62 (35/56) |
| System `trend`/`emerging` + web passes | 0.50 (4/8) |

## By niche

| Niche | Web passes | Precision when passes | Precision when fails |
|---|---|---|---|
| motivation | 3/20 | 0.00 (0/3) | 0.53 (9/17) |
| fitness_beginners | 5/20 | 0.40 (2/5) | 0.47 (7/15) |
| tech_reviews | 0/20 | – | 0.80 (16/20) |
| quick_recipes | 2/20 | 1.00 (2/2) | 0.50 (9/18) |

Per-row signals: `web_check_eval.csv`.
