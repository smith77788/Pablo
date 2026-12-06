-- Opt-in owner notifications for newly recorded fleet inbox messages.
ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS crm_inbound boolean NOT NULL DEFAULT false;
ALTER TABLE inbox_messages ADD COLUMN IF NOT EXISTS crm_inbound_alert_processed boolean NOT NULL DEFAULT false;

-- One bounded aggregate per opted-in owner, no message, peer or account data.
CREATE TABLE IF NOT EXISTS crm_inbound_alert_outbox (
    owner_id bigint PRIMARY KEY REFERENCES notification_settings(user_id) ON DELETE CASCADE
        CHECK (owner_id > 0),
    pending_count smallint NOT NULL DEFAULT 0 CHECK (pending_count BETWEEN 0 AND 100),
    pending_attempts smallint NOT NULL DEFAULT 0 CHECK (pending_attempts BETWEEN 0 AND 3),
    due_at timestamptz,
    last_claim_at timestamptz,
    claim_token uuid,
    claim_authorized boolean NOT NULL DEFAULT false,
    claim_count smallint NOT NULL DEFAULT 0 CHECK (claim_count BETWEEN 0 AND 100),
    claim_attempts smallint NOT NULL DEFAULT 0 CHECK (claim_attempts BETWEEN 0 AND 3),
    claim_expires_at timestamptz,
    CHECK ((pending_count = 0) = (due_at IS NULL)),
    CHECK ((claim_token IS NULL) = (claim_count = 0)),
    CHECK ((claim_token IS NULL) = (claim_expires_at IS NULL)),
    CHECK (NOT claim_authorized OR claim_token IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS crm_inbound_alert_due_idx
    ON crm_inbound_alert_outbox(due_at, owner_id) WHERE pending_count > 0;
