-- schema_v469: крупный клиент с первого сообщения (services/crm_big_lead).
-- Одно сообщение владельцу на клиента бота: отметка ставится до отправки.
CREATE TABLE IF NOT EXISTS crm_big_leads (
    owner_id    BIGINT NOT NULL,
    bot_id      BIGINT NOT NULL,
    chat_id     BIGINT NOT NULL,
    quote       TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (owner_id, bot_id, chat_id)
);
