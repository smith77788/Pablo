-- schema_v691: родное «Приветствие» каналов, поставленное из Infragram
-- (services/channel_welcome.py). Одна строка на владельца и канал: последний
-- текст владельца (как он его ввёл, со спинтаксом) и включено ли сейчас.
-- Само приветствие хранит Telegram; здесь — чтобы список каналов показывал 👋,
-- а редактор открывался с прежним текстом.
CREATE TABLE IF NOT EXISTS channel_welcome (
    owner_id    BIGINT NOT NULL,
    channel_id  BIGINT NOT NULL,
    text        TEXT,
    enabled     BOOLEAN NOT NULL DEFAULT false,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, channel_id)
);
