-- schema_v492: ссылка «Проверить» под карточкой «Держу слово» (services/crm_inline).
-- Случайный токен вместо id владельца: по ссылке видна только его репутация.
CREATE TABLE IF NOT EXISTS pact_word_links (
    owner_id   BIGINT PRIMARY KEY,
    token      TEXT NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
