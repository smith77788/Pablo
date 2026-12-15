-- Импорт истории чужого чата в «Коллективный разум» сообщества.
--
-- Отдельно от cb_brain_messages сознательно: та таблица чистится через 30
-- дней (живые обсуждения своей группы), а архив чужого чата — разовый
-- источник знаний, который должен дожить до полного разбора. И номера
-- сообщений чужого чата не должны сталкиваться с номерами своей группы
-- (UNIQUE (community_id, tg_message_id) там).
--
-- Имён авторов не храним: только обезличенный ключ (хеш id отправителя),
-- чтобы модель видела, где реплики одного человека, а в базу знаний не
-- уезжали чужие люди из приватного чата.

CREATE TABLE IF NOT EXISTS cb_brain_sources (
    id              BIGSERIAL PRIMARY KEY,
    community_id    BIGINT NOT NULL REFERENCES cb_communities(id) ON DELETE CASCADE,
    title           TEXT NOT NULL DEFAULT '',
    kind            TEXT NOT NULL DEFAULT 'export' CHECK (kind IN ('export', 'account')),
    ext_chat_id     BIGINT NOT NULL DEFAULT 0,
    messages_total  INTEGER NOT NULL DEFAULT 0,
    threads_total   INTEGER NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (community_id, ext_chat_id)
);

CREATE TABLE IF NOT EXISTS cb_brain_imported (
    id              BIGSERIAL PRIMARY KEY,
    source_id       BIGINT NOT NULL REFERENCES cb_brain_sources(id) ON DELETE CASCADE,
    ext_message_id  BIGINT NOT NULL,
    topic_id        BIGINT,
    thread_key      TEXT NOT NULL,
    reply_to        BIGINT,
    author_key      TEXT NOT NULL DEFAULT '',
    is_post         BOOLEAN NOT NULL DEFAULT FALSE,
    text            TEXT NOT NULL,
    sent_at         TIMESTAMPTZ,
    processed_at    TIMESTAMPTZ,
    UNIQUE (source_id, ext_message_id)
);
CREATE INDEX IF NOT EXISTS idx_cb_brain_imported_pending
    ON cb_brain_imported(source_id, processed_at, thread_key);
