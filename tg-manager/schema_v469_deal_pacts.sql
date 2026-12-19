-- schema_v469: договорённости (services/deal_pacts) — сделка из фразы в чате,
-- подтверждённая владельцем и (по его нажатию) клиентом.
CREATE TABLE IF NOT EXISTS deal_pacts (
    id                  BIGSERIAL PRIMARY KEY,
    owner_id            BIGINT NOT NULL,
    contact_id          UUID   NOT NULL REFERENCES unified_contacts(id) ON DELETE CASCADE,
    peer_user_id        BIGINT,
    source              TEXT   NOT NULL DEFAULT 'vault' CHECK (source IN ('bot', 'relay', 'vault', 'manual')),
    quote               TEXT   NOT NULL,
    quote_at            TIMESTAMPTZ,
    who                 TEXT   NOT NULL DEFAULT 'client' CHECK (who IN ('us', 'client')),
    qty                 INT,
    unit_cents          BIGINT,
    total_cents         BIGINT,
    currency            TEXT,
    due_date            DATE,
    status              TEXT   NOT NULL DEFAULT 'proposed'
                        CHECK (status IN ('proposed', 'confirmed', 'sent', 'agreed', 'declined', 'dismissed')),
    token               TEXT   NOT NULL UNIQUE,
    fingerprint         TEXT   NOT NULL,
    sent_bot_id         BIGINT,
    owner_confirmed_at  TIMESTAMPTZ,
    sent_at             TIMESTAMPTZ,
    client_confirmed_at TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (owner_id, contact_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS deal_pacts_contact ON deal_pacts (owner_id, contact_id);
