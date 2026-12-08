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
    -- The document's file name, not where it happens to be saved. Accession numbers replace it
    -- as identity once filings are fetched from SEC.
    document  text NOT NULL,
    -- Content hash plus pipeline and model version: unchanged means nothing to redo.
    fingerprint text NOT NULL,
    -- "sec": filed with the SEC. "private": a file the user added, never leaves this database.
    -- "web": a PDF published openly on the web.
    source    text NOT NULL DEFAULT 'sec',
    url       text NOT NULL DEFAULT '',
    UNIQUE (cik, document)
);
ALTER TABLE filing ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'sec';
ALTER TABLE filing ADD COLUMN IF NOT EXISTS url text NOT NULL DEFAULT '';
-- Widen the check only on databases that predate "web": altering locks the table.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid = 'filing'::regclass
                   AND conname = 'filing_source_check' AND pg_get_constraintdef(oid) LIKE '%web%') THEN
        ALTER TABLE filing DROP CONSTRAINT IF EXISTS filing_source_check;
        ALTER TABLE filing ADD CONSTRAINT filing_source_check CHECK (source IN ('sec', 'private', 'web'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS chunk (
    id        bigserial PRIMARY KEY,
    filing_id bigint NOT NULL REFERENCES filing ON DELETE CASCADE,
    cik       text NOT NULL,
    seq       int NOT NULL,
    section   text NOT NULL,
    kind      text NOT NULL,
    text      text NOT NULL,
    embedding public.vector(384),  -- NULL until computed; keyword search works meanwhile
    words     tsvector GENERATED ALWAYS AS (to_tsvector('english', section || ' ' || text)) STORED,
    UNIQUE (filing_id, seq)
);

ALTER TABLE chunk ALTER COLUMN embedding DROP NOT NULL;

-- No approximate vector index yet: a search reads one company's chunks and ranks them exactly,
-- which an index filtered after the fact cannot guarantee.
CREATE INDEX IF NOT EXISTS chunk_cik ON chunk (cik);
CREATE INDEX IF NOT EXISTS chunk_words ON chunk USING gin (words);

-- The graph. Companies, people and funds are all identified by their SEC CIK.
CREATE TABLE IF NOT EXISTS node (
    cik  text PRIMARY KEY,
    kind text NOT NULL CHECK (kind IN ('company', 'person', 'entity')),
    name text NOT NULL
);

CREATE TABLE IF NOT EXISTS edge (
    src      text NOT NULL REFERENCES node,
    dst      text NOT NULL REFERENCES node,
    relation text NOT NULL,
    title    text NOT NULL DEFAULT '',
    filed    date NOT NULL,  -- the latest filing that states this link
    url      text NOT NULL,
    PRIMARY KEY (src, dst, relation)
);
CREATE INDEX IF NOT EXISTS edge_dst ON edge (dst);

-- When each company topic was last checked at SEC, so nothing needs a daily job.
CREATE TABLE IF NOT EXISTS checked (
    cik   text NOT NULL,
    topic text NOT NULL,
    at    timestamptz NOT NULL,
    PRIMARY KEY (cik, topic)
);
