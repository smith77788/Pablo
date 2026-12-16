-- Only Telegram message coordinates for verified join and leave notices.
CREATE TABLE IF NOT EXISTS guard_service_messages (
    chat_id BIGINT NOT NULL,
    message_id BIGINT NOT NULL CHECK (message_id > 0),
    sent_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS guard_service_messages_chat_time_idx
    ON guard_service_messages (chat_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS guard_service_messages_expiry_idx
    ON guard_service_messages (sent_at);
