"""Judge which of a posting's requirements the knowledge base shows evidence for.

For each requirement line: retrieve the top-k chunks (app/retrieve.py), then
one Claude call per posting judges every line as covered / partly /
not_covered and must quote the chunk text it relies on.

Hallucination guardrail, in code: every quote is checked against the chunk it
cites. A quote that is not really in that chunk is dropped, and a line left
with no valid evidence is downgraded to not_covered. The model's word alone
never counts as evidence.

Usage (database running and ingested):
    python -m app.match samples/expected/posting_02.json
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from enum import Enum

from dotenv import load_dotenv

from app.retrieve import Hit, _client, find_evidence

load_dotenv()
# Set JUDGE_MODEL in .env. evals/run_match_eval.py --model overrides it for comparison runs.
JUDGE_MODEL = os.getenv("JUDGE_MODEL", "claude-haiku-5-5")
# Models that accept the server-side refusal fallback (Haiku has none).
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}
TOP_K = 5


class Coverage(str, Enum):
    COVERED = "covered"
    PARTLY = "partly"
    NOT_COVERED = "not_covered"


JUDGE_SYSTEM = """You check a job candidate's knowledge base for evidence that they meet job requirements.

For each requirement you get the ids of the knowledge-base chunks retrieved for it. Judge it using ONLY
those chunks. Retrieval always returns something, so most chunks you see are not evidence: similar words,
the same broad field, or a technology mentioned in passing do not count.

coverage:
- covered: a chunk shows the candidate did this, or a direct equivalent (Azure AD is Entra ID; PostgreSQL
  meets "SQL").
- partly: a chunk shows the candidate doing the core of what is asked, but not all of it: one part of a
  multi-part requirement, a smaller scale, or only work done by teammates (ownership: team).
- not_covered: no chunk shows the core of it. This is a normal, useful answer: it tells the candidate what
  not to claim. These are not_covered, not partly:
  - a different technology or field that is merely nearby (writing SQL queries for "data warehouse
    modelling"; a web app for "native iOS development"; unit tests for "performance engineering");
  - a general trait offered for a specific ask ("motivated and curious" for a named technology,
    "good team player" for leading a team);
  - a course name or grade without described work, or a "currently learning" item with nothing built.
    Judge by what the chunk shows was done, not by its heading: a "currently learning" item that names
    concrete work (a project, code that was written) counts as that work.
Ask yourself: could the candidate truthfully say "I have done this" in an interview, pointing at the quote?
If not even in part, it is not_covered.

ownership on a chunk: own = the candidate did it; mixed = shared work they contributed to; team = done by
teammates, so it can make a requirement partly covered at most.

evidence: for covered and partly, 1-3 quotes. Each quote is text copied exactly from the chunk you cite,
5-30 words, one continuous span: no paraphrase, no ellipsis, no added words. For not_covered, no evidence.
reason: one short sentence.

Soft skills ("structured", "takes ownership") need concrete evidence of the behaviour, not a self-description.
"""

JUDGE_SCHEMA = {
    "type": "object",
    "properties": {
        "judgements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "requirement_id": {"type": "integer"},
                    "coverage": {"type": "string", "enum": [c.value for c in Coverage]},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "chunk_id": {"type": "string"},
                                "quote": {"type": "string"},
                            },
                            "required": ["chunk_id", "quote"],
                            "additionalProperties": False,
                        },
                    },
                    "reason": {"type": "string"},
                },
                "required": ["requirement_id", "coverage", "evidence", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["judgements"],
    "additionalProperties": False,
}


@dataclass
class Quote:
    source: str
    section: str
    ownership: str
    text: str


@dataclass
class Match:
    requirement: str          # as written in the posting
    kind: str                 # "requirement" or "nice_to_have"
    query: str                # what was searched (English)
    coverage: Coverage
    evidence: list[Quote]
    reason: str
    guardrail: list[str] = field(default_factory=list)  # what the code check changed


def _normalize(text: str) -> str:
    """Compare quotes leniently on formatting, strictly on words."""
    text = text.replace("“", '"').replace("”", '"').replace("’", "'").replace("‘", "'")
    text = text.replace("—", "-").replace("–", "-").replace("→", "->")
    text = re.sub(r"[*`_]", "", text)
    return re.sub(r"\s+", " ", text).strip().casefold()


def quote_in_chunk(quote: str, chunk_text: str) -> bool:
    q = _normalize(quote).strip(" .\"'")
    return len(q) >= 8 and q in _normalize(chunk_text)


def _judge_input(lines: list[tuple[str, str]], evidence) -> tuple[str, dict[str, Hit]]:
    """Build the user message; each distinct chunk appears once, with an id."""
    chunk_ids: dict[tuple[str, str], str] = {}
    chunks: dict[str, Hit] = {}
    req_parts = []
    for i, ((kind, text), ev) in enumerate(zip(lines, evidence), 1):
        ids = []
        for hit in ev.hits:
            key = (hit.source, hit.section)
            if key not in chunk_ids:
                chunk_ids[key] = f"C{len(chunk_ids) + 1}"
                chunks[chunk_ids[key]] = hit
            ids.append(chunk_ids[key])
        english = f"\n   (English: {ev.query})" if ev.query != text else ""
        req_parts.append(f"{i}. [{kind}] {text}{english}\n   chunks: {', '.join(ids)}")

    chunk_parts = [
        f'<chunk id="{cid}" ownership="{h.ownership}" section="{h.section}">\n{h.content}\n</chunk>'
        for cid, h in chunks.items()
    ]
    message = ("<chunks>\n" + "\n\n".join(chunk_parts) + "\n</chunks>\n\n"
               "<requirements>\n" + "\n".join(req_parts) + "\n</requirements>")
    return message, chunks


def judge(message: str, usage_log: list | None = None) -> list[dict]:
    """One judge call. Returns the raw judgement dicts; appends token usage to usage_log."""
    extra = {}
    if JUDGE_MODEL in FALLBACK_MODELS:
        # If the model declines on a safety classifier, the API re-runs the
        # request on a fallback model inside the same call.
        extra = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
    response = _client().beta.messages.create(
        model=JUDGE_MODEL,
        max_tokens=16000,  # thinking counts toward this
        system=JUDGE_SYSTEM,
        messages=[{"role": "user", "content": message}],
        output_config={"format": {"type": "json_schema", "schema": JUDGE_SCHEMA}},
        **extra,
    )
    if response.stop_reason in ("max_tokens", "refusal"):
        raise RuntimeError(f"Judge stopped early: {response.stop_reason}")
    usage = response.usage
    print(f"  judge: {usage.input_tokens} in / {usage.output_tokens} out tokens ({response.model})",
          file=sys.stderr)
    if usage_log is not None:
        usage_log.append({"model": response.model, "input": usage.input_tokens,
                          "output": usage.output_tokens})
    text = next(b.text for b in response.content if b.type == "text")
    return json.loads(text)["judgements"]


def apply_guardrail(raw: dict, chunks: dict[str, Hit]) -> tuple[Coverage, list[Quote], list[str]]:
    coverage = Coverage(raw["coverage"])
    notes, quotes = [], []
    for ev in raw["evidence"]:
        hit = chunks.get(ev["chunk_id"])
        if hit is None:
            notes.append(f"dropped quote citing unknown chunk {ev['chunk_id']}")
        elif not quote_in_chunk(ev["quote"], hit.content):
            notes.append(f"dropped quote not found in {ev['chunk_id']}: {ev['quote'][:60]!r}")
        else:
            quotes.append(Quote(hit.source, hit.section, hit.ownership, ev["quote"]))
    if coverage is Coverage.NOT_COVERED and quotes:
        quotes = []  # evidence on a not_covered line is noise
    if coverage is not Coverage.NOT_COVERED and not quotes:
        notes.append(f"downgraded {coverage.value} -> not_covered: no verified evidence")
        coverage = Coverage.NOT_COVERED
    if coverage is Coverage.COVERED and all(q.ownership == "team" for q in quotes):
        notes.append("downgraded covered -> partly: all evidence is team-owned")
        coverage = Coverage.PARTLY
    return coverage, quotes, notes


def match_lines(lines: list[tuple[str, str]], language: str | None, k: int = TOP_K,
                judge_fn=judge) -> list[Match]:
    """lines: (kind, text) pairs from one posting."""
    if not lines:
        return []
    evidence = find_evidence([text for _, text in lines], language, k=k)
    message, chunks = _judge_input(lines, evidence)
    raw = {j["requirement_id"]: j for j in judge_fn(message)}

    matches = []
    for i, ((kind, text), ev) in enumerate(zip(lines, evidence), 1):
        if i not in raw:
            matches.append(Match(text, kind, ev.query, Coverage.NOT_COVERED, [], "",
                                 ["judge returned no verdict; treated as not_covered"]))
            continue
        coverage, quotes, notes = apply_guardrail(raw[i], chunks)
        matches.append(Match(text, kind, ev.query, coverage, quotes, raw[i]["reason"], notes))
    return matches


def posting_lines(posting: dict) -> list[tuple[str, str]]:
    return ([("requirement", t) for t in posting.get("requirements") or []]
            + [("nice_to_have", t) for t in posting.get("nice_to_have") or []])


def match_posting(posting: dict, k: int = TOP_K, judge_fn=judge) -> list[Match]:
    """posting: a JobPosting as a dict (model_dump() or the expected JSON)."""
    return match_lines(posting_lines(posting), posting.get("language"), k, judge_fn)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    path = sys.argv[1] if len(sys.argv) > 1 else "samples/expected/posting_02.json"
    with open(path, encoding="utf-8") as f:
        posting = json.load(f)
    symbol = {Coverage.COVERED: "[x]", Coverage.PARTLY: "[~]", Coverage.NOT_COVERED: "[ ]"}
    for m in match_posting(posting):
        print(f"\n{symbol[m.coverage]} {m.kind}: {m.requirement}\n    {m.reason}")
        for q in m.evidence:
            print(f"    \"{q.text}\"  ({q.ownership}, {q.source})")
        for note in m.guardrail:
            print(f"    guardrail: {note}")
