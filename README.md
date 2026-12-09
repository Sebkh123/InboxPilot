# InboxPilot

Reads a job posting, extracts its requirements, and checks a personal knowledge
base for evidence that each requirement is met: covered, partly or not covered,
always with a quote from the knowledge base. Quotes are verified in code, so the
model cannot claim experience the knowledge base doesn't show.

## Choosing the judge model

The coverage judge (`app/match.py`) reads `JUDGE_MODEL` from `.env`. Each model
was scored with `evals/run_match_eval.py`: 9 postings, 87 requirement lines, one
judge call per posting. Scores are counts of eval lines, not percentages.

| Judge model | Gap lines: not covered (no invented experience) | Lines with evidence found | Multi-part lines: exactly partly | Invented quotes | Cost of a full run |
|---|---|---|---|---|---|
| `claude-haiku-5-5` (default) | 19/20, 19/20 | 34/35, 34/35 | 9/11, 10/11 | 0 | **$0.03** |
| `claude-sonnet-5-5` | 18/20 | 31/35 | 7/11 | 0 | $0.29 |
| `claude-opus-5-5` (reference) | 20/20 | 34/35 | 10/11 | 0 | ≈ $0.66 |

Two numbers in a cell are two separate runs. Verdicts on borderline lines vary by
about one line per group from run to run. Haiku is the default: it is close to
Opus and costs about 4% as much. Haiku thinks longer, producing about 40K output
tokens a run against about 16K for Opus, but at its price that barely counts.
Opus's cost is from an earlier run with a slightly shorter prompt.

Run the eval (it caches judge output in `evals/out/`, so re-scoring is free):

```
python -m evals.run_match_eval                              # JUDGE_MODEL from .env
python -m evals.run_match_eval --model claude-sonnet-5-5    # compare another model
python -m evals.run_match_eval --fresh                      # new calls, to measure variance
```
