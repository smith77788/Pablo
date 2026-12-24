-- schema_v560: бизнес-бот аккаунтов под присмотром (services/business_bot_watch).
-- scope — кого видит бот на аккаунте: all (все личные чаты), strangers (только
-- не из контактов: личные чаты владельца аккаунта бот не получает вовсе), new
-- (только чаты, начатые после подключения). rights — какие права Telegram дал
-- боту (снимок из business_connection). checked_at — когда подключение в
-- последний раз сверяли с Telegram (getBusinessConnection). alert — тревога
-- владельцу, которую ещё не отправили: off (бота отключили на аккаунте),
-- no_reply (сняли право отвечать). Отправляет сторож, строка — очередь, чтобы
-- тревога не терялась и не уходила дважды при нескольких процессах.
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'all';
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS rights JSONB;
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS checked_at TIMESTAMPTZ;
ALTER TABLE account_business_bot ADD COLUMN IF NOT EXISTS alert TEXT;
CREATE INDEX IF NOT EXISTS idx_account_business_bot_alert
    ON account_business_bot(account_id) WHERE alert IS NOT NULL;
