-- schema_v661: какие функции люди открывают из «Разделов» и с главной
-- (services/feature_opens.py). Одна строка на владельца и плитку: когда
-- открыл впервые и в последний раз. Таблица не растёт со временем — повторное
-- открытие только сдвигает last_at. По ней админ видит, какие функции почти
-- никто не находит: это кандидаты на более заметную дверь.
CREATE TABLE IF NOT EXISTS feature_opens (
    owner_id   BIGINT NOT NULL,
    entry      TEXT NOT NULL,
    first_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    opens      INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (owner_id, entry)
);
CREATE INDEX IF NOT EXISTS idx_feature_opens_entry_last ON feature_opens(entry, last_at);
