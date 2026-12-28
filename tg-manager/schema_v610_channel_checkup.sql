-- Разбор открытого канала по @имени: первая польза новому пользователю.
--
-- ЗАЧЕМ. Чтобы увидеть, что умеет виртуальный администратор, нужно было
-- подключить аккаунт, импортировать каналы и дождаться настройки. Теперь человек
-- присылает @канал и сразу получает разбор и готовые посты. Здесь лежит готовый
-- разбор (повторный запрос и ссылка «поделиться» не тратят ИИ заново) и просьба
-- «веди канал сам», которую администратор выполняет, как только канал появится
-- среди каналов владельца.
-- Только CREATE ... IF NOT EXISTS, идемпотентно (governance: миграции не переигрываются).

CREATE TABLE IF NOT EXISTS channel_checkups (
    id              BIGSERIAL   PRIMARY KEY,
    token           TEXT        NOT NULL UNIQUE,      -- для ссылки «поделиться»
    user_id         BIGINT      NOT NULL,
    username        TEXT        NOT NULL,             -- без @, в нижнем регистре
    report          JSONB       NOT NULL,             -- что показать человеку
    snapshot        JSONB       NOT NULL,             -- из чего писать посты
    posts           JSONB       NOT NULL DEFAULT '[]'::jsonb,
    posts_status    TEXT        NOT NULL DEFAULT 'pending'
                    CHECK (posts_status IN ('pending', 'ready', 'none', 'failed')),
    attempts        SMALLINT    NOT NULL DEFAULT 0,
    next_try_at     TIMESTAMPTZ,
    wants_admin_at  TIMESTAMPTZ,                      -- попросил вести канал
    import_asked_at TIMESTAMPTZ,                      -- когда искали канал в аккаунтах
    installed_at    TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_channel_checkups_user
    ON channel_checkups(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_channel_checkups_waiting
    ON channel_checkups(wants_admin_at) WHERE wants_admin_at IS NOT NULL AND installed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_channel_checkups_pending
    ON channel_checkups(next_try_at) WHERE posts_status = 'pending';
-- Для уборки старых разборов (services/db_maintenance.py).
CREATE INDEX IF NOT EXISTS idx_channel_checkups_created
    ON channel_checkups(created_at);
