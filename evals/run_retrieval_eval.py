"""Score retrieval: for real requirement lines, does the right evidence rank first?

Usage (from the project root):
    venv\\Scripts\\python -m evals.run_retrieval_eval               # direct + translated
    venv\\Scripts\\python -m evals.run_retrieval_eval --mode direct # no API calls
    venv\\Scripts\\python -m evals.run_retrieval_eval --fresh       # re-translate

Cases live in evals/private/retrieval_cases.json (git-ignored, because the
labels point at files in the private knowledge/ folder; rules at its top).
Chunks are built and embedded in memory exactly as app/ingest.py builds them,
so no database is needed and --model can try another fastembed model.

Modes:
- direct:     embed the requirement as written (Danish stays Danish).
- translated: what app/retrieve.py does: non-English postings get all their
              requirement lines translated to English in one Haiku call.
Translations are cached in evals/out/translations.json so re-runs are free and
stable; --fresh calls the API again (the translation itself varies a little).

Metrics per language: rank of the first relevant chunk -> hit@1, hit@3,
hit@5 and MRR (mean of 1/rank; 1.0 = always first). Gap cases are not scored;
their best similarity is shown next to the scored cases' to inform a future
"no evidence" threshold.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from statistics import mean, median

import numpy as np
from fastembed import TextEmbedding

from app.ingest import EMBED_MODEL, embed_text, load_chunks

CASES_FILE = Path("evals/private/retrieval_cases.json")  # git-ignored: labels name knowledge/ files
EXPECTED = Path("samples/expected")
OUT = Path("evals/out")
CACHE_FILE = OUT / "translations.json"


def load_cases() -> tuple[list[dict], dict[str, dict]]:
    cases = json.loads(CASES_FILE.read_text(encoding="utf-8"))["cases"]
    postings = {}
    for case in cases:
        pid = case["posting"]
        if pid not in postings:
            postings[pid] = json.loads((EXPECTED / f"posting_{pid}.json").read_text(encoding="utf-8"))
        actual = (postings[pid].get(case["field"]) or [None] * (case["index"] + 1))[case["index"]]
        if actual != case["text"]:
            sys.exit(f"posting {pid} {case['field']}[{case['index']}] is now {actual!r}, "
                     f"case says {case['text']!r}. Update the case.")
        case["language"] = postings[pid].get("language") or "en"
    return cases, postings


def posting_lines(posting: dict) -> list[tuple[str, int, str]]:
    """Every requirement line, as (field, index, text): what retrieve.py would send."""
    return [(field, i, text)
            for field in ("requirements", "nice_to_have")
            for i, text in enumerate(posting.get(field) or [])]


def translations(cases: list[dict], postings: dict[str, dict], fresh: bool) -> dict[tuple, str]:
    """English text per (posting, field, index), one API call per non-English posting."""
    from app.retrieve import TRANSLATE_MODEL, translate_to_english

    cache = {} if fresh or not CACHE_FILE.exists() else json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    result = {}
    for pid in sorted({c["posting"] for c in cases if c["language"] != "en"}):
        lines = posting_lines(postings[pid])
        texts = [t for _, _, t in lines]
        key = f"{pid}:{TRANSLATE_MODEL}:{hashlib.sha256(json.dumps(texts).encode()).hexdigest()[:12]}"
        if key not in cache:
            print(f"translating posting {pid} ({len(texts)} lines, {TRANSLATE_MODEL})...")
            cache[key] = translate_to_english(texts)
        for (field, i, _), english in zip(lines, cache[key]):
            result[(pid, field, i)] = english
    OUT.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def is_relevant(chunk, case) -> bool:
    return any(chunk.source == r["source"] and r.get("section", "").lower() in chunk.section.lower()
               for r in case.get("relevant", []))


def run(mode: str, cases, chunks, chunk_vecs, embedder, english) -> list[dict]:
    queries = [english.get((c["posting"], c["field"], c["index"]), c["text"]) if mode == "translated"
               else c["text"] for c in cases]
    qv = np.array(list(embedder.embed(queries)))
    qv /= np.linalg.norm(qv, axis=1, keepdims=True)
    results = []
    for case, query, scores in zip(cases, queries, qv @ chunk_vecs.T):
        order = np.argsort(-scores)
        top = chunks[order[0]]
        row = {"posting": case["posting"], "language": case["language"], "text": case["text"],
               "query": query, "gap": case.get("gap", False), "best_score": float(scores[order[0]]),
               "top": f"{top.source} > {top.section.split(' > ', 1)[-1]}"}
        if not row["gap"]:
            row["rank"] = next(r for r, j in enumerate(order, 1) if is_relevant(chunks[j], case))
        results.append(row)
    return results


def summarize(mode: str, results: list[dict]) -> dict:
    summary = {}
    for lang in sorted({r["language"] for r in results}):
        ranks = [r["rank"] for r in results if r["language"] == lang and not r["gap"]]
        summary[lang] = {
            "n": len(ranks),
            "hit@1": sum(x <= 1 for x in ranks), "hit@3": sum(x <= 3 for x in ranks),
            "hit@5": sum(x <= 5 for x in ranks), "mrr": round(mean(1 / x for x in ranks), 3),
        }
    return summary


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["direct", "translated", "both"], default="both")
    parser.add_argument("--model", default=EMBED_MODEL)
    parser.add_argument("--fresh", action="store_true", help="ignore cached translations")
    args = parser.parse_args()

    cases, postings = load_cases()
    embedder = TextEmbedding(args.model)
    chunks, _ = load_chunks(embedder)
    chunk_vecs = np.array(list(embedder.embed([embed_text(c) for c in chunks])))
    chunk_vecs /= np.linalg.norm(chunk_vecs, axis=1, keepdims=True)

    modes = ["direct", "translated"] if args.mode == "both" else [args.mode]
    english = translations(cases, postings, args.fresh) if "translated" in modes else {}

    all_results = {m: run(m, cases, chunks, chunk_vecs, embedder, english) for m in modes}
    print(f"\nmodel {args.model}, {len(chunks)} chunks, "
          f"{sum(not c.get('gap') for c in cases)} scored cases + {sum(bool(c.get('gap')) for c in cases)} gap cases")

    # Per-case ranks, side by side when both modes ran
    print("\nrank of first relevant chunk (1 = best)" + ("   direct -> translated" if len(modes) == 2 else ""))
    for i, case in enumerate(cases):
        if case.get("gap"):
            continue
        ranks = " -> ".join(f"{all_results[m][i]['rank']:2d}" for m in modes)
        changed = "" if len({all_results[m][i]["rank"] for m in modes}) == 1 else "  *"
        print(f"  {case['language']} {case['posting']}  {ranks}{changed}  {case['text'][:70]}")
        if len(modes) == 2 and case["language"] != "en":
            print(f"            translated: {all_results['translated'][i]['query'][:70]}")

    print("\nsummary")
    report = {"model": args.model, "modes": {}}
    for m in modes:
        summary = summarize(m, all_results[m])
        report["modes"][m] = {"summary": summary, "results": all_results[m]}
        for lang, s in summary.items():
            print(f"  {m:10s} {lang}  n={s['n']:2d}  hit@1 {s['hit@1']:2d}  hit@3 {s['hit@3']:2d}  "
                  f"hit@5 {s['hit@5']:2d}  MRR {s['mrr']:.3f}")

    last = all_results[modes[-1]]
    scored = [r["best_score"] for r in last if not r["gap"]]
    gaps = [r for r in last if r["gap"]]
    print(f"\nbest similarity ({modes[-1]}): scored cases median {median(scored):.3f}, min {min(scored):.3f}")
    for r in gaps:
        print(f"  gap  {r['best_score']:.3f}  {r['text'][:55]:55s} -> {r['top'][:45]}")

    OUT.mkdir(parents=True, exist_ok=True)
    out_file = OUT / "retrieval_eval.json"
    out_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nfull results: {out_file}")


if __name__ == "__main__":
    main()
