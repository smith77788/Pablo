-- Расход агента Infragram на рекламу (services/ad_budget).
-- Строка — одна трата, записанная ДО вызова рекламного API (reserved), затем
-- confirmed или released. Лимит месяца считается по reserved + confirmed:
-- сбой посреди траты не даёт превысить лимит, который задал владелец.
CREATE TABLE IF NOT EXISTS platform_ad_spend (
    id          BIGSERIAL PRIMARY KEY,
    channel     TEXT NOT NULL,
    amount_usd  NUMERIC(10,2) NOT NULL CHECK (amount_usd > 0),
    status      TEXT NOT NULL DEFAULT 'reserved'
                CHECK (status IN ('reserved', 'confirmed', 'released')),
    note        TEXT NOT NULL DEFAULT '',
    month       DATE NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_platform_ad_spend_month ON platform_ad_spend(month, status);
