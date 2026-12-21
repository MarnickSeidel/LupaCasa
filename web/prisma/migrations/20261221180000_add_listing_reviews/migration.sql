-- LLM listing review (scraper/listing_review): the agent proposes, a human approves.
-- excluded_from_deals hides a listing from opportunities and from comparable pools
-- without deleting it. Constant default: no table rewrite on Postgres 11+.
ALTER TABLE listings ADD COLUMN IF NOT EXISTS excluded_from_deals BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS listing_reviews (
  id                   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  listing_id           UUID NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
  external_id          TEXT NOT NULL,
  city                 TEXT,
  run_id               TEXT,
  model                TEXT NOT NULL,
  verdict              VARCHAR(10) NOT NULL,          -- ok | suspect | exclude
  reason               VARCHAR(40) NOT NULL,          -- fixed list, see listing_review/schema.py
  evidence             TEXT,                          -- quote from the listing, verified to exist
  explanation          TEXT,
  suggested_changes    JSONB,                         -- e.g. {"area_built_m2": 85}
  signals              JSONB,                         -- deterministic checks the agent saw
  input_snapshot       JSONB,                         -- listing fields the agent saw (audit + eval export)
  source_fingerprint   TEXT,                          -- listing version that was reviewed
  deal_score_at_review DOUBLE PRECISION,
  status               VARCHAR(12) NOT NULL DEFAULT 'pending', -- pending | approved | rejected | no_action | superseded
  input_tokens         INTEGER,
  output_tokens        INTEGER,
  created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
  decided_at           TIMESTAMPTZ,
  decided_by           TEXT
);

CREATE INDEX IF NOT EXISTS listing_reviews_status_idx ON listing_reviews (status);
CREATE INDEX IF NOT EXISTS listing_reviews_listing_id_created_at_idx ON listing_reviews (listing_id, created_at);

-- Same policy as the other tables: no PostgREST access; the owner role bypasses RLS.
ALTER TABLE listing_reviews ENABLE ROW LEVEL SECURITY;
