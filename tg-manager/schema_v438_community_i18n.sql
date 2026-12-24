-- Community Builder: языки сообществ и разделов (services/community_i18n,
-- services/community_translate).
--
-- Язык сообщества и язык раздела хранятся в самой конфигурации
-- (cb_communities.config.lang, sections[].lang) — отдельных колонок не нужно.
-- Здесь только кеш перевода: единица перевода (общие тексты или раздел) по
-- отпечатку содержимого и языку. Повторный перевод того же шаблона на тот же
-- язык не тратит модель, а повтор после частичного сбоя переводит только то,
-- что не перевелось. Кеш — ускорение, а не правда: потеря строки стоит лишь
-- повторного вызова модели.
--
-- Только CREATE ... IF NOT EXISTS, идемпотентно.

CREATE TABLE IF NOT EXISTS cb_translations (
    key         TEXT PRIMARY KEY,
    lang        TEXT NOT NULL,
    payload     JSONB NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_cb_translations_created ON cb_translations(created_at);

