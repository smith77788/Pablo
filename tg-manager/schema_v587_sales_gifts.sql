-- Подарок без адреса: покупатель платит, получатель сам указывает адрес и время.
CREATE TABLE IF NOT EXISTS sales_gift_claims (
    token        TEXT PRIMARY KEY,
    order_id     BIGINT NOT NULL REFERENCES bot_sales_orders(id) ON DELETE CASCADE,
    bot_id       BIGINT NOT NULL,
    recipient_id BIGINT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    claimed_at   TIMESTAMPTZ,
    done_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_sales_gift_waiting
    ON sales_gift_claims(bot_id, recipient_id) WHERE claimed_at IS NOT NULL AND done_at IS NULL;
