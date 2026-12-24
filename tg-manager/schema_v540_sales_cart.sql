-- schema_v540: корзина менеджера продаж (services/sales_cart).
--
-- stock_taken — сколько каждого товара заказ уже снял со склада. Остаток
-- (bot_sales_products.stock_qty) не уменьшался никогда: последнюю вещь бот
-- продавал любому числу клиентов. Заказ помнит снятое сам, поэтому повтор
-- подтверждения не снимет дважды, а отмена вернёт ровно столько же.
--
-- rate_window_at, rate_count — сообщения клиента за текущую минуту для
-- «Лимита сообщений в минуту»: раньше он мерил паузу между соседними
-- репликами и терял вторую из двух, отправленных подряд.
ALTER TABLE bot_sales_orders ADD COLUMN IF NOT EXISTS stock_taken JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS rate_window_at TIMESTAMPTZ;
ALTER TABLE bot_sales_dialogs ADD COLUMN IF NOT EXISTS rate_count INT NOT NULL DEFAULT 0;
