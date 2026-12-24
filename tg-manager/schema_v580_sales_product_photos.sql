-- schema_v580: фото товара менеджера продаж, загруженное с устройства (services/sales_photos).
-- Файл хранится здесь, а не ссылкой: при ответе клиенту бот отправляет его в Telegram
-- сам, поэтому фото не нужно выкладывать в интернет.
CREATE TABLE IF NOT EXISTS bot_sales_product_photos (
    product_id  BIGINT PRIMARY KEY REFERENCES bot_sales_products(id) ON DELETE CASCADE,
    owner_id    BIGINT NOT NULL,
    mime        TEXT NOT NULL,
    data        BYTEA NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
