-- schema_v444: передача диалога бота-продавца живому человеку без потерь.
--
-- Раньше после «позовите оператора» диалог помечался handed_off навсегда:
-- бот молчал, а сообщения клиента не сохранялись и никому не пересылались.
-- handed_off_at — когда диалог передан человеку: от него считаются
-- напоминание владельцу (никто не ответил за 10 минут) и возврат диалога
-- боту после 2 часов тишины. handoff_reminded_at — напоминание уже ушло,
-- второй раз не шлём.
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS handed_off_at TIMESTAMPTZ;
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS handoff_reminded_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_bsd_handed_off
    ON bot_sales_dialogs (handed_off_at)
    WHERE handed_off;
