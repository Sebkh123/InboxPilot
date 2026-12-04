CREATE EXTENSION IF NOT EXISTS vector;

-- One row per heading section of a file in knowledge/.
-- ownership: own   = I did this myself
--            mixed = shared work, I contributed throughout
--            team  = done by teammates; fine as "we", never as "I"
-- vector(384) matches BAAI/bge-small-en-v1.5 in app/ingest.py.
CREATE TABLE IF NOT EXISTS chunks (
    id        bigserial PRIMARY KEY,
    source    text NOT NULL,
    section   text NOT NULL,
    ownership text NOT NULL CHECK (ownership IN ('own', 'mixed', 'team')),
    content   text NOT NULL,
    embedding vector(384) NOT NULL
);

CREATE INDEX IF NOT EXISTS chunks_embedding_idx
    ON chunks USING hnsw (embedding vector_cosine_ops);
