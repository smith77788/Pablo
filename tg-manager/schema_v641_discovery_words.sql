-- schema_v641: слова, которыми люди ищут функции в «Разделах»
-- (services/discovery_words.py, mini_app/screens/discovery_words.js).
-- Пара «слово → плитка каталога» пишется, когда поиск ничего не нашёл, а
-- человек вскоре открыл плитку сам. Одна строка на владельца и пару: повтор
-- ничего не добавляет. Общим слово становится, когда пару прислали несколько
-- владельцев независимо.
CREATE TABLE IF NOT EXISTS discovery_words (
    owner_id    BIGINT NOT NULL,
    word        TEXT NOT NULL CHECK (char_length(word) BETWEEN 2 AND 40),
    entry       TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (owner_id, word, entry)
);
CREATE INDEX IF NOT EXISTS idx_discovery_words_pair ON discovery_words(entry, word);
