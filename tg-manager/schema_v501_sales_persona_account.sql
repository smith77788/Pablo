-- schema_v501: менеджер продаж на подключённом аккаунте Telegram, а не только на боте
-- (services/account_sales.py). Персону можно назначить аккаунту флота: он отвечает
-- клиентам в своих личных сообщениях и/или в выбранных чатах.
--   account_id            — аккаунт (tg_accounts.id), NULL — не назначена аккаунту;
--   account_all_dms       — отвечать во всех личных чатах аккаунта;
--   account_skip_contacts — не отвечать людям из контактов аккаунта (знакомым);
--   account_chats         — выбранные чаты: ["username", "-100123", "456"];
--   account_listener_set  — постоянное подключение аккаунта включили МЫ при назначении
--                           (при снятии вернём как было).
-- Диалоги и заказы аккаунта лежат в bot_sales_dialogs/bot_sales_orders с ключом
-- bot_id = -account_id: id ботов Telegram положительные, пересечься нечему.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS account_id BIGINT;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS account_all_dms BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS account_skip_contacts BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS account_chats JSONB NOT NULL DEFAULT '[]';
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS account_listener_set BOOLEAN NOT NULL DEFAULT FALSE;
-- Один активный менеджер на аккаунт — как на бота (bsp_bot_active_uniq).
CREATE UNIQUE INDEX IF NOT EXISTS bsp_account_active_uniq
    ON bot_sales_personas (account_id) WHERE account_id IS NOT NULL AND is_active;
