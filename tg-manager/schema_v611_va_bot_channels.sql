-- Канал, который бот ведёт сам, без подключённого аккаунта.
--
-- ЗАЧЕМ. «Веди канал сам» требовало подключить аккаунт Telegram (номер, код,
-- пароль), и на этом шаге новый человек уходил. Достаточно добавить бота
-- администратором канала с правом публиковать: здесь помним, где это право есть.
-- Только CREATE ... IF NOT EXISTS, идемпотентно (governance: миграции не переигрываются).

CREATE TABLE IF NOT EXISTS va_bot_channels (
    owner_id    BIGINT      NOT NULL,                 -- кто добавил бота, администратор канала
    channel_id  BIGINT      NOT NULL,                 -- как в managed_channels, без -100
    can_post    BOOLEAN     NOT NULL DEFAULT TRUE,    -- бот сейчас может публиковать
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, channel_id)
);
CREATE INDEX IF NOT EXISTS idx_va_bot_channels_channel ON va_bot_channels(channel_id);
