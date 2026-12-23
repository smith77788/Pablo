-- schema_v530: бот Infragram — бизнес-бот аккаунта (services/account_business_bot).
-- Статус подключения «Чат-боты» Telegram Business по аккаунту флота и причина отказа
-- (нет Premium, у бота не включён бизнес-режим, пауза Telegram) для карточки аккаунта.
CREATE TABLE IF NOT EXISTS account_business_bot (
    account_id  INTEGER PRIMARY KEY REFERENCES tg_accounts(id) ON DELETE CASCADE,
    status      TEXT NOT NULL,
    reason      TEXT,
    can_reply   BOOLEAN NOT NULL DEFAULT FALSE,
    -- business_connection_id от Telegram: по нему бизнес-апдейт узнаётся как
    -- апдейт аккаунта флота без запроса getBusinessConnection на каждое сообщение.
    connection_id TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_account_business_bot_conn
    ON account_business_bot(connection_id) WHERE connection_id IS NOT NULL;
