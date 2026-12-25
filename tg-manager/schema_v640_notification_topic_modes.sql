-- schema_v640: режимы тем уведомлений (services/notify_topics.py).
--
-- topic_modes — режим каждой темы по её ключу ("c:sales", "p:acc:магазин"):
-- "loud" — со звуком (по умолчанию), "quiet" — без звука, "batch" — сводкой
-- раз в час. Владелец переключает кнопками в самой теме или в мини-аппе.
ALTER TABLE notification_topic_settings
    ADD COLUMN IF NOT EXISTS topic_modes JSONB NOT NULL DEFAULT '{}'::jsonb;

-- Уведомления тем «сводкой раз в час», ждущие своей сводки. Строка удаляется,
-- когда сводка ушла; сбой сети — остаётся до следующего круга.
CREATE TABLE IF NOT EXISTS notification_topic_held (
    id BIGSERIAL PRIMARY KEY,
    owner_id BIGINT NOT NULL,
    chat_id BIGINT NOT NULL,
    topic_key TEXT NOT NULL,
    pref TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS notification_topic_held_due
    ON notification_topic_held (owner_id, chat_id, topic_key, created_at);

-- Сколько уведомлений пришло в каждую тему: почасовые корзины, хранятся двое
-- суток. Экран настроек показывает сумму за последние 24 часа.
CREATE TABLE IF NOT EXISTS notification_topic_counts (
    owner_id BIGINT NOT NULL,
    topic_key TEXT NOT NULL,
    hour TIMESTAMPTZ NOT NULL,
    n INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (owner_id, topic_key, hour)
);
