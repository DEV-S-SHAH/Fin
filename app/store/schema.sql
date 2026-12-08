CREATE TABLE IF NOT EXISTS company (
    cik    text PRIMARY KEY CHECK (cik ~ '^[0-9]{10}$'),
    ticker text NOT NULL,
    name   text NOT NULL
);

CREATE TABLE IF NOT EXISTS filing (
    id        bigserial PRIMARY KEY,
    cik       text NOT NULL REFERENCES company,
    form      text NOT NULL,
    filed     date NOT NULL,
    path      text NOT NULL UNIQUE,
    -- Content hash plus pipeline and model version: unchanged means nothing to redo.
    version   text NOT NULL
);

CREATE TABLE IF NOT EXISTS chunk (
    id        bigserial PRIMARY KEY,
    filing_id bigint NOT NULL REFERENCES filing ON DELETE CASCADE,
    cik       text NOT NULL,
    seq       int NOT NULL,
    section   text NOT NULL,
    kind      text NOT NULL,
    text      text NOT NULL,
    embedding public.vector(384) NOT NULL,
    words     tsvector GENERATED ALWAYS AS (to_tsvector('english', section || ' ' || text)) STORED,
    UNIQUE (filing_id, seq)
);

-- No approximate vector index yet: a search reads one company's chunks and ranks them exactly,
-- which an index filtered after the fact cannot guarantee.
CREATE INDEX IF NOT EXISTS chunk_cik ON chunk (cik);
CREATE INDEX IF NOT EXISTS chunk_words ON chunk USING gin (words);
