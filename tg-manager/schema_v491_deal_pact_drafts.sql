-- schema_v491: договорённость, отправленная через @бот в любом чате
-- (services/crm_inline). Черновик держит условия для кнопок «Верно / Не так»;
-- нажатие клиента превращает его в deal_pacts со статусом agreed.
CREATE TABLE IF NOT EXISTS deal_pact_drafts (
    token        TEXT PRIMARY KEY,
    owner_id     BIGINT NOT NULL,
    item         TEXT,
    qty          INT,
    unit_cents   BIGINT,
    total_cents  BIGINT,
    currency     TEXT,
    due_date     DATE,
    quote        TEXT,
    answer       TEXT CHECK (answer IN ('y', 'n')),
    used_at      TIMESTAMPTZ,
    used_by      BIGINT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS deal_pact_drafts_owner_open ON deal_pact_drafts (owner_id, created_at)
    WHERE used_at IS NULL;
