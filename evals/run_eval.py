"""Run the extractor on every sample and score it against samples/expected/.

Usage (from the project root):
    venv\\Scripts\\python -m evals.run_eval              # all postings, 1 run
    venv\\Scripts\\python -m evals.run_eval --runs 3     # 3 runs, mean and min
    venv\\Scripts\\python -m evals.run_eval 03 06        # only these postings

- Exact fields: fixed values (enums, numbers, dates, emails) must match exactly.
- Lenient lists: each expected item counts as found if one model item shares
  at least LIST_MATCH of its words. Lenient on purpose; "Python" also hits
  inside "Python or Java a plus". An LLM judge is the planned v2.
LLM output varies between runs, so a prompt change only counts as an
improvement if it beats the spread shown by --runs.
Model outputs from the last run are saved to evals/out/.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from statistics import mean

from app.extract import extract

SAMPLES = Path("samples")
OUT = Path("evals/out")

EXACT_FIELDS = [
    "language", "seniority", "work_mode", "employment_type",
    "min_years_experience", "deadline", "visa_sponsorship",
    "apply_email", "apply_url",
]
CASE_INSENSITIVE_FIELDS = ["title", "company"]
COMPENSATION_KEYS = ["min_amount", "max_amount", "currency", "period"]
LIST_FIELDS = ["requirements", "nice_to_have", "responsibilities", "benefits", "locations"]
LIST_MATCH = 0.6


def words(s: str) -> set[str]:
    return set(re.findall(r"\w+", s.lower()))


def item_found(expected: str, got_items: list[str]) -> bool:
    exp = words(expected)
    if not exp:
        return True
    return any(len(exp & words(g)) / len(exp) >= LIST_MATCH for g in got_items)


def score_posting(expected: dict, got: dict) -> tuple[dict, list[str]]:
    """Return ({metric: (correct, total)}, mismatch messages)."""
    scores, misses = {}, []

    def exact(name, e, g):
        ok = e == g
        scores[name] = (int(ok), 1)
        if not ok:
            misses.append(f"{name}: expected {e!r}, got {g!r}")

    for f in EXACT_FIELDS:
        exact(f, expected.get(f), got.get(f))
    for f in CASE_INSENSITIVE_FIELDS:
        e, g = expected.get(f), got.get(f)
        exact(f, (e or "").strip().lower() or None, (g or "").strip().lower() or None)
    e_comp, g_comp = expected.get("compensation") or {}, got.get("compensation") or {}
    for k in COMPENSATION_KEYS:
        exact(f"compensation.{k}", e_comp.get(k), g_comp.get(k))

    for f in LIST_FIELDS:
        exp_items, got_items = expected.get(f, []), got.get(f, [])
        missing = [i for i in exp_items if not item_found(i, got_items)]
        scores[f] = (len(exp_items) - len(missing), len(exp_items))
        misses += [f"{f}: missing {i!r}" for i in missing]
        if not exp_items and got_items:
            misses.append(f"{f}: expected [], got {len(got_items)} items")
    return scores, misses


def run_once(postings: list[tuple[str, str, dict]], verbose: bool) -> dict:
    """One pass over all postings. Returns {metric: (correct, total)} summed."""
    totals: dict[str, list[int]] = {}
    for n, text, expected in postings:
        got = json.loads(extract(text).model_dump_json())
        (OUT / f"posting_{n}.json").write_text(
            json.dumps(got, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        scores, misses = score_posting(expected, got)
        for metric, (c, t) in scores.items():
            totals.setdefault(metric, [0, 0])
            totals[metric][0] += c
            totals[metric][1] += t
        if verbose:
            print(f"\n=== posting_{n}")
            for m in misses:
                print("  -", m)
    return {m: tuple(v) for m, v in totals.items()}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("only", nargs="*", help="posting numbers, e.g. 03 06")
    parser.add_argument("--runs", type=int, default=1)
    args = parser.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    postings = []
    for exp_path in sorted((SAMPLES / "expected").glob("posting_*.json")):
        n = exp_path.stem.split("_")[1]
        if args.only and n not in args.only:
            continue
        text = (SAMPLES / f"posting_{n}.txt").read_text(encoding="utf-8")
        postings.append((n, text, json.loads(exp_path.read_text(encoding="utf-8"))))

    runs = []
    for i in range(args.runs):
        if args.runs > 1:
            print(f"\n##### run {i + 1}/{args.runs}")
        runs.append(run_once(postings, verbose=True))

    print(f"\n=== Summary over {args.runs} run(s)  (score per run: mean / min)")
    for metric in runs[0]:
        total = runs[0][metric][1]
        if not total:
            continue
        correct = [r[metric][0] for r in runs]
        print(f"{metric:24} {mean(correct):5.1f} / {min(correct):2d}   of {total}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # Windows console mangles æøå otherwise
    main()
