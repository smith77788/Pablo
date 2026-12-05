-- Persistent cooldown for an explicitly requested read-only Bot API probe.
-- A restart or a different plan must not bypass the same bot's hold.
CREATE TABLE IF NOT EXISTS channel_description_probe_budget (
    owner_id BIGINT NOT NULL REFERENCES platform_users(user_id) ON DELETE CASCADE,
    bot_id BIGINT NOT NULL,
    blocked_until TIMESTAMPTZ NOT NULL,
    PRIMARY KEY(owner_id, bot_id)
);
