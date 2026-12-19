-- schema_v480: «Тайная цена» в боте-продавце (services/blind_price).
-- Включается владельцем на персоне; минимум — цена минус макс. скидка персоны.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS blind_price_enabled BOOLEAN NOT NULL DEFAULT FALSE;

-- Попытки клиентов. bid_cents хранится только при совпадении (это итоговая
-- цена сделки); цена клиента при несовпадении не хранится нигде.
CREATE TABLE IF NOT EXISTS blind_price_bids (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    bot_id      BIGINT NOT NULL,
    chat_id     BIGINT NOT NULL,
    product_id  BIGINT NOT NULL,
    status      TEXT   NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'matched', 'missed')),
    bid_cents   BIGINT,
    price_cents BIGINT,
    currency    TEXT   NOT NULL DEFAULT 'USD',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS blind_price_bids_chat
    ON blind_price_bids (bot_id, chat_id, created_at DESC);
CREATE INDEX IF NOT EXISTS blind_price_bids_owner
    ON blind_price_bids (owner_id, product_id, created_at);
