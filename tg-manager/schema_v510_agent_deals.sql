-- schema_v510: посредник сделки для ИИ-агентов покупателей (services/deal_mediator).
--
-- Агент покупателя (любой ИИ-помощник человека) сам приходит на открытый адрес
-- точки, получает прайс с печатью и предлагает сделку через посредника, а не
-- торгуется с продавцом. Посредник заранее выбирает и запечатывает цену в
-- пределах [минимум владельца, прайс]; максимум агента на цену не влияет.
-- Ничего не уходит владельцу, пока сам человек не откроет ссылку в Telegram.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS agent_deals_enabled BOOLEAN NOT NULL DEFAULT FALSE;

CREATE TABLE IF NOT EXISTS agent_deal_offers (
    id           BIGSERIAL PRIMARY KEY,
    token        TEXT   NOT NULL UNIQUE,
    owner_id     BIGINT NOT NULL,
    bot_id       BIGINT NOT NULL,
    product_id   BIGINT NOT NULL,
    qty          INTEGER NOT NULL CHECK (qty BETWEEN 1 AND 1000),
    list_cents   BIGINT NOT NULL,
    sealed_cents BIGINT NOT NULL,
    seal_salt    TEXT   NOT NULL,
    seal_hash    TEXT   NOT NULL,
    currency     TEXT   NOT NULL DEFAULT 'USD',
    -- Ключ агента: хеш адреса с солью сервера. Сам адрес не храним.
    caller       TEXT   NOT NULL,
    status       TEXT   NOT NULL DEFAULT 'sealed'
                 CHECK (status IN ('sealed', 'matched', 'missed', 'claimed', 'expired')),
    chat_id      BIGINT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at   TIMESTAMPTZ,
    claimed_at   TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS agent_deal_offers_caller
    ON agent_deal_offers (bot_id, caller, product_id, created_at DESC);
CREATE INDEX IF NOT EXISTS agent_deal_offers_owner
    ON agent_deal_offers (owner_id, created_at DESC);
