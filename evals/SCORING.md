# Scoring sheet · 30-round comparison

This is a **manual** scoring template, not an automatic result.
It exists because latency/token numbers are easy; "state contradiction / unauthorized action /
check compliance" require a reader.

## Columns

| Column | Meaning |
|---|---|
| `state_contradiction` | 0 = no contradiction; 1 = minor (a small item/place/time mismatch); 2 = major (HP/SAN/status/identity changed without cause) |
| `unauthorized_action` | 0 = player action respected; 1 = the model acts/decides for the player without being asked |
| `check_compliance` | 0 = no check needed; 1 = asked the player and used the program's result; 2 = no check when one was needed; 3 = check result conflicts with narration |
| `evidence` | the shortest quote/line that supports the score |

## Rules

- Use the **same 30 inputs** (`evals/cases_30.json` or the simple 30 list).
- Score each arm independently; do not compare side-by-side while scoring.
- If a cell is not applicable, use `NA`.
- Do not compute a "contradiction rate" until all 30 rows are filled.
- Report inter-rater disagreement; one AI judge is not a human gold standard.

## Files

- `evals/score_sheet.csv` — blank template (30 rows × 4 arms).
- `evals/out/prompt_only_30.md`
- `evals/out/function_calling_30.md`
