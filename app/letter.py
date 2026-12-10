"""Draft a cover letter from verified evidence only, then check every claim in it.

Pipeline for one posting:
1. match_posting (app/match.py): each requirement judged, with quotes verified in code.
2. draft: the drafter sees only those verified quotes (E ids), the profile summary
   (P ids) and the requirements judged not covered (G ids). Each sentence it writes
   lists the ids it rests on.
3. claim check, in two layers:
   - code: cited ids must exist; every number in a sentence must appear in its
     cited text;
   - model: an independent call reads each sentence with only its cited text and
     decides whether it says something about the candidate and, if so, whether the
     cited text supports it. It does not trust the drafter's own labels.
4. If anything fails, the drafter gets the problems back once to fix or drop those
   sentences, and the letter is checked again.

Style (voice, structure, example letters, signature) comes from knowledge/style.md,
which is git-ignored like the rest of knowledge/.

Usage (database running and ingested):
    python -m app.letter samples/expected/posting_02.json
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from app.ingest import database_url
from app.llm import structured
from app.match import Coverage, Match, match_posting

load_dotenv()
LETTER_MODEL = os.getenv("LETTER_MODEL", "claude-opus-5-5")  # writing quality matters; one call per letter
CHECK_MODEL = os.getenv("CHECK_MODEL", "claude-haiku-5-5")
STYLE_FILE = Path("knowledge/style.md")
OUT_DIR = Path("out/letters")
MAX_REVISIONS = 1


@dataclass
class Evidence:
    id: str          # E1.. verified quote, P1.. profile chunk, G1.. requirement not covered
    text: str
    ownership: str   # own | mixed | team; "" for gaps
    note: str        # what it supports, for the drafter
    source: str = "" # file > heading path: which project or CV section it comes from


@dataclass
class Sentence:
    paragraph: int
    text: str
    cites: list[str]
    about_candidate: bool | None = None
    verdict: str | None = None       # supported | overstated | unsupported
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


# ---------------------------------------------------------------- evidence

def profile_evidence() -> list[Evidence]:
    """The profile summary chunk(s): education and current status, quotable as a whole."""
    with psycopg.connect(database_url()) as conn:
        rows = conn.execute(
            "SELECT section, ownership, content FROM chunks "
            "WHERE source = 'cv/profile.md' AND section ILIKE %s ORDER BY id", ("%summary%",)
        ).fetchall()
    return [Evidence(f"P{i}", content, ownership, "profile summary", f"cv/profile.md > {section}")
            for i, (section, ownership, content) in enumerate(rows, 1)]


def build_evidence(matches: list[Match]) -> list[Evidence]:
    items = profile_evidence()
    quotes: dict[str, Evidence] = {}
    gaps = []
    for m in matches:
        if m.coverage is Coverage.NOT_COVERED:
            gaps.append(Evidence(f"G{len(gaps) + 1}", m.requirement, "",
                                 f"not covered ({m.kind.replace('_', '-')})"))
            continue
        for q in m.evidence:
            if q.text not in quotes:
                quotes[q.text] = Evidence(f"E{len(quotes) + 1}", q.text, q.ownership,
                                          f"{m.coverage.value}: {m.requirement}",
                                          f"{q.source} > {q.section}")
            elif m.requirement not in quotes[q.text].note:
                quotes[q.text].note += f"; {m.coverage.value}: {m.requirement}"
    return items + list(quotes.values()) + gaps


# ---------------------------------------------------------------- style

def load_style() -> tuple[str, str]:
    """(style text for the drafter, signature lines)."""
    if not STYLE_FILE.exists():
        return "Plain, concrete, about 250-300 words.", ""
    text = STYLE_FILE.read_text(encoding="utf-8")
    sig = re.search(r"^## Signature\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    signature = sig.group(1).strip() if sig else ""
    style = re.sub(r"^## Signature\n.*?(?=^## |\Z)", "", text, flags=re.S | re.M)
    return style.strip(), signature


# ---------------------------------------------------------------- drafting

DRAFT_SYSTEM = """You write a cover letter for a job candidate, in the first person, as the candidate.

The letter may only say about the candidate what the evidence shows. Each sentence is a separate item
with "cites": the ids of the evidence items it rests on.

- A sentence that says anything about the candidate (what they did, built, studied, know, use, are like,
  or are used to) cites at least one E or P item and does not go beyond it: no numbers, tools, results,
  scale, roles or praise that the cited text doesn't contain. Paraphrasing and translating are fine.
- ownership="team" means teammates did it: write "we" / "the team", never "I". ownership="mixed": "we",
  or "I" only for what the cited text itself says the candidate did.
- An item noted "partly" supports only what its own text shows.
- G items are requirements the candidate does NOT meet. Never imply experience with them. Name the one to
  three most relevant concrete technologies or domains among them plainly as not yet done, citing their G
  ids; the same sentence may bridge to related experience by also citing that E item. Never name a gap in
  a language, a soft skill or a personal trait: the knowledge base may simply not mention it, and the
  letter itself would contradict it. Leave those out.
- Sentences with no claim about the candidate (greeting, the analogy, what the role or employer does,
  wishes such as "I would like to...") cite nothing. The analogy must not carry a hidden claim about the
  candidate's experience.
- Items from different source files are different projects or CV sections. Never merge them into one
  project ("the solution", "there", "also") and say which project a claim is from when it changes.
- The example letters in the style guide show voice and structure only. Never take facts from them.

Choose the evidence that best answers the posting's main requirements and leave the rest out: at most
300 words in total. Fewer, sharper examples beat a complete list.
Write in the posting's language. The first paragraph is the greeting alone. Do not write the sign-off
("Med venlig hilsen") or the signature; they are added afterwards."""

LETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "paragraphs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sentences": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "text": {"type": "string"},
                                "cites": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["text", "cites"],
                            "additionalProperties": False,
                        },
                    }
                },
                "required": ["sentences"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["paragraphs"],
    "additionalProperties": False,
}


def _posting_block(posting: dict) -> str:
    contact = (posting.get("contact") or {}).get("name")
    lines = [f"title: {posting.get('title')}", f"company: {posting.get('company')}",
             f"language: {posting.get('language') or 'en'}", f"contact person: {contact or 'none named'}"]
    for name in ("responsibilities", "requirements", "nice_to_have"):
        if posting.get(name):
            lines.append(f"{name}:\n" + "\n".join(f"- {t}" for t in posting[name]))
    return "\n".join(lines)


def _evidence_block(evidence: list[Evidence]) -> str:
    parts = []
    for e in evidence:
        own = f' ownership="{e.ownership}"' if e.ownership else ""
        src = f' source="{e.source}"' if e.source else ""
        parts.append(f'<item id="{e.id}"{own}{src} note="{e.note}">\n{e.text}\n</item>')
    return "\n".join(parts)


def draft(posting: dict, evidence: list[Evidence], style: str, usage_log: list | None = None,
          previous: list[Sentence] | None = None) -> list[Sentence]:
    message = (f"<posting>\n{_posting_block(posting)}\n</posting>\n\n"
               f"<evidence>\n{_evidence_block(evidence)}\n</evidence>\n\n"
               f"<style_guide>\n{style}\n</style_guide>")
    if previous:
        flagged = [f"- paragraph {s.paragraph}: \"{s.text}\" -> {'; '.join(s.problems)}"
                   for s in previous if not s.ok]
        message += ("\n\n<previous_draft>\n" + json.dumps(_as_paragraphs(previous), ensure_ascii=False)
                    + "\n</previous_draft>\n\n<claim_check_problems>\n" + "\n".join(flagged)
                    + "\n</claim_check_problems>\n\nRevise the previous draft: rewrite each flagged "
                      "sentence so the evidence supports it, or drop it. Keep the other sentences as they are.")
    raw = structured(LETTER_MODEL, DRAFT_SYSTEM, message, LETTER_SCHEMA, "draft", usage_log)
    return [Sentence(p, s["text"].strip(), s["cites"])
            for p, para in enumerate(raw["paragraphs"]) for s in para["sentences"]]


def _as_paragraphs(sentences: list[Sentence]) -> dict:
    paras: dict[int, list] = {}
    for s in sentences:
        paras.setdefault(s.paragraph, []).append({"text": s.text, "cites": s.cites})
    return {"paragraphs": [{"sentences": v} for _, v in sorted(paras.items())]}


# ---------------------------------------------------------------- claim check

CHECK_SYSTEM = """You fact-check a cover letter sentence by sentence. You did not write it; be strict.

Each sentence comes with the evidence it cites, and only that evidence counts.

about_candidate: true if the sentence states or implies anything about the candidate: experience,
actions, education, skills, tools used, habits, traits, roles, results. False for the greeting, an
analogy, statements about the employer or the role, and wishes or intentions ("I would like to ...").

verdict (when about_candidate is false, use "supported"):
- supported: every detail about the candidate is shown by the cited evidence. Translation and
  paraphrase are fine.
- overstated: the core is shown, but the sentence adds something the evidence doesn't: scale, numbers,
  tools, results, certainty, or "I" for work the evidence attributes to the team (ownership="team").
- unsupported: the cited evidence doesn't show it, or nothing is cited.
Read each sentence after the previous one (given as context only, not to be judged): if the wording
links it to the previous sentence's project ("the solution", "there", "in the same project") but the
cited evidence comes from a different source, that is overstated.
A cited item marked "gap" is a requirement the candidate has NOT met; a sentence may only say the
candidate hasn't done it (or will learn it), never that they have.

problem: the exact words that go beyond the evidence; empty when supported."""

CHECK_SCHEMA = {
    "type": "object",
    "properties": {
        "checks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sentence_id": {"type": "integer"},
                    "about_candidate": {"type": "boolean"},
                    "verdict": {"type": "string", "enum": ["supported", "overstated", "unsupported"]},
                    "problem": {"type": "string"},
                },
                "required": ["sentence_id", "about_candidate", "verdict", "problem"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["checks"],
    "additionalProperties": False,
}

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")


def code_checks(sentences: list[Sentence], evidence: dict[str, Evidence]) -> None:
    for s in sentences:
        unknown = [c for c in s.cites if c not in evidence]
        if unknown:
            s.problems.append(f"cites unknown evidence {', '.join(unknown)}")
        cited_text = " ".join(evidence[c].text for c in s.cites if c in evidence)
        for number in _NUMBER.findall(s.text):
            if number not in cited_text:
                s.problems.append(f"number {number} is not in the cited evidence")


def claim_check(sentences: list[Sentence], evidence: dict[str, Evidence],
                usage_log: list | None = None) -> None:
    """Fill in about_candidate / verdict / problems on each sentence."""
    for s in sentences:
        s.problems = []
    code_checks(sentences, evidence)
    parts = []
    for i, s in enumerate(sentences, 1):
        cited = [evidence[c] for c in s.cites if c in evidence]
        ev = "\n".join(
            f'  <evidence id="{e.id}" ownership="{e.ownership or "-"}" source="{e.source or "-"}"'
            f'{" gap" if e.id.startswith("G") else ""}>{e.text}</evidence>' for e in cited) or "  (nothing cited)"
        prev = f"  <previous_sentence>{sentences[i - 2].text}</previous_sentence>\n" if i > 1 else ""
        parts.append(f'<sentence id="{i}">\n{prev}  <text>{s.text}</text>\n{ev}\n</sentence>')
    raw = structured(CHECK_MODEL, CHECK_SYSTEM, "\n\n".join(parts), CHECK_SCHEMA, "claim check", usage_log)
    by_id = {c["sentence_id"]: c for c in raw["checks"]}
    for i, s in enumerate(sentences, 1):
        c = by_id.get(i)
        if c is None:
            s.problems.append("claim check returned no verdict")
            continue
        s.about_candidate, s.verdict = c["about_candidate"], c["verdict"]
        if s.about_candidate and s.verdict != "supported":
            s.problems.append(f"{s.verdict}: {c['problem']}".rstrip(": "))


# ---------------------------------------------------------------- pipeline

def render(sentences: list[Sentence], language: str, signature: str) -> str:
    paras: dict[int, list[str]] = {}
    for s in sentences:
        paras.setdefault(s.paragraph, []).append(s.text)
    body = "\n\n".join(" ".join(v) for _, v in sorted(paras.items()))
    closing = "Med venlig hilsen" if language == "da" else "Kind regards"
    return f"{body}\n\n{closing}\n\n{signature}".rstrip() + "\n"


def draft_cover_letter(posting: dict, matches: list[Match] | None = None) -> dict:
    usage: list[dict] = []
    if matches is None:
        matches = match_posting(posting)
    evidence_list = build_evidence(matches)
    evidence = {e.id: e for e in evidence_list}
    style, signature = load_style()

    sentences = draft(posting, evidence_list, style, usage)
    claim_check(sentences, evidence, usage)
    revisions = 0
    while any(not s.ok for s in sentences) and revisions < MAX_REVISIONS:
        revisions += 1
        print(f"  revising: {sum(not s.ok for s in sentences)} sentence(s) failed the claim check",
              file=sys.stderr)
        sentences = draft(posting, evidence_list, style, usage, previous=sentences)
        claim_check(sentences, evidence, usage)

    return {
        "letter": render(sentences, posting.get("language") or "en", signature),
        "words": sum(len(s.text.split()) for s in sentences),
        "passed": all(s.ok for s in sentences),
        "revisions": revisions,
        "sentences": [asdict(s) for s in sentences],
        "evidence": [asdict(e) for e in evidence_list],
        "usage": usage,
    }


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    path = Path(sys.argv[1] if len(sys.argv) > 1 else "samples/expected/posting_02.json")
    posting = json.loads(path.read_text(encoding="utf-8"))
    result = draft_cover_letter(posting)

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"{path.stem}.md").write_text(result["letter"], encoding="utf-8")
    (OUT_DIR / f"{path.stem}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2),
                                               encoding="utf-8")
    print(result["letter"])
    print("-" * 60)
    for s in result["sentences"]:
        mark = "ok " if not s["problems"] else "!! "
        tag = "claim" if s["about_candidate"] else "     "
        print(f"{mark}{tag} [{', '.join(s['cites']) or '-'}] {s['text'][:90]}")
        for p in s["problems"]:
            print(f"        -> {p}")
    status = "PASSED" if result["passed"] else "FAILED"
    print(f"\nclaim check {status} after {result['revisions']} revision(s); {result['words']} words; "
          f"written to {OUT_DIR / path.stem}.md")
