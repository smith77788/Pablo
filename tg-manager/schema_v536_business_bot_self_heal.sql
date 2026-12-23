-- schema_v536: бизнес-бот аккаунтов заживает сам (services/account_business_bot).
-- attempts/retry_at — повтор после паузы Telegram, карантина и сбоя без кнопки,
-- с ограничением попыток. business_bot_identities — личности Telegram, на которых
-- Infragram сам поставил бота бизнес-ботом: строка переживает удаление аккаунта из
-- Infragram (бот на самом аккаунте при этом остаётся), чтобы его переписку не
-- приняло за своё Хранилище.
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS attempts INTEGER NOT NULL DEFAULT 0;
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS retry_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_account_business_bot_retry
    ON account_business_bot(retry_at) WHERE retry_at IS NOT NULL;
CREATE TABLE IF NOT EXISTS business_bot_identities (
    tg_user_id     BIGINT PRIMARY KEY,
    connection_id  TEXT,
    first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_business_bot_identities_conn
    ON business_bot_identities(connection_id) WHERE connection_id IS NOT NULL;
