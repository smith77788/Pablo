-- Явно выбранные владельцем ссылки из Фермы в разделе каналов.
-- Не создают managed_channels, не меняют права или обработку Фермой.
CREATE TABLE IF NOT EXISTS farm_catalogue_bookmarks (
    owner_id BIGINT NOT NULL,
    resource_id BIGINT NOT NULL REFERENCES farm_resources(id) ON DELETE CASCADE,
    pinned_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, resource_id)
);
CREATE INDEX IF NOT EXISTS idx_farm_catalogue_bookmarks_owner_order
    ON farm_catalogue_bookmarks (owner_id, pinned_at DESC, resource_id DESC);
