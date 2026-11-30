-- Сегмент хранит фильтры, а не список людей: состав проверяется при открытии.
CREATE TABLE IF NOT EXISTS instagram_contact_segments (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    name TEXT NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
    filters JSONB NOT NULL CHECK (jsonb_typeof(filters) = 'object'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, id)
);
CREATE UNIQUE INDEX IF NOT EXISTS instagram_contact_segments_owner_name
    ON instagram_contact_segments(owner_id, lower(name));
