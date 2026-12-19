-- schema_v463: реестр желаний клиентов.
--
-- Клиент просил то, чего у бизнеса не было: товара нет, нет цвета или
-- размера, дорого. Раньше такие просьбы терялись на словах «нет в наличии».
-- Разбор переписки (services/crm_promises) выписывает их сюда:
--   item        — что хотел, одинаково для похожих просьб («синее платье M»);
--   kind        — missing | variant | price | other;
--   want_price  — цена, за которую готов взять (для kind = price);
--   notify      — клиент сам попросил сообщить, когда появится: только таким
--                 владелец пишет (по нажатию), остальным — нет;
--   status      — open | done (сообщили, купил) | dropped.
CREATE TABLE IF NOT EXISTS crm_wishes (
    id           BIGSERIAL PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    contact_id   UUID NOT NULL REFERENCES unified_contacts(id) ON DELETE CASCADE,
    item         TEXT NOT NULL,
    kind         TEXT NOT NULL DEFAULT 'other' CHECK (kind IN ('missing', 'variant', 'price', 'other')),
    want_price   NUMERIC,
    notify       BOOLEAN NOT NULL DEFAULT FALSE,
    quote        TEXT,
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'done', 'dropped')),
    fingerprint  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, contact_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_crm_wishes_owner_item
    ON crm_wishes (owner_id, item) WHERE status = 'open';
