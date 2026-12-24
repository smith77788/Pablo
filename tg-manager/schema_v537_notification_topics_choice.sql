-- schema_v537: темы уведомлений, вторая версия (services/notify_topics.py).
--
-- categories — какие виды раскладывать по темам (NULL — все). Выключенный вид
-- остаётся в общей ленте: владелец оставляет вкладки только для важного.
ALTER TABLE notification_topic_settings ADD COLUMN IF NOT EXISTS categories TEXT[];

-- Очередь доставки помнит вид, заданный явно (мёртвый прокси идёт по тумблеру
-- «Операции», но это сбой): повтор после сбоя сети придёт в ту же тему.
ALTER TABLE notification_outbox ADD COLUMN IF NOT EXISTS topic TEXT;
