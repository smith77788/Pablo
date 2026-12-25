-- Менеджер в личке канала: куда отвечать клиенту, который написал в личку
-- канала продавца (Bot API 9.2: direct messages chat и его темы).
CREATE TABLE IF NOT EXISTS channel_dm_routes (
    bot_id       BIGINT NOT NULL,
    customer_id  BIGINT NOT NULL,
    dm_chat_id   BIGINT NOT NULL,
    topic_id     BIGINT NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (bot_id, customer_id)
);
