-- Rehearsal schema only. Do not load it into a production database.
CREATE TABLE channel_canary_attempts (
    owner_id BIGINT NOT NULL CHECK (owner_id > 0),
    request_id UUID NOT NULL,
    plan_id UUID NOT NULL,
    dialog_id BIGINT NOT NULL CHECK (dialog_id BETWEEN -1997852516352 AND -1000000000001),
    binding BYTEA NOT NULL CHECK (octet_length(binding)=32),
    attempt UUID NOT NULL,
    state TEXT NOT NULL CHECK (state IN (
        'dispatching', 'awaiting_read', 'unknown', 'match_held', 'verified'
    )),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(owner_id, request_id),
    UNIQUE(owner_id, plan_id)
);
CREATE UNIQUE INDEX channel_canary_one_unresolved_attempt
    ON channel_canary_attempts(dialog_id)
    WHERE state IN ('dispatching', 'awaiting_read', 'unknown', 'match_held');
