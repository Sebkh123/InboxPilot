"""Find evidence in the knowledge base for a posting's requirements.

The embedding model is English-only, so requirements from a non-English posting
are translated to English first: all of a posting's lines in one Haiku call.
The original text is kept next to the query, for quoting in cover letters.

Usage (database running and ingested):
    python -m app.retrieve samples/expected/posting_02.json
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from functools import cache

import psycopg
from anthropic import Anthropic
from dotenv import load_dotenv
from fastembed import TextEmbedding
from pgvector.psycopg import register_vector
from pydantic import BaseModel

from app.ingest import EMBED_MODEL, database_url

TRANSLATE_MODEL = "claude-haiku-5-5"  # short lines, simple task

TRANSLATE_SYSTEM = """You translate job requirement lines to English.
The input is a JSON array of lines. Return exactly one English line per input
line, in the same order, without numbering.
Keep product names, technologies and acronyms unchanged (Azure DevOps, Entra ID, CI/CD, KQL).
Translate meaning, not word by word; keep each line about as short as the original."""


class _Translation(BaseModel):
    english: list[str]


@dataclass
class Hit:
    source: str
    section: str
    ownership: str
    content: str
    score: float  # cosine similarity, 1.0 = identical direction


@dataclass
class Evidence:
    requirement: str  # original text, as written in the posting
    query: str        # what was embedded (English)
    hits: list[Hit]


@cache
def _client() -> Anthropic:
    load_dotenv()
    return Anthropic()


@cache
def _embedder() -> TextEmbedding:
    return TextEmbedding(EMBED_MODEL)


def translate_to_english(lines: list[str]) -> list[str]:
    """Translate lines to English in one call. Raises if the count doesn't match."""
    if not lines:
        return []
    response = _client().messages.parse(
        model=TRANSLATE_MODEL,
        max_tokens=4000,  # thinking counts toward this
        system=TRANSLATE_SYSTEM,
        messages=[{"role": "user", "content": json.dumps(lines, ensure_ascii=False)}],
        output_format=_Translation,
    )
    if response.stop_reason in ("max_tokens", "refusal"):
        raise RuntimeError(f"Translation stopped early: {response.stop_reason}")
    # Safety net: numbering would end up in the embedded query and in quotes.
    english = [re.sub(r"^\s*\d+[.)]\s+", "", line) for line in response.parsed_output.english]
    if len(english) != len(lines):
        raise RuntimeError(f"Asked to translate {len(lines)} lines, got {len(english)}")
    return english


def embed_queries(queries: list[str]):
    return list(_embedder().embed(queries))


def search(conn: psycopg.Connection, query_embedding, k: int = 5,
           ownership: set[str] | None = None) -> list[Hit]:
    """Top-k chunks by cosine similarity, optionally only some ownership values."""
    where = "WHERE ownership = ANY(%(own)s)" if ownership else ""
    rows = conn.execute(
        f"""SELECT source, section, ownership, content, 1 - (embedding <=> %(q)s) AS score
            FROM chunks {where}
            ORDER BY embedding <=> %(q)s
            LIMIT %(k)s""",
        {"q": query_embedding, "k": k, "own": list(ownership or [])},
    ).fetchall()
    return [Hit(*row) for row in rows]


def find_evidence(requirements: list[str], language: str | None, k: int = 5,
                  ownership: set[str] | None = None) -> list[Evidence]:
    """Search the knowledge base for each requirement of one posting."""
    load_dotenv()  # database_url() needs .env even when nothing is translated
    queries = requirements if language in (None, "en") else translate_to_english(requirements)
    embeddings = embed_queries(queries)
    with psycopg.connect(database_url()) as conn:
        register_vector(conn)
        return [
            Evidence(req, query, search(conn, emb, k, ownership))
            for req, query, emb in zip(requirements, queries, embeddings)
        ]


if __name__ == "__main__":
    load_dotenv()
    sys.stdout.reconfigure(encoding="utf-8")
    path = sys.argv[1] if len(sys.argv) > 1 else "samples/expected/posting_02.json"
    with open(path, encoding="utf-8") as f:
        posting = json.load(f)
    lines = (posting.get("requirements") or []) + (posting.get("nice_to_have") or [])
    for ev in find_evidence(lines, posting.get("language"), k=3):
        print(f"\n{ev.requirement}" + (f"\n  -> {ev.query}" if ev.query != ev.requirement else ""))
        for h in ev.hits:
            print(f"  {h.score:.3f} [{h.ownership}] {h.source} > {h.section.split(' > ', 1)[-1]}")
