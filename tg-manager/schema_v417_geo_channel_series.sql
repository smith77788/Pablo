-- Owner-approved, restart-safe creation series; one decision per wave.
CREATE TABLE IF NOT EXISTS geo_channel_series (
    owner_id      BIGINT NOT NULL,
    family        TEXT NOT NULL,
    anchor_id     INT NOT NULL REFERENCES global_presence_plans(id) ON DELETE CASCADE,
    revision      TEXT NOT NULL,
    waves         JSONB NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('active','held','stopped','done')),
    cursor        INT NOT NULL DEFAULT 0,
    current_op_id BIGINT,
    due_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    reason        TEXT,
    PRIMARY KEY (owner_id, family)
);

CREATE INDEX IF NOT EXISTS idx_geo_channel_series_due
    ON geo_channel_series(due_at, owner_id, family) WHERE status='active';
