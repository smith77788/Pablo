-- schema_v545: магазин внутри Infragram (services/sales_shop).
--
-- Продавцу не нужен свой бот: витрина открывается в главном боте по ссылке
-- s-<token>. Товары приходят из его канала и дальше следуют за каналом сами.
CREATE TABLE IF NOT EXISTS sales_shops (
    persona_id   BIGINT PRIMARY KEY REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    token        TEXT NOT NULL UNIQUE,
    title        TEXT NOT NULL,
    channel      TEXT NOT NULL DEFAULT '',
    -- Ссылка на магазин найдена в самом канале: выложить её мог только его хозяин.
    channel_ok   BOOLEAN NOT NULL DEFAULT FALSE,
    opens        INTEGER NOT NULL DEFAULT 0,
    next_sync_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sales_shops_sync ON sales_shops (next_sync_at) WHERE channel <> '';

-- Уведомление человеку → клиент магазина: ответ на это сообщение уходит клиенту.
-- relay_sessions для этого не годится: она держится за managed_bots.
CREATE TABLE IF NOT EXISTS sales_shop_notes (
    person_id        BIGINT NOT NULL,
    message_id       BIGINT NOT NULL,
    bot_id           BIGINT NOT NULL,
    customer_chat_id BIGINT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, message_id)
);
