-- Посты Instagram агента Infragram (services/platform_instagram).
-- slug: seed:<имя> для девяти постов знакомства, gen:<код> для новых.
-- key — случайный код ссылки на карточку /ig/card/<key>.jpg.
-- status: pending → publishing (ставится ДО публикации) → published | failed |
-- uncertain (исход неясен: повтора нет, администратор получает тревогу).
CREATE TABLE IF NOT EXISTS platform_ig_posts (
    id            BIGSERIAL PRIMARY KEY,
    slug          TEXT NOT NULL UNIQUE,
    key           TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    caption       TEXT NOT NULL,
    position      INTEGER NOT NULL DEFAULT 0,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending', 'publishing', 'published', 'failed', 'uncertain')),
    media_id      TEXT,
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    published_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_platform_ig_posts_queue ON platform_ig_posts(status, position, id);
