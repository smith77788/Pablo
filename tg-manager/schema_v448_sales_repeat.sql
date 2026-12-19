-- schema_v448: Менеджер повторных продаж бота-продавца.
--
-- Выполненный заказ через N дней напоминает о себе клиенту шаблоном,
-- который написал владелец. По умолчанию выключено. Только тем, кто сам
-- писал боту и заказывал; один раз на заказ; «стоп» от клиента выключает
-- напоминания для него сразу.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS repeat_enabled BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS repeat_after_days INT NOT NULL DEFAULT 14;
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS repeat_message TEXT NOT NULL DEFAULT '';
ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS repeat_sent_at TIMESTAMPTZ;
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS reminders_off BOOLEAN NOT NULL DEFAULT FALSE;
