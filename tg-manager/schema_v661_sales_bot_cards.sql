-- schema_v661: живая карточка товара и в личке бота-продавца (services/sales_showcase).
-- Карточка, которую бот прислал клиенту по ссылке на товар, правится сама,
-- когда меняются цена, остаток или товар снят с продажи. Хранится последняя
-- карточка товара в каждом чате.
CREATE TABLE IF NOT EXISTS sales_bot_cards (
    bot_id      BIGINT NOT NULL,
    chat_id     BIGINT NOT NULL,
    message_id  BIGINT NOT NULL,
    product_id  BIGINT NOT NULL REFERENCES bot_sales_products(id) ON DELETE CASCADE,
    shown       TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (bot_id, chat_id, message_id)
);
CREATE INDEX IF NOT EXISTS sales_bot_cards_product ON sales_bot_cards (product_id);
