"""Load knowledge/ into Postgres: one row per heading section, with an embedding.

Usage:  python -m app.ingest

Every run replaces the whole table, so the database always mirrors the files.
The corpus is small, so this takes a few seconds.

Ownership comes from the file's front matter:

    ---
    ownership: mixed
    ---

and can be overridden for a section (and its subsections) by a line
`ownership: <value>` directly under that section's heading.
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from fastembed import TextEmbedding
from pgvector.psycopg import register_vector
from tokenizers import Tokenizer

KNOWLEDGE_DIR = Path(__file__).resolve().parent.parent / "knowledge"
SKIP_FILES = {"README.md", "style.md"}  # index and writing style: not evidence
EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # local, 384 dimensions
OWNERSHIP_VALUES = {"own", "mixed", "team"}

HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
OWNERSHIP_LINE = re.compile(r"^ownership:\s*(\S+)\s*$", re.IGNORECASE)


@dataclass
class Chunk:
    source: str     # path relative to knowledge/, e.g. "projects/example.md"
    section: str    # heading path, e.g. "Example project > Evidence > CI/CD"
    ownership: str
    content: str


def read_front_matter(text: str, source: str) -> tuple[dict[str, str], str]:
    """Split simple `key: value` front matter from the body."""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        sys.exit(f"{source}: front matter is not closed with ---")
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip()
    return meta, text[end + len("\n---\n"):]


def check_ownership(value: str, source: str) -> str:
    value = value.lower()
    if value not in OWNERSHIP_VALUES:
        sys.exit(f"{source}: ownership '{value}' is not one of {sorted(OWNERSHIP_VALUES)}")
    return value


def split_file(path: Path) -> list[Chunk]:
    source = path.relative_to(KNOWLEDGE_DIR).as_posix()
    meta, body = read_front_matter(path.read_text(encoding="utf-8"), source)
    if "ownership" not in meta:
        sys.exit(f"{source}: missing 'ownership' in front matter")
    default_ownership = check_ownership(meta["ownership"], source)

    chunks: list[Chunk] = []
    # Open headings: (level, title, ownership override or None)
    stack: list[tuple[int, str, str | None]] = []
    lines: list[str] = []
    in_fence = False

    def current_ownership() -> str:
        for _, _, override in reversed(stack):
            if override:
                return override
        return default_ownership

    def flush() -> None:
        content = "\n".join(lines).strip()
        lines.clear()
        if content:
            section = " > ".join(title for _, title, _ in stack) or source
            chunks.append(Chunk(source, section, current_ownership(), content))

    for line in body.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        match = None if in_fence else HEADING.match(line)
        if match:
            flush()
            level = len(match.group(1))
            stack = [entry for entry in stack if entry[0] < level]
            stack.append((level, match.group(2), None))
            continue
        override = None if in_fence else OWNERSHIP_LINE.match(line)
        if override and stack and not lines:
            level, title, _ = stack[-1]
            stack[-1] = (level, title, check_ownership(override.group(1), source))
            continue
        lines.append(line)
    flush()
    return chunks


def embed_text(chunk: Chunk) -> str:
    # The heading path goes into the embedded text so a short section
    # ("Gap", "Interview angle") still carries which project it belongs to.
    return f"{chunk.section}\n\n{chunk.content}"


def split_long(chunk: Chunk, count_tokens, max_tokens: int) -> list[Chunk]:
    """Split a section the model would truncate into parts of at most max_tokens.

    Cuts only between paragraphs or top-level list items, never inside one.
    Each part keeps the section heading and ownership.
    """
    if count_tokens(embed_text(chunk)) <= max_tokens:
        return [chunk]

    blocks = re.split(r"\n\s*\n|\n(?=- )", chunk.content)
    parts: list[str] = []
    current = ""
    for block in blocks:
        joined = f"{current}{'\n' if block.startswith('- ') else '\n\n'}{block}" if current else block
        # Measure with a placeholder label so the real " (part i/n)" still fits.
        probe = Chunk(chunk.source, f"{chunk.section} (part 99/99)", chunk.ownership, joined)
        if current and count_tokens(embed_text(probe)) > max_tokens:
            parts.append(current)
            current = block
        else:
            current = joined
    parts.append(current)

    result = []
    for i, text in enumerate(parts, 1):
        part = Chunk(chunk.source, f"{chunk.section} (part {i}/{len(parts)})", chunk.ownership, text)
        if count_tokens(embed_text(part)) > max_tokens:
            print(f"warning: {part.source} > {part.section} is still over {max_tokens} "
                  "tokens (one paragraph is too long); its end will not be searchable")
        result.append(part)
    return result


def load_chunks(model: TextEmbedding) -> tuple[list[Chunk], int]:
    """All chunks from knowledge/, each sized to fit the model's input limit.

    Returns (chunks, the model's limit in tokens).
    """
    files = sorted(p for p in KNOWLEDGE_DIR.rglob("*.md") if p.name not in SKIP_FILES)
    if not files:
        sys.exit(f"No markdown files found in {KNOWLEDGE_DIR}")

    # The model's tokenizer truncates at the model's real input limit; read the
    # limit from it rather than assuming one (it differs per model: 128-8192).
    model_tokenizer = model.model.tokenizer
    if not model_tokenizer.truncation:
        sys.exit("The model's tokenizer has no truncation limit; cannot size chunks")
    max_tokens = model_tokenizer.truncation["max_length"]
    # A copy with truncation off, so lengths are reported honestly.
    counter = Tokenizer.from_str(model_tokenizer.to_str())
    counter.no_truncation()

    def count_tokens(text: str) -> int:
        return len(counter.encode(text).ids)

    chunks = [
        part
        for path in files
        for chunk in split_file(path)
        for part in split_long(chunk, count_tokens, max_tokens)
    ]
    return chunks, max_tokens


def database_url() -> str:
    if url := os.environ.get("DATABASE_URL"):
        return url
    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        sys.exit("Set POSTGRES_PASSWORD (or DATABASE_URL) in .env")
    port = os.environ.get("POSTGRES_PORT", "5433")  # same default as docker-compose.yml
    return f"postgresql://inboxpilot:{password}@127.0.0.1:{port}/inboxpilot"


def main() -> None:
    load_dotenv()

    model = TextEmbedding(EMBED_MODEL)
    chunks, max_tokens = load_chunks(model)
    files = {c.source for c in chunks}
    print(f"model {EMBED_MODEL}: input limit {max_tokens} tokens")
    embeddings = list(model.embed([embed_text(c) for c in chunks]))

    with psycopg.connect(database_url()) as conn:
        register_vector(conn)
        table_dim = conn.execute(
            "SELECT atttypmod FROM pg_attribute "
            "WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"
        ).fetchone()[0]
        if table_dim != len(embeddings[0]):
            sys.exit(
                f"{EMBED_MODEL} returns {len(embeddings[0])} dimensions, "
                f"but chunks.embedding is vector({table_dim})"
            )

        with conn.transaction():
            conn.execute("TRUNCATE chunks RESTART IDENTITY")
            with conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO chunks (source, section, ownership, content, embedding) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    [
                        (c.source, c.section, c.ownership, c.content, emb)
                        for c, emb in zip(chunks, embeddings)
                    ],
                )

    per_file: dict[str, int] = {}
    for c in chunks:
        per_file[c.source] = per_file.get(c.source, 0) + 1
    for source, count in per_file.items():
        print(f"{count:3d}  {source}")
    print(f"{len(chunks):3d}  chunks from {len(files)} files")


if __name__ == "__main__":
    main()
