-- Шаблоны принадлежат владельцу. В очередь попадает готовый текст,
-- поэтому редактирование/удаление шаблона не меняет запланированную рассылку.
CREATE TABLE IF NOT EXISTS instagram_templates (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    name TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 100),
    text_enc TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS instagram_templates_owner_name
    ON instagram_templates(owner_id, lower(name));
CREATE INDEX IF NOT EXISTS instagram_templates_owner_id
    ON instagram_templates(owner_id, id);
