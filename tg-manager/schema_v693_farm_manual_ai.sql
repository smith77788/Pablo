-- Manual public suggestions: one consumed receipt per owner/UTC day; global cap
-- serialized before external access in a dedicated transaction. No draft content.
CREATE TABLE IF NOT EXISTS farm_manual_ai_claims (
    owner_id BIGINT NOT NULL CHECK (owner_id > 0),
    request_id TEXT NOT NULL CHECK (request_id ~ '^[a-f0-9]{32}$'),
    day DATE NOT NULL,
    PRIMARY KEY (owner_id, request_id),
    UNIQUE (owner_id, day)
);
CREATE INDEX IF NOT EXISTS idx_farm_manual_ai_claims_day ON farm_manual_ai_claims(day);
