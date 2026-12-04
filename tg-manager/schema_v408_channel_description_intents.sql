-- Local configuration intents are not observations and are never read by
-- the legacy Telegram worker. The plan and stage receipts stay owner-scoped.
CREATE TABLE IF NOT EXISTS channel_description_intents (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    channel_id BIGINT NOT NULL,
    desired TEXT NOT NULL CHECK (char_length(desired) <= 255),
    version BIGINT NOT NULL CHECK (version > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, channel_id)
);
CREATE TABLE IF NOT EXISTS channel_description_plans (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    id UUID NOT NULL,
    desired TEXT NOT NULL CHECK (char_length(desired) <= 255),
    targets JSONB NOT NULL,
    canary_id BIGINT NOT NULL,
    valid_until TIMESTAMPTZ NOT NULL,
    canary_receipt JSONB,
    remaining_receipt JSONB,
    PRIMARY KEY (owner_id, id)
);
