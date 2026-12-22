-- schema_v511: темы, которые владелец решает сам (services/sales_topics).
-- Ключи через запятую; по отмеченной теме бот передаёт клиента людям без ИИ.
ALTER TABLE bot_sales_personas ADD COLUMN IF NOT EXISTS handoff_topics TEXT NOT NULL DEFAULT '';
