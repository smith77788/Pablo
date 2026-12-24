-- schema_v536: сайт из CRM (services/crm_site).
-- Одна страница-витрина на владельца: каталог бота-продавца и кнопка
-- «Написать в Telegram». Видна по адресу /p/<slug>, только пока владелец
-- сам её опубликовал (published).
CREATE TABLE IF NOT EXISTS crm_sites (
    owner_id      BIGINT PRIMARY KEY,
    slug          TEXT NOT NULL UNIQUE,
    published     BOOLEAN NOT NULL DEFAULT FALSE,
    published_at  TIMESTAMPTZ,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
