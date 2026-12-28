-- schema_v535: темы уведомлений (services/notify_topics.py).
--
-- Все уведомления шли одной лентой в личку бота, и важное терялось среди
-- итогов операций и сводок. Владелец попросил (23.12.2026) раскладывать их
-- по вкладкам: торговля и лиды, операции, сбои, статистика, а у каждого
-- магазина или проекта — своя ветка.
--
-- mode: 'off' — как раньше, одной лентой; 'dm' — темы в личке с ботом
-- (нужен Threaded Mode у бота в @BotFather); 'group' — группа с темами, где
-- бот админ с правом «Управление темами».
CREATE TABLE IF NOT EXISTS notification_topic_settings (
    owner_id       BIGINT PRIMARY KEY,
    mode           TEXT NOT NULL DEFAULT 'off' CHECK (mode IN ('off', 'dm', 'group')),
    group_chat_id  BIGINT,
    group_title    TEXT NOT NULL DEFAULT '',
    per_project    BOOLEAN NOT NULL DEFAULT TRUE,
    last_error     TEXT,
    last_error_at  TIMESTAMPTZ,
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Созданные темы: одна строка на владельца, чат и ключ темы
-- ('c:sales' — вид уведомлений, 'p:acc:магазин' / 'p:net:12' — проект).
CREATE TABLE IF NOT EXISTS notification_topic_threads (
    owner_id    BIGINT NOT NULL,
    chat_id     BIGINT NOT NULL,
    topic_key   TEXT NOT NULL,
    thread_id   BIGINT NOT NULL,
    title       TEXT NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, chat_id, topic_key)
);

-- Очередь доставки помнит проект уведомления, иначе повтор после сбоя сети
-- пришёл бы в тему вида, а не в ветку магазина.
ALTER TABLE notification_outbox ADD COLUMN IF NOT EXISTS project_key TEXT;
ALTER TABLE notification_outbox ADD COLUMN IF NOT EXISTS project_title TEXT;
