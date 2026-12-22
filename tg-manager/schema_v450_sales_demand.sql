-- schema_v450: карта несостоявшегося спроса бота-продавца.
--
-- Клиент спросил то, чего нет в прайсе («а есть овсяный раф?»). Раньше этот
-- спрос терялся: магазин видит только купленное. Здесь каждая такая просьба
-- записывается (services/sales_demand.py), владелец видит, чего у него просят,
-- сколько людей и за какую цену. Клиент, который сам написал «сообщите»,
-- получает одно сообщение, когда товар появится в прайсе.
CREATE TABLE IF NOT EXISTS bot_sales_demand (
    id            BIGSERIAL PRIMARY KEY,
    owner_id      BIGINT NOT NULL,
    persona_id    BIGINT NOT NULL REFERENCES bot_sales_personas(id) ON DELETE CASCADE,
    bot_id        BIGINT NOT NULL,
    chat_id       BIGINT NOT NULL,
    phrase        TEXT NOT NULL,
    norm          TEXT NOT NULL,
    price_cents   BIGINT,
    wants_notify  BOOLEAN NOT NULL DEFAULT FALSE,
    notified_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bsdemand_owner ON bot_sales_demand (owner_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bsdemand_chat ON bot_sales_demand (bot_id, chat_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_bsdemand_wait ON bot_sales_demand (persona_id)
    WHERE wants_notify AND notified_at IS NULL;
