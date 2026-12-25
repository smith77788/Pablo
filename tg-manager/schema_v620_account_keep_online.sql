-- schema_v620: «Держать в сети» для аккаунтов флота (services/keep_online).
-- keep_online_modes — выбранные владельцем режимы присутствия: always
-- (круглосуточно), day (днём), evening (вечером), mixed (случайные заходы).
-- Пустой массив — режим выключен. keep_online_state / keep_online_note — что
-- сейчас делает держатель (в сети, вне окна, пауза, сбой) и почему, по-русски;
-- keep_online_seen_at — когда аккаунт в последний раз отметился «в сети».
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS keep_online_modes TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS keep_online_state TEXT;
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS keep_online_note TEXT;
ALTER TABLE tg_accounts ADD COLUMN IF NOT EXISTS keep_online_seen_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_tg_accounts_keep_online
    ON tg_accounts(owner_id) WHERE keep_online_modes <> '{}';
