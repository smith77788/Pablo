-- schema_v622: «Сеть магазинов» по городам Гео-сети (services/geo_shop_network.py).
-- geo_city_labels — как владелец называет город в текстах магазина: русское имя
-- (именительный) и, если правило склонения ошиблось, «в каком городе» (предложный).
-- Пусто — имя из словаря services/city_names_ru.py.
-- geo_shop_link_posts — публикации поста со ссылкой на бота города в уже созданном
-- канале Гео-сети: какая операция очереди публиковала в какой канал. По ней экран
-- сети показывает, где ссылка уже есть, а повторное нажатие не публикует второй пост.
CREATE TABLE IF NOT EXISTS geo_city_labels (
    owner_id    BIGINT NOT NULL,
    city_slug   TEXT NOT NULL,
    nom         TEXT NOT NULL,
    prep        TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, city_slug)
);
CREATE TABLE IF NOT EXISTS geo_shop_link_posts (
    id          BIGSERIAL PRIMARY KEY,
    owner_id    BIGINT NOT NULL,
    channel_id  BIGINT NOT NULL,
    city_slug   TEXT NOT NULL,
    op_id       BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, op_id)
);
CREATE INDEX IF NOT EXISTS idx_geo_shop_link_posts_channel
    ON geo_shop_link_posts(owner_id, channel_id, created_at DESC);
