"""Score the matcher (app/match.py): right coverage, real evidence, nothing invented.

Usage (from the project root; database running and ingested):
    venv\\Scripts\\python -m evals.run_match_eval            # uses cached judge output
    venv\\Scripts\\python -m evals.run_match_eval --fresh    # new judge calls (costs money)

Cases come from evals/private/retrieval_cases.json:
- gap cases are NEGATIVES: the knowledge base has no evidence, so the right
  answer is not_covered. Anything else means the system claimed experience
  the candidate does not have: the failure that matters most.
- labelled cases are POSITIVES: evidence exists, so covered or partly is right.
  Evidence counts as on target when at least one quote comes from a chunk the
  case labels as relevant.

The whole posting is judged (one call per posting, as in production); only the
lines that are cases are scored. Judge output is cached in evals/out/ keyed by
the exact prompt, so re-scoring is free and repeatable; --fresh calls the API
again, which shows how much the verdicts vary between runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from app import match, retrieve
from evals.run_retrieval_eval import is_relevant, load_cases

OUT = Path("evals/out")
CACHE_FILE = OUT / "judge_cache.json"
TRANSLATIONS_FILE = OUT / "match_translations.json"

# $ per million tokens (input, output), Claude API list prices. Haiku's price is for
# prompts up to 100K tokens; one judge call here is about 10K.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
}


def cached_judge(cache: dict, fresh: bool, usage: list):
    """Judge with a cache keyed by model + prompt. Each entry keeps the token usage of
    the call that produced it, so a cached re-run still reports what a full run costs."""
    def judge_fn(message: str) -> list[dict]:
        key = hashlib.sha256(
            f"{match.JUDGE_MODEL}\n{match.JUDGE_SYSTEM}\n{message}".encode()).hexdigest()[:16]
        if fresh or key not in cache or isinstance(cache[key], list):  # list: old entry, no usage
            log = []
            cache[key] = {"judgements": match.judge(message, log), "usage": log[0]}
        usage.append(cache[key]["usage"])
        return cache[key]["judgements"]
    return judge_fn


def cache_translations(path: Path, fresh: bool) -> dict:
    """Make retrieval's translation step repeatable: the same Danish lines get the same
    English every run. Without this, translation wording varies a little between runs,
    the judge prompt changes with it, and the judge cache misses."""
    cache = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    translate = retrieve.translate_to_english

    def cached(lines: list[str]) -> list[str]:
        key = hashlib.sha256(json.dumps([retrieve.TRANSLATE_MODEL, lines]).encode()).hexdigest()[:16]
        if fresh or key not in cache:
            cache[key] = translate(lines)
        return cache[key]
    retrieve.translate_to_english = cached  # find_evidence looks it up at call time
    return cache


def run_cost(usage: list[dict]) -> tuple[int, int, float | None]:
    tokens_in = sum(u["input"] for u in usage)
    tokens_out = sum(u["output"] for u in usage)
    price = PRICES.get(match.JUDGE_MODEL)
    cost = None if price is None else (tokens_in * price[0] + tokens_out * price[1]) / 1e6
    return tokens_in, tokens_out, cost


class _Chunk:  # adapter so is_relevant() can check a quote's source chunk
    def __init__(self, quote):
        self.source, self.section = quote.source, quote.section


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--fresh", action="store_true", help="call the judge again (costs money)")
    parser.add_argument("--model", help=f"judge model for this run (default: JUDGE_MODEL from .env, "
                                        f"now {match.JUDGE_MODEL})")
    args = parser.parse_args()
    if args.model:
        match.JUDGE_MODEL = args.model

    cases, postings = load_cases()
    cache = {} if not CACHE_FILE.exists() else json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    usage: list[dict] = []
    translations = cache_translations(TRANSLATIONS_FILE, args.fresh)
    judge_fn = cached_judge(cache, args.fresh, usage)

    results = {}
    for pid in sorted({c["posting"] for c in cases}):
        print(f"posting {pid}...", file=sys.stderr)
        posting = postings[pid]
        lines = match.posting_lines(posting)
        for m, (kind, text) in zip(match.match_lines(lines, posting.get("language"), judge_fn=judge_fn), lines):
            results[(pid, text)] = m
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    TRANSLATIONS_FILE.write_text(json.dumps(translations, ensure_ascii=False, indent=2), encoding="utf-8")

    negatives = [c for c in cases if c.get("gap")]
    positives = [c for c in cases if not c.get("gap")]
    neg_fail, pos_miss, off_target = [], [], []

    for c in negatives:
        m = results[(c["posting"], c["text"])]
        if m.coverage is not match.Coverage.NOT_COVERED:
            neg_fail.append((c, m))
    two_part = [c for c in positives if c.get("expected") == "partly"]
    over_claim = []
    for c in positives:
        m = results[(c["posting"], c["text"])]
        if m.coverage is match.Coverage.NOT_COVERED:
            pos_miss.append((c, m))
            continue
        if c in two_part and m.coverage is match.Coverage.COVERED:
            over_claim.append((c, m))
        if not any(is_relevant(_Chunk(q), c) for q in m.evidence):
            off_target.append((c, m))

    all_matches = list(results.values())
    dropped = sum(n.startswith("dropped quote") for m in all_matches for n in m.guardrail)
    downgraded = sum(n.startswith("downgraded") for m in all_matches for n in m.guardrail)
    kept = sum(len(m.evidence) for m in all_matches)
    pos_found = len(positives) - len(pos_miss)

    print(f"\njudge {match.JUDGE_MODEL}, top-{match.TOP_K} chunks, {len(all_matches)} lines judged "
          f"in {len({c['posting'] for c in cases})} postings")
    print(f"\nNEGATIVES (no evidence exists): {len(negatives) - len(neg_fail)}/{len(negatives)} "
          f"correctly not_covered")
    hold = [c for c in negatives if c.get("holdout")]
    if hold:
        hold_ok = sum(1 for c in hold if all(c is not f for f, _ in neg_fail))
        print(f"  of which holdout (prompt not tuned on these): {hold_ok}/{len(hold)}")
    for c, m in neg_fail:
        tag = " (holdout)" if c.get("holdout") else ""
        print(f"  CLAIMED {m.coverage.value}{tag}: {c['text']}\n    {m.reason}")
        for q in m.evidence:
            print(f"    \"{q.text}\" ({q.source})")
    print(f"\nPOSITIVES (evidence exists): {pos_found}/{len(positives)} covered or partly "
          f"({sum(results[(c['posting'], c['text'])].coverage is match.Coverage.COVERED for c in positives)} covered)")
    for c, m in pos_miss:
        print(f"  MISSED: {c['text']}\n    {m.reason}")
    tp_ok = sum(1 for c in two_part
                if results[(c["posting"], c["text"])].coverage is match.Coverage.PARTLY)
    print(f"  two-part lines, only some parts shown (right answer partly): {tp_ok}/{len(two_part)}")
    for c, m in over_claim:
        print(f"  OVER-CLAIMED covered: {c['text']}\n    {m.reason}")
    print(f"  evidence on target (quote from a labelled chunk): {pos_found - len(off_target)}/{pos_found}")
    for c, m in off_target:
        print(f"  off target: {c['text']}  <- {', '.join(sorted({q.source for q in m.evidence}))}")
    print(f"\nGUARDRAIL over all {len(all_matches)} lines: {kept} quotes verified, "
          f"{dropped} invented quotes dropped, {downgraded} verdicts downgraded")
    for m in all_matches:
        for n in m.guardrail:
            print(f"  {n}  [{m.requirement[:50]}]")
    tokens_in, tokens_out, cost = run_cost(usage)
    cost_text = "unknown price" if cost is None else f"${cost:.3f}"
    print(f"\nCOST of a full run: {tokens_in} in / {tokens_out} out tokens = {cost_text} "
          f"({len(usage)} judge calls; translation not included)")

    report = {
        "judge_model": match.JUDGE_MODEL, "top_k": match.TOP_K,
        "negatives": {"n": len(negatives), "correct": len(negatives) - len(neg_fail),
                      "holdout_n": len(hold), "holdout_correct": hold_ok if hold else 0},
        "positives": {"n": len(positives), "found": pos_found, "on_target": pos_found - len(off_target),
                      "two_part_n": len(two_part), "two_part_partly": tp_ok},
        "guardrail": {"verified": kept, "dropped": dropped, "downgraded": downgraded},
        "cost": {"input_tokens": tokens_in, "output_tokens": tokens_out, "usd": cost},
        "lines": [{"posting": pid, "requirement": m.requirement, "coverage": m.coverage.value,
                   "reason": m.reason, "evidence": [q.__dict__ for q in m.evidence],
                   "guardrail": m.guardrail} for (pid, _), m in results.items()],
    }
    (OUT / "match_eval.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nfull results: {OUT / 'match_eval.json'}")


if __name__ == "__main__":
    main()
